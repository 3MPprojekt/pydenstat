"""Simulated firmware and the in-process transport connecting to it (SPEC §7)."""

import copy
import math
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from denstat.errors import DenstatConnectionError, ParameterError, ProtocolError
from denstat.framing import PROTOCOL_VERSION, Frame, FrameDecoder
from denstat.protocol import ErrorCode, MsgType, PointFlag, decode_map, encode_message
from denstat.sim.models import CellModel, Randles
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
        Additional entries for ``INFO.techniques``.
    """

    variant: str = "HR"
    cell: CellModel = field(default_factory=lambda: Randles(Rs=100, Rct=1e3, Cdl=1e-6))
    noise_rel: float = 1e-3
    noise_abs: float = 1e-9
    speed: float = 0.0
    seed: int = 0
    heartbeat_s: float = 3.0
    extra_techniques: Mapping[str, Any] = field(default_factory=dict)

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


class SimDevice:
    """Simulated firmware: consumes and produces raw protocol bytes.

    Parameters
    ----------
    config : SimConfig
        Device settings.
    send : callable
        Called with the bytes of each frame sent to the host.
    clock : callable, optional
        Time source in s, replaceable for tests.
    """

    def __init__(
        self,
        config: SimConfig,
        send: Callable[[bytes], None],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._config = config
        self._send = send
        self._clock = clock
        self._decoder = FrameDecoder()
        self._rng = np.random.default_rng(config.seed)
        self._cell = copy.deepcopy(config.cell)
        self._info = self._build_info()
        self._ranges = CURRENT_RANGES[config.variant]
        self._cell_on = False
        self._mode = "pot"
        self._setpoint = 0.0
        self._fixed_range: int | None = None  # None = auto
        self._last_update = clock()
        self._handlers: dict[int, Callable[[dict[str, Any]], _Reply]] = {
            MsgType.GET_INFO: lambda _: (MsgType.INFO, self._info),
            MsgType.GET_STATUS: self._on_get_status,
            MsgType.PING: lambda _: (MsgType.ACK, {}),
            MsgType.CELL: self._on_cell,
            MsgType.MANUAL_SET: self._on_manual_set,
            MsgType.READ: self._on_read,
            MsgType.GET_TEMPS: self._on_get_temps,
        }

    def receive(self, data: bytes) -> None:
        """Process bytes sent by the host."""
        for frame in self._decoder.feed(data):
            reply_type, payload = self._handle(frame)
            self._send(encode_message(reply_type, frame.header.seq, payload))

    def _handle(self, frame: Frame) -> _Reply:
        msg_type = frame.header.type
        handler = self._handlers.get(msg_type)
        try:
            if handler is None:
                if msg_type < 0x80 and msg_type in set(MsgType):
                    raise _Nack(ErrorCode.UNSUPPORTED, "not implemented in the simulator yet")
                raise _Nack(ErrorCode.UNKNOWN_TYPE, f"type 0x{msg_type:02X}")
            try:
                payload = decode_map(frame.payload)
            except ProtocolError as exc:
                raise _Nack(ErrorCode.BAD_FRAME, str(exc)) from exc
            return handler(payload)
        except _Nack as exc:
            return MsgType.NACK, {"code": int(exc.code), "msg": str(exc)}

    # --- Request handlers -----------------------------------------------------------

    def _on_get_status(self, _: dict[str, Any]) -> _Reply:
        return MsgType.STATUS, {
            "state": "idle",
            "cell_on": self._cell_on,
            "method_id": None,
            "t": 0.0,
        }

    def _on_cell(self, payload: dict[str, Any]) -> _Reply:
        on = payload.get("on")
        if not isinstance(on, bool):
            raise _Nack(ErrorCode.BAD_PARAM, "on")
        self._advance()
        self._cell_on = on
        return MsgType.ACK, {}

    def _on_manual_set(self, payload: dict[str, Any]) -> _Reply:
        mode, value = payload.get("mode"), payload.get("value")
        if mode not in ("pot", "gal"):
            raise _Nack(ErrorCode.BAD_PARAM, "mode")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or math.isnan(value):
            raise _Nack(ErrorCode.BAD_PARAM, "value")
        bandwidth = payload.get("bandwidth")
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
        self._mode, self._setpoint, self._fixed_range = mode, float(value), fixed_range
        return MsgType.ACK, {}

    def _on_read(self, payload: dict[str, Any]) -> _Reply:
        n_avg = payload.get("n_avg")
        if isinstance(n_avg, bool) or not isinstance(n_avg, int) or n_avg < 1:
            raise _Nack(ErrorCode.BAD_PARAM, "n_avg")
        E, I, flags = self._advance()
        active = self._fixed_range
        if active is None:
            # Smallest range that fits; the largest one if none does.
            active = max((i for i, fs in enumerate(self._ranges) if abs(I) <= fs), default=0)
        full_scale = self._ranges[active]
        if abs(I) > full_scale:
            flags |= PointFlag.CURRENT_OVERLOAD
        scale = 1 / math.sqrt(n_avg)
        E_meas = E + self._noise(abs(E) * self._config.noise_rel) * scale
        I_noise = self._noise(abs(I) * self._config.noise_rel) + self._noise(self._config.noise_abs)
        I_meas = min(max(I + I_noise * scale, -full_scale), full_scale)  # ADC saturates
        return MsgType.READING, {
            "E": E_meas,
            "I": I_meas,
            "E_ce": -E if self._cell_on else 0.0,
            "current_range": active,
            "flags": int(flags),
        }

    def _on_get_temps(self, _: dict[str, Any]) -> _Reply:
        return MsgType.TEMPS, {"t": [25.0 + self._noise(0.05) for _ in range(self._info["temps"])]}

    # --- Analog model ---------------------------------------------------------------

    def _advance(self) -> tuple[float, float, PointFlag]:
        """Advance the cell to the current time; return true E, I and flags."""
        now = self._clock()
        dt, self._last_update = now - self._last_update, now
        flags = PointFlag(0)
        if not self._cell_on:
            return self._cell.apply_current(0.0, dt), 0.0, flags
        if self._mode == "pot":
            E, I = self._setpoint, self._cell.apply_potential(self._setpoint, dt)
        else:
            before = copy.deepcopy(self._cell)
            I, E = self._setpoint, self._cell.apply_current(self._setpoint, dt)
            limit = float(self._info["compliance_v"])
            if abs(E) >= limit:
                # The CE amplifier saturates and acts as a voltage source.
                self._cell = before
                E = math.copysign(limit, E)
                I = self._cell.apply_potential(E, dt)
                flags |= PointFlag.COMPLIANCE
        low, high = self._info["potential_range"]
        if not low <= E <= high:
            flags |= PointFlag.POTENTIAL_RANGE
        return E, I, flags

    def _noise(self, sigma: float) -> float:
        return float(self._rng.normal(0.0, sigma))

    def _build_info(self) -> dict[str, Any]:
        """Return the INFO example of SPEC §4.4, adapted to the configuration."""
        return {
            "model": "DenStat",
            "hw_rev": "A",
            "variant": self._config.variant,
            "serial": "SIM-0001",
            "fw_version": "0.1.0",
            "protocol_version": PROTOCOL_VERSION,
            "cal": {"valid": True, "date": "2027-01-15", "temp_c": 23.4},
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
                "mux_channels": 0,
            },
            "temps": 4,
        }


class SimTransport:
    """In-process `Transport` connected to a `SimDevice`.

    Parameters
    ----------
    config : SimConfig
        Device settings.
    """

    def __init__(self, config: SimConfig) -> None:
        self._to_host = bytearray()
        self._ready = threading.Condition()
        self._closed = False
        self.device = SimDevice(config, self._enqueue)

    def _enqueue(self, data: bytes) -> None:
        with self._ready:
            self._to_host += data
            self._ready.notify_all()

    def read(self) -> bytes:
        """Return bytes sent by the simulated device."""
        with self._ready:
            self._ready.wait_for(lambda: self._to_host or self._closed, POLL_INTERVAL)
            if self._closed:
                raise DenstatConnectionError("the simulated device is closed")
            data = bytes(self._to_host)
            self._to_host.clear()
            return data

    def write(self, data: bytes) -> None:
        """Pass bytes to the simulated device."""
        if self._closed:
            raise DenstatConnectionError("the simulated device is closed")
        self.device.receive(data)

    def close(self) -> None:
        """Close the connection."""
        with self._ready:
            self._closed = True
            self._ready.notify_all()
