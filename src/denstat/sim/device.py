"""Simulated firmware and the in-process transport connecting to it (SPEC §7)."""

import copy
import hashlib
import math
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from functools import partial
from typing import Any

import msgpack
import numpy as np

from denstat.calibration import CHUNK_SIZE, SIGN_PREFIX
from denstat.errors import DenstatConnectionError, ParameterError, ProtocolError
from denstat.framing import PROTOCOL_VERSION, Frame, FrameDecoder, encode_frame
from denstat.info import DeviceInfo
from denstat.io import EDGES, check_mux_channel, check_outputs, check_pulse
from denstat.methods import check_payload
from denstat.protocol import ErrorCode, MsgType, decode_map, encode_message
from denstat.sequence import resolve_items
from denstat.sim import ed25519
from denstat.sim.analog import AnalogFrontEnd, State
from denstat.sim.base import SimRun
from denstat.sim.calibration import TEST_KEY_ID, TEST_PUBLIC_KEY, make_calibration
from denstat.sim.eis import EisRun
from denstat.sim.engine import SequenceRun
from denstat.sim.io import PULSE_IN, AuxIO
from denstat.sim.loader import SimLoader
from denstat.sim.models import CellModel, Randles, Resistor
from denstat.sim.unit import SimUnit
from denstat.transport import POLL_INTERVAL

CURRENT_RANGES: dict[str, list[float]] = {
    "HR": [12.5e-3, 1.25e-3, 125e-6, 12.5e-6],
    "LR": [1.25e-3, 125e-6, 12.5e-6, 1.25e-6],
    "WR": [12.5e-3, 1.25e-3, 12.5e-6, 1.25e-6],
}

_EIS_PARAMS: dict[str, dict[str, Any]] = {
    "E_dc": {"type": "float|str", "unit": "V", "min": -5.0, "max": 5.0, "enum": ["ocp"]},
    "amplitude": {"type": "float", "unit": "V", "min": 0.0001, "max": 0.033, "default": 0.01},
    "f_start": {"type": "float", "unit": "Hz", "min": 0.01, "max": 100000.0},
    "f_end": {"type": "float", "unit": "Hz", "min": 0.01, "max": 100000.0},
    "points_per_decade": {"type": "int", "min": 1, "max": 50, "default": 10},
    "min_cycles": {"type": "int", "min": 1, "max": 1000, "default": 3},
    "min_t_per_point": {"type": "float", "unit": "s", "min": 0.0, "default": 0.0},
    "t_equilibrate": {"type": "float", "unit": "s", "min": 0.0, "default": 0.0},
}


_MAX_MUX_CHANNELS = 256
_MAX_CAL_BYTES = 2032  # one 2 KB flash page minus its header, as on the device
_OPEN_RESISTANCE = 1e12  # Ω, seen if no multiplexer channel is selected

# Run in place of techniques announced with SimConfig.extra_techniques
_PLACEHOLDER: dict[str, Any] = {
    "mode": "pot",
    "columns": [0, 1, 2],
    "items": [{"seg": "hold", "value": 0.0, "t": 1.0, "sample": {"interval": 0.1}}],
}


@dataclass(frozen=True)
class SimConfig:
    """Settings of the simulated device.

    Parameters
    ----------
    variant : str
        Hardware variant: ``"HR"``, ``"LR"`` or ``"WR"``.
    cell : CellModel
        The connected cell. It is copied, so a config can be reused.
    noise_rel : float
        Relative noise of potential and current (standard deviation).
    noise_abs : float
        Absolute current noise in A (standard deviation).
    speed : float
        Run speed relative to real time; 0 means as fast as possible.
    seed : int
        Seed of the noise generator.
    heartbeat_s : float
        Heartbeat timeout during a run in s.
    extra_techniques : mapping
        Additional entries for ``INFO.techniques``. Their parameters are validated, but
        running them only holds 0 V for 1 s and sends 10 points of t, E and I.
    mux_channels : int
        Number of channels of the multiplexer; 0 for none. Every channel has its own copy
        of the cell, which rests while it is not selected.
    io_loopback : bool
        Whether each digital output is wired to the input with the same number;
        otherwise all inputs are low.
    trigger_period : float or None
        Time in s of run time between pulses (1 ms long) at the trigger input, also while
        waiting for the start of a run; ``None`` for no pulses.
    calibration : bool or bytes
        The calibration at power-up: ``True`` for one signed for this device by
        `make_calibration`, ``False`` for none, or a blob, which is taken as it is.
    cal_min_counter : int
        Lowest calibration counter accepted by a restore; those below count as withdrawn
        by the factory.
    unit : SimUnit or None
        The device itself, with its firmware and calibration, to connect to the same device
        again, e.g. to its bootloader. None gives each connection a new device.
    """

    variant: str = "HR"
    cell: CellModel = field(default_factory=lambda: Randles(Rs=100, Rct=1e3, Cdl=1e-6))
    noise_rel: float = 1e-3
    noise_abs: float = 1e-9
    speed: float = 0.0
    seed: int = 0
    heartbeat_s: float = 3.0
    extra_techniques: Mapping[str, Any] = field(default_factory=dict)
    mux_channels: int = 0
    io_loopback: bool = False
    trigger_period: float | None = None
    calibration: bool | bytes = True
    cal_min_counter: int = 0
    unit: SimUnit | None = None

    def __post_init__(self) -> None:
        """Validate the settings."""
        if self.variant not in CURRENT_RANGES:
            raise ParameterError(
                f"variant = {self.variant!r} is not one of {', '.join(CURRENT_RANGES)}"
            )
        for name in ("noise_rel", "noise_abs", "speed"):
            value = getattr(self, name)
            if not (math.isfinite(value) and value >= 0):
                raise ParameterError(f"{name} = {value} must be finite and not negative")
        if not (math.isfinite(self.heartbeat_s) and self.heartbeat_s > 0):
            raise ParameterError(f"heartbeat_s = {self.heartbeat_s} must be positive")
        if not 0 <= self.mux_channels <= _MAX_MUX_CHANNELS:
            raise ParameterError(
                f"mux_channels = {self.mux_channels} is not from 0 to {_MAX_MUX_CHANNELS}"
            )
        period = self.trigger_period
        if period is not None and not (math.isfinite(period) and period >= 2 * PULSE_IN):
            raise ParameterError(f"trigger_period = {period} s is shorter than {2 * PULSE_IN} s")
        if isinstance(self.calibration, bytes) and not 0 < len(self.calibration) <= _MAX_CAL_BYTES:
            raise ParameterError(f"calibration must be 1 to {_MAX_CAL_BYTES} bytes")


class _Nack(Exception):
    """Raised by request handlers to answer with ``NACK``."""

    def __init__(self, code: ErrorCode, msg: str) -> None:
        super().__init__(msg)
        self.code = code


def _check_index(name: str, value: object, count: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _Nack(ErrorCode.BAD_PARAM, name)
    if not 0 <= value < count:
        raise _Nack(ErrorCode.OUT_OF_RANGE, name)
    return value


_Reply = tuple[MsgType, dict[str, Any]]


@dataclass
class _CalWrite:
    """A calibration being written (SPEC §4.10)."""

    size: int
    sha256: bytes
    data: bytearray = field(default_factory=bytearray)


def _cal_fields(blob: bytes | None) -> dict[str, Any]:
    """Return ``INFO.cal`` for a stored blob."""
    try:
        outer = msgpack.unpackb(blob) if blob else None
        body = msgpack.unpackb(outer["body"]) if outer else None
        assert blob is not None and isinstance(body, dict)
        fields = {key: body.get(key) for key in ("date", "due", "temp_c")}
        return {"valid": True, **fields, "sha256": hashlib.sha256(blob).hexdigest()}
    except (AssertionError, KeyError, TypeError, ValueError, msgpack.UnpackException):
        return {"valid": False, "date": None, "due": None, "temp_c": None, "sha256": None}


class SimDevice:
    """Simulated firmware: consumes and produces raw protocol bytes.

    Parameters
    ----------
    config : SimConfig
        Device settings.
    send : callable
        Called with the bytes of each frame sent to the host.
    clock : callable, optional
        Time source in s for manual control and heartbeat, replaceable for tests.
    backlog : callable, optional
        Returns the number of sent bytes the host has not read yet.
    reset : callable, optional
        Called after ``ENTER_LOADER`` was answered: the device restarts in its bootloader.
    unit : SimUnit, optional
        The device; by default ``config.unit`` or a new one.
    """

    def __init__(
        self,
        config: SimConfig,
        send: Callable[[bytes], None],
        clock: Callable[[], float] = time.monotonic,
        backlog: Callable[[], int] = lambda: 0,
        reset: Callable[[], None] = lambda: None,
        unit: SimUnit | None = None,
    ) -> None:
        self._config = config
        self._send = send
        self._clock = clock
        self._decoder = FrameDecoder()
        self._backlog = backlog
        self._reset = reset
        self.unit = unit or config.unit or SimUnit()
        if not self.unit.calibrated:
            self.unit.calibrated = True
            if config.calibration is True:
                self.unit.calibration = make_calibration(variant=config.variant)
            else:
                self.unit.calibration = config.calibration or None
        self.unit.start_firmware()
        self._cal_write: _CalWrite | None = None
        self._temp_rng = np.random.default_rng(config.seed)
        self._info = self._build_info()
        self._parsed_info = DeviceInfo.from_dict(self._info)
        self._ranges = CURRENT_RANGES[config.variant]
        # With a multiplexer, all channels are open at first.
        self._cells = [copy.deepcopy(config.cell) for _ in range(config.mux_channels)]
        self.io = AuxIO(self._parsed_info.io, config.io_loopback, config.trigger_period)
        self._analog = AnalogFrontEnd(
            Resistor(_OPEN_RESISTANCE) if self._cells else copy.deepcopy(config.cell),
            self._ranges,
            self._parsed_info.potential_range,
            self._parsed_info.compliance_v,
            config.noise_rel,
            config.noise_abs,
            config.seed,
        )
        self._last_update = self._last_frame = self._last_link_check = clock()
        self._resumed = -math.inf
        self._method: Callable[..., SimRun] | None = None
        self._method_id = 0
        self._method_mux: int | None = None
        self._run: SimRun | None = None
        self._event_seq = 0
        self._after_reply: Callable[[], None] | None = None
        self._handlers: dict[int, Callable[[dict[str, Any]], _Reply]] = {
            MsgType.GET_INFO: lambda _: (MsgType.INFO, self._info),
            MsgType.GET_STATUS: self._on_get_status,
            MsgType.PING: lambda _: (MsgType.ACK, {}),
            MsgType.CELL: self._on_cell,
            MsgType.MANUAL_SET: self._on_manual_set,
            MsgType.READ: self._on_read,
            MsgType.GET_TEMPS: self._on_get_temps,
            MsgType.METHOD_LOAD: self._on_method_load,
            MsgType.RUN: self._on_run,
            MsgType.ABORT: self._on_abort,
            MsgType.IO_SET: self._on_io_set,
            MsgType.IO_GET: self._on_io_get,
            MsgType.TRIGGER_CFG: self._on_trigger_cfg,
            MsgType.MUX_SELECT: self._on_mux_select,
            MsgType.CAL_READ: self._on_cal_read,
            MsgType.CAL_WRITE_BEGIN: self._on_cal_write_begin,
            MsgType.CAL_WRITE_CHUNK: self._on_cal_write_chunk,
            MsgType.CAL_WRITE_END: self._on_cal_write_end,
            MsgType.ENTER_LOADER: self._on_enter_loader,
        }

    def receive(self, data: bytes) -> None:
        """Process bytes sent by the host."""
        for frame in self._decoder.feed(data):
            self._check_heartbeat()
            if self._cal_write is not None and not self._link_alive():
                self._cal_write = None  # the host went away in the middle of a write
            self._last_frame = self._clock()
            reply_type, payload = self._handle(frame)
            self._send(encode_message(reply_type, frame.header.seq, payload))
            if self._after_reply is not None:
                after_reply, self._after_reply = self._after_reply, None
                after_reply()

    def disconnect(self) -> None:
        """React to the loss of the USB connection: abort and open the cell."""
        run = self._run
        if run is not None:
            run.interrupt("disconnected")
            run.join(5.0)
        self._analog.on = False
        self._cal_write = None

    @property
    def cell_on(self) -> bool:
        """Whether the cell is connected."""
        if self._run is None:
            self._check_heartbeat()
        return self._analog.on

    def _link_alive(self) -> bool:
        return self._clock() - self._last_frame <= self._config.heartbeat_s

    def _run_link_alive(self) -> bool:
        """Check the heartbeat for a run, which asks often while it runs.

        The simulator shares the process with the host. If the run itself was not
        scheduled for a while, the host may not have been either, so its silence is
        counted only from the moment the run went on.
        """
        now = self._clock()
        if now - self._last_link_check > self._config.heartbeat_s / 2:
            self._resumed = now
        self._last_link_check = now
        return now - max(self._last_frame, self._resumed) <= self._config.heartbeat_s

    def _check_heartbeat(self) -> None:
        """Open a manually connected cell if the host was silent for too long.

        This is evaluated when the state is next looked at, as if it had happened at
        the moment of the timeout. Runs watch the heartbeat themselves.
        """
        if self._run is None and self._analog.on and not self._link_alive():
            self._advance(self._last_frame + self._config.heartbeat_s)
            self._analog.on = False

    def _send_unsolicited(self, msg_type: MsgType, payload: Any) -> None:
        seq, self._event_seq = self._event_seq, (self._event_seq + 1) & 0xFFFF
        if msg_type == MsgType.DATA:
            self._send(encode_frame(msg_type, seq, payload))
        else:
            self._send(encode_message(msg_type, seq, payload))

    def _handle(self, frame: Frame) -> _Reply:
        msg_type = frame.header.type
        handler = self._handlers.get(msg_type)
        try:
            if handler is None:
                raise _Nack(ErrorCode.UNKNOWN_TYPE, f"type 0x{msg_type:02X}")
            try:
                payload = decode_map(frame.payload)
            except ProtocolError as exc:
                raise _Nack(ErrorCode.BAD_FRAME, str(exc)) from exc
            return handler(payload)
        except _Nack as exc:
            return MsgType.NACK, {"code": int(exc.code), "msg": str(exc)}

    # --- Request handlers -----------------------------------------------------------

    def _require_idle(self) -> None:
        if self._run is not None:
            raise _Nack(ErrorCode.BUSY, "a method is running")

    def _on_get_status(self, _: dict[str, Any]) -> _Reply:
        run = self._run
        loaded = self._method is not None
        analog = self._analog
        return MsgType.STATUS, {
            "state": "running" if run is not None else "loaded" if loaded else "idle",
            "cell_on": self._analog.on,
            "method_id": self._method_id if loaded else None,
            "t": run.t if run is not None else 0.0,
            "control": {
                "mode": analog.mode,
                "value": analog.setpoint,
                "current_range": "auto" if analog.fixed_range is None else analog.fixed_range,
                "bandwidth": analog.bandwidth,
            },
        }

    def _on_method_load(self, payload: dict[str, Any]) -> _Reply:
        self._require_idle()
        if not isinstance(payload.get("params"), dict):
            raise _Nack(ErrorCode.BAD_PARAM, "params")
        if payload.get("technique") not in self._info["techniques"]:
            raise _Nack(ErrorCode.UNSUPPORTED, f"technique {payload.get('technique')!r}")
        try:
            params, (duration, points) = check_payload(payload, self._parsed_info)
        except ParameterError as exc:
            raise _Nack(ErrorCode.BAD_PARAM, str(exc)) from exc
        common = payload.get("common", {})
        technique = payload["technique"]
        if technique == "EIS":
            self._method = partial(EisRun, params=params, common=common)
        else:
            if technique != "SEQUENCE":
                if self._info["techniques"][technique].get("output", "data") != "data":
                    raise _Nack(ErrorCode.UNSUPPORTED, "only output 'data' can be simulated")
                params = _PLACEHOLDER
            items = resolve_items(params, self._parsed_info)
            self._method = partial(SequenceRun, items=items, params=params, common=common)
        self._method_mux = common.get("mux_channel")
        self._method_id = self._method_id % 0xFFFF + 1
        reply = {"method_id": self._method_id, "est_duration": duration, "est_points": points}
        return MsgType.ACK, reply

    def _on_run(self, payload: dict[str, Any]) -> _Reply:
        self._require_idle()
        if self._method is None or payload.get("method_id") != self._method_id:
            raise _Nack(ErrorCode.NOT_LOADED, "method_id")
        self._advance()
        if self._method_mux is not None:
            self._analog.connect(self._cells[self._method_mux])
        self._run = self._method(
            method_id=self._method_id,
            analog=self._analog,
            io=self.io,
            send=self._send_unsolicited,
            on_end=self._on_run_end,
            link_alive=self._run_link_alive,
            backlog=self._backlog,
            speed=self._config.speed,
            max_sample_rate=self._parsed_info.max_sample_rate,
        )
        self._after_reply = self._run.start
        return MsgType.ACK, {}

    def _on_run_end(self) -> None:
        self._last_update = self._clock()
        self._run = None

    def _on_abort(self, _: dict[str, Any]) -> _Reply:
        run = self._run
        if run is not None:  # DONE must follow the ACK
            self._after_reply = lambda: run.interrupt("aborted")
        return MsgType.ACK, {}

    def _on_cell(self, payload: dict[str, Any]) -> _Reply:
        on = payload.get("on")
        if not isinstance(on, bool):
            raise _Nack(ErrorCode.BAD_PARAM, "on")
        if self._run is not None:
            if on:
                self._require_idle()
            return self._on_abort({})
        self._advance()
        self._analog.on = on
        return MsgType.ACK, {}

    def _on_manual_set(self, payload: dict[str, Any]) -> _Reply:
        self._require_idle()
        mode, value = payload.get("mode"), payload.get("value")
        if mode not in ("pot", "gal"):
            raise _Nack(ErrorCode.BAD_PARAM, "mode")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or math.isnan(value):
            raise _Nack(ErrorCode.BAD_PARAM, "value")
        bandwidth: Any = payload.get("bandwidth")
        if bandwidth != "auto":
            _check_index("bandwidth", bandwidth, self._info["bandwidth_settings"])
        current_range = payload.get("current_range")
        fixed_range = None
        if current_range != "auto" or mode == "gal":  # galvanostatic needs a fixed range
            fixed_range = _check_index("current_range", current_range, len(self._ranges))
        low, high = self._info["potential_range"]
        if mode == "gal" and fixed_range is not None:
            high = self._ranges[fixed_range]
            low = -high
        if not low <= value <= high:
            raise _Nack(ErrorCode.OUT_OF_RANGE, "value")
        self._advance()
        self._analog.mode, self._analog.setpoint = mode, float(value)
        self._analog.fixed_range, self._analog.auto_range_min = fixed_range, None
        self._analog.bandwidth = bandwidth
        return MsgType.ACK, {}

    def _on_read(self, payload: dict[str, Any]) -> _Reply:
        n_avg = payload.get("n_avg")
        if isinstance(n_avg, bool) or not isinstance(n_avg, int) or n_avg < 1:
            raise _Nack(ErrorCode.BAD_PARAM, "n_avg")
        self._require_idle()
        state = self._advance()
        self._analog.select_range(state.I)
        E, I, overload = self._analog.measure(state.E, state.I, n_avg)
        return MsgType.READING, {
            "E": E,
            "I": I,
            "E_ce": state.E_ce,
            "current_range": self._analog.active_range,
            "flags": int(state.flags | overload),
        }

    def _on_get_temps(self, _: dict[str, Any]) -> _Reply:
        temps = self._temp_rng.normal(25.0, 0.05, len(self._info["temps"]))
        return MsgType.TEMPS, {"t": temps.tolist()}

    def _on_io_set(self, payload: dict[str, Any]) -> _Reply:
        dout, aout = payload.get("dout"), payload.get("aout")
        self._validate(check_outputs, dout, aout, self._parsed_info.io)
        self.io.set(dout, aout)
        return MsgType.ACK, {}

    def _on_io_get(self, _: dict[str, Any]) -> _Reply:
        io, run = self.io, self._run
        trig_in = run is not None and io.level(run.t)
        state = {"dout": io.dout, "din": io.din, "aout": io.aout, "trig_in": trig_in}
        return MsgType.IO_STATE, state

    def _on_trigger_cfg(self, payload: dict[str, Any]) -> _Reply:
        self._require_idle()
        for key in ("out_on_start", "in_start"):
            if not isinstance(payload.get(key), bool):
                raise _Nack(ErrorCode.BAD_PARAM, key)
        if payload.get("in_edge") not in EDGES:
            raise _Nack(ErrorCode.BAD_PARAM, "in_edge")
        pulse = payload.get("out_pulse_s")
        self._validate(check_pulse, "out_pulse_s", pulse, self._parsed_info.io)
        for key in ("out_on_start", "out_pulse_s", "in_start", "in_edge"):
            setattr(self.io, key, payload[key])
        return MsgType.ACK, {}

    def _on_mux_select(self, payload: dict[str, Any]) -> _Reply:
        self._require_idle()
        if not self._cells:
            raise _Nack(ErrorCode.UNSUPPORTED, "no multiplexer is attached")
        channel = payload.get("channel", "missing")
        self._validate(check_mux_channel, channel, self._parsed_info.io)
        self._advance()
        self._analog.connect(
            Resistor(_OPEN_RESISTANCE) if channel is None else self._cells[channel]
        )
        return MsgType.ACK, {}

    # --- Firmware update (SPEC §4.11) -----------------------------------------------

    def _on_enter_loader(self, _: dict[str, Any]) -> _Reply:
        self._require_idle_and_off()

        def restart() -> None:
            self.unit.in_loader, self.unit.reason = True, "requested"
            self._reset()

        self._after_reply = restart
        return MsgType.ACK, {}

    # --- Calibration (SPEC §4.10) --------------------------------------------------

    def _require_idle_and_off(self) -> None:
        self._require_idle()
        if self._analog.on:
            raise _Nack(ErrorCode.BUSY, "the cell is on")

    def _on_cal_read(self, payload: dict[str, Any]) -> _Reply:
        self._require_idle_and_off()
        if self.unit.calibration is None:
            raise _Nack(ErrorCode.CAL_INVALID, "no calibration")
        offset, length = payload.get("offset"), payload.get("length")
        for name, value in (("offset", offset), ("length", length)):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise _Nack(ErrorCode.BAD_PARAM, name)
        assert isinstance(offset, int) and isinstance(length, int)
        if length == 0:
            raise _Nack(ErrorCode.BAD_PARAM, "length")
        if offset > len(self.unit.calibration):
            raise _Nack(ErrorCode.OUT_OF_RANGE, "offset")
        data = self.unit.calibration[offset : offset + min(length, CHUNK_SIZE)]
        sha256 = hashlib.sha256(self.unit.calibration).digest()
        reply = {
            "total": len(self.unit.calibration),
            "offset": offset,
            "data": data,
            "sha256": sha256,
        }
        return MsgType.CAL_DATA, reply

    def _on_cal_write_begin(self, payload: dict[str, Any]) -> _Reply:
        self._require_idle_and_off()
        self._cal_write = None  # a new BEGIN discards an open write
        size, sha256 = payload.get("size"), payload.get("sha256")
        if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
            raise _Nack(ErrorCode.BAD_PARAM, "size")
        if not isinstance(sha256, bytes) or len(sha256) != 32:
            raise _Nack(ErrorCode.BAD_PARAM, "sha256")
        if size > _MAX_CAL_BYTES:
            raise _Nack(ErrorCode.OUT_OF_RANGE, f"size: at most {_MAX_CAL_BYTES} bytes")
        self._cal_write = _CalWrite(size, sha256)
        return MsgType.ACK, {}

    def _on_cal_write_chunk(self, payload: dict[str, Any]) -> _Reply:
        self._require_idle_and_off()
        write = self._cal_write
        offset, data = payload.get("offset"), payload.get("data")
        if write is None:
            raise _Nack(ErrorCode.BAD_STATE, "no write was begun")
        if not isinstance(data, bytes) or not 0 < len(data) <= CHUNK_SIZE:
            raise _Nack(ErrorCode.BAD_PARAM, "data")
        if offset != len(write.data) or isinstance(offset, bool):
            self._cal_write = None
            raise _Nack(ErrorCode.BAD_STATE, f"offset: expected {len(write.data)}")
        if len(write.data) + len(data) > write.size:
            self._cal_write = None
            raise _Nack(ErrorCode.OUT_OF_RANGE, "data: beyond size")
        write.data += data
        return MsgType.ACK, {}

    def _on_cal_write_end(self, _: dict[str, Any]) -> _Reply:
        self._require_idle_and_off()
        write, self._cal_write = self._cal_write, None
        if write is None or len(write.data) != write.size:
            raise _Nack(ErrorCode.BAD_STATE, "the calibration is incomplete")
        blob = bytes(write.data)
        if hashlib.sha256(blob).digest() != write.sha256:
            raise _Nack(ErrorCode.BAD_PARAM, "sha256 does not match")
        try:
            outer = msgpack.unpackb(blob)
            body_bytes, sig = outer["body"], outer["sig"]
            body = msgpack.unpackb(body_bytes)
            if not (isinstance(body_bytes, bytes) and isinstance(sig, bytes)):
                raise TypeError("body and sig must be bytes")
            if not isinstance(body, dict):
                raise TypeError("the body is not a map")
        except (KeyError, TypeError, ValueError, msgpack.UnpackException) as exc:
            raise _Nack(ErrorCode.BAD_PARAM, f"not a calibration: {exc}") from exc
        if body.get("key_id") != TEST_KEY_ID:
            raise _Nack(ErrorCode.BAD_SIGNATURE, "unknown key")
        if not ed25519.verify(TEST_PUBLIC_KEY, SIGN_PREFIX + body_bytes, sig):
            raise _Nack(ErrorCode.BAD_SIGNATURE, "the signature is not valid")
        for key in ("serial", "hw_rev", "variant"):
            if body.get(key) != self._info[key]:
                raise _Nack(ErrorCode.WRONG_DEVICE, f"{key}: {body.get(key)!r}")
        if body.get("format") != 1:
            raise _Nack(ErrorCode.UNSUPPORTED, f"format {body.get('format')!r}")
        counter = body.get("counter")
        if not isinstance(counter, int) or counter < self._config.cal_min_counter:
            raise _Nack(ErrorCode.CAL_WITHDRAWN, "the factory has withdrawn this calibration")
        self.unit.calibration = blob
        self._info["cal"] = _cal_fields(blob)
        return MsgType.ACK, {"cal": self._info["cal"]}

    @staticmethod
    def _validate(check: Callable[..., None], *args: Any) -> None:
        try:
            check(*args)
        except ParameterError as exc:
            raise _Nack(ErrorCode.BAD_PARAM, str(exc)) from exc

    def _advance(self, now: float | None = None) -> State:
        """Advance the cell to the present wall-clock time."""
        now = self._clock() if now is None else now
        dt, self._last_update = now - self._last_update, now
        return self._analog.advance(dt)

    def _build_info(self) -> dict[str, Any]:
        """Return the INFO example of SPEC §4.4, adapted to the configuration."""
        return {
            "model": "DenStat",
            "hw_rev": "A",
            "variant": self._config.variant,
            "serial": "SIM-0001",
            "fw_version": self.unit.fw_version,
            "protocol_version": PROTOCOL_VERSION,
            "features": ["cal_backup", "fw_update"],
            "cal": _cal_fields(self.unit.calibration),
            "potential_range": [-5.0, 5.0],
            "compliance_v": 12.0,
            "current_ranges": CURRENT_RANGES[self._config.variant],
            "bandwidth_settings": 4,
            "techniques": {
                "SEQUENCE": {"schema": "builtin/sequence/1"},
                "EIS": {"params": _EIS_PARAMS, "output": "eis_point"},
                **self._config.extra_techniques,
            },
            "sequence": {
                "max_segments": 64,
                "max_loop_depth": 4,
                "max_stop_conditions": 4,
                "max_method_bytes": 4000,
            },
            "heartbeat_s": self._config.heartbeat_s,
            "eis": {"f_min": 0.01, "f_max": 100000.0, "amp_max": 0.033},
            "max_sample_rate": 10000.0,
            "io": {
                "dout": 4,
                "din": 4,
                "aout": [0.0, 5.0],
                "trigger": True,
                "rs485": True,
                "i2c_ext": True,
                "mux_channels": self._config.mux_channels,
            },
            "temps": [
                {"name": "analog", "limit_c": 60.0},
                {"name": "output stage", "limit_c": 85.0},
                {"name": "mcu", "limit_c": 85.0},
                {"name": "power supply", "limit_c": 85.0},
            ],
        }


class SimTransport:
    """In-process `Transport` connected to a `SimDevice`.

    If the device is in its bootloader, the transport connects to a `SimLoader` instead.

    Parameters
    ----------
    config : SimConfig
        Device settings.
    """

    def __init__(self, config: SimConfig) -> None:
        self._to_host = bytearray()
        self._ready = threading.Condition()
        self._closed = False
        self._reset = False
        unit = config.unit or SimUnit()
        self.device: SimDevice | SimLoader
        if unit.in_loader:
            identity = {
                "model": "DenStat",
                "hw_rev": "A",
                "variant": config.variant,
                "serial": "SIM-0001",
            }
            self.device = SimLoader(unit, identity, self._enqueue, self._on_reset)
        else:
            self.device = SimDevice(
                config,
                self._enqueue,
                backlog=lambda: len(self._to_host),
                reset=self._on_reset,
                unit=unit,
            )

    def _enqueue(self, data: bytes) -> None:
        with self._ready:
            self._to_host += data
            self._ready.notify_all()

    def _on_reset(self) -> None:
        """Restart the device: its USB port disappears once the host has read the reply."""
        with self._ready:
            self._reset = True
            self._ready.notify_all()

    def read(self) -> bytes:
        """Return bytes sent by the simulated device."""
        with self._ready:
            self._ready.wait_for(
                lambda: self._to_host or self._closed or self._reset, POLL_INTERVAL
            )
            if self._closed:
                raise DenstatConnectionError("the simulated device is closed")
            if self._reset and not self._to_host:
                raise DenstatConnectionError("the simulated device restarted")
            data = bytes(self._to_host)
            self._to_host.clear()
            return data

    def write(self, data: bytes) -> None:
        """Pass bytes to the simulated device."""
        if self._closed or self._reset:
            raise DenstatConnectionError("the simulated device is closed")
        self.device.receive(data)

    def close(self) -> None:
        """Close the connection, which the device sees as a USB disconnect."""
        if not self._reset:
            self.device.disconnect()
        with self._ready:
            self._closed = True
            self._ready.notify_all()
