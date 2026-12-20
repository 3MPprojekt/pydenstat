"""Execution of ``SEQUENCE`` methods in the simulated firmware (SPEC §5.1)."""

import heapq
import logging
import math
import operator
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from enum import IntFlag
from typing import Any

from denstat.framing import MAX_PAYLOAD_SIZE
from denstat.protocol import STANDARD_COLUMNS, MsgType, PointFlag, encode_data_block
from denstat.sequence import Item, ramp_levels
from denstat.sim.analog import AnalogFrontEnd, State

_log = logging.getLogger("denstat")

_EPS = 1e-9
_MAX_BLOCK_POINTS = 256
_FLUSH_INTERVAL = 0.1  # s, for runs in real time
_MAX_BACKLOG = 65536  # bytes waiting for the host
_MAX_TICK = 0.1  # s, longest time between checks of stop conditions
_TICKS_PER_POINT = 10

_OPERATORS: dict[str, Callable[[float, float], bool]] = {
    ">": operator.gt,
    ">=": operator.ge,
    "<": operator.lt,
    "<=": operator.le,
}


class _Act(IntFlag):
    """What to do at a point in time."""

    NONE = 0
    OPEN = 1  # start averaging
    POINT = 2  # record the present values
    MEAN = 4  # record the average


class _Interrupted(Exception):
    """The run was ended from outside."""


Level = tuple[float, float, float]
"""Setpoint, start and end time within the segment."""


def _grid(step: float, start: float, end: float, act: _Act) -> Iterator[tuple[float, _Act]]:
    """Yield the multiples of `step` in ``(start, end]``."""
    k = math.floor(start / step + 1e-6) + 1
    while k * step <= end + _EPS:
        yield min(k * step, end), act
        k += 1


def _merge(*streams: Iterable[tuple[float, _Act]]) -> Iterator[tuple[float, _Act]]:
    """Merge sorted streams, combining actions at the same time."""
    pending: tuple[float, _Act] | None = None
    for t, act in heapq.merge(*streams, key=operator.itemgetter(0)):
        if pending is not None and t - pending[0] < _EPS:
            pending = (t, pending[1] | act)
            continue
        if pending is not None:
            yield pending
        pending = (t, act)
    if pending is not None:
        yield pending


class SequenceRun:
    """One run of a sequence, executed in its own thread.

    Parameters
    ----------
    method_id : int
        Id for the DATA blocks.
    items : list
        Output of `denstat.sequence.resolve_items`.
    params, common : dict
        The loaded method.
    analog : AnalogFrontEnd
        Front end, owned by the run until it ends.
    send : callable
        Sends a message type with an encoded or unencoded payload.
    on_end : callable
        Called before ``DONE`` is sent.
    link_alive : callable
        Returns whether the host heartbeat is intact.
    backlog : callable
        Returns the number of bytes the host has not read yet.
    speed : float
        Speed relative to real time; 0 = as fast as possible.
    max_sample_rate : float
        ADC sample rate in Hz.
    """

    def __init__(
        self,
        method_id: int,
        items: list[Item],
        params: dict[str, Any],
        common: dict[str, Any],
        analog: AnalogFrontEnd,
        send: Callable[[MsgType, Any], None],
        on_end: Callable[[], None],
        link_alive: Callable[[], bool],
        backlog: Callable[[], int],
        speed: float,
        max_sample_rate: float,
    ) -> None:
        self.method_id = method_id
        self.t = 0.0
        self._items = items
        self._common = common
        self._analog = analog
        self._send = send
        self._on_end = on_end
        self._link_alive = link_alive
        self._backlog = backlog
        self._speed = speed
        self._adc_period = 1 / max_sample_rate
        self._interrupt: str | None = None
        self._wake = threading.Event()
        self._thread = threading.Thread(target=self._main, name="denstat-sim-run", daemon=True)

        self._columns = [STANDARD_COLUMNS[i].name for i in params["columns"]]
        row_bytes = 8 * len(self._columns)  # upper bound
        header_bytes = 9 + len(self._columns)
        self._block_points = min(_MAX_BLOCK_POINTS, (MAX_PAYLOAD_SIZE - header_bytes) // row_bytes)
        self._rows: list[list[float]] = []
        self._block_index = 0
        self._n_points = 0
        self._last_flush = 0.0

        self._mode = params["mode"]
        self._known_setpoint = False  # whether the setpoint belongs to the present mode
        self._state = State(0.0, 0.0, 0.0, 0.0, PointFlag(0))
        self._charge = 0.0
        self._segment = 0
        self._iteration = 0
        self._range_known = False
        self._range_changed = False
        self._active_flags = PointFlag(0)

    def start(self) -> None:
        """Start the run."""
        self._thread.start()

    def interrupt(self, reason: str) -> None:
        """End the run as soon as possible with the given ``DONE`` reason."""
        self._interrupt = reason
        self._wake.set()

    def join(self, timeout: float) -> None:
        """Wait for the run to end."""
        self._thread.join(timeout)

    # --- Control flow ---------------------------------------------------------------

    def _main(self) -> None:
        message = None
        cell_off = self._common.get("cell_off_at_end", True)
        try:
            self._begin()
            action = self._run_items(self._items)
            reason = "error" if action == "abort" else "completed"
        except _Interrupted as exc:
            reason = str(exc)
        except Exception as exc:
            _log.exception("simulated run failed")
            reason, message = "error", str(exc)
        self._analog.open_circuit = False
        if cell_off or reason != "completed":
            self._analog.on = False
            self._event("cell_off", final=True)
        self._flush(final=True)
        done = {"method_id": self.method_id, "reason": reason, "n_points": self._n_points}
        if message is not None:
            done["msg"] = message
        self._on_end()
        self._send(MsgType.DONE, done)

    def _begin(self) -> None:
        self._wall_start = self._last_flush = time.monotonic()
        current_range = self._common.get("current_range", "auto")
        self._analog.fixed_range = None if current_range == "auto" else current_range
        self._analog.auto_range_min = self._common.get("auto_range_min")
        self._analog.on = False
        self._state = self._analog.advance(0.0)  # open-circuit potential
        self._analog.on = True
        self._event("cell_on")

    def _run_items(self, items: list[Item]) -> str | None:
        """Run items in order; return the stop action that leaves this level, if any."""
        for item in items:
            action = self._run_loop(item) if "loop" in item else self._run_segment(item)
            if action not in (None, "next"):
                return action
        return None

    def _run_loop(self, item: Item) -> str | None:
        outer = self._iteration
        iteration = 0
        try:
            while item["loop"] == 0 or iteration < item["loop"]:
                self._check()
                self._iteration = iteration
                self._event("loop_iter", {"loop": item["index"], "iter": iteration})
                action = self._run_items(item["items"])
                if action == "end_loop":
                    return None
                if action is not None:
                    return action
                iteration += 1
        finally:
            self._iteration = outer
        return None

    def _run_segment(self, item: Item) -> str | None:
        self._check()
        self._segment = item["index"]
        label = {"label": item["label"]} if "label" in item else {}
        self._event("segment_start", {"segment": self._segment, **label})
        if item["seg"] == "set_range":
            if item.get("current_range") is not None:
                current_range = item["current_range"]
                self._analog.fixed_range = None if current_range == "auto" else current_range
            return None
        mode = item.get("mode", self._mode)
        if mode != self._mode:
            self._mode, self._known_setpoint = mode, False
        return self._run_levels(item, self._levels(item))

    def _levels(self, item: Item) -> Iterator[Level]:
        """Yield the setpoints of a segment with their start and end times."""
        analog = self._analog
        if item["seg"] != "ramp":
            end = math.inf if item["t"] is None else item["t"]
            analog.open_circuit = item["seg"] == "ocp"
            yield item.get("value", math.nan), 0.0, end
            if analog.open_circuit:
                analog.open_circuit = self._known_setpoint = False
            return
        explicit = item["from"] is not None
        if explicit:
            start = item["from"]
        elif self._known_setpoint:
            start = analog.setpoint
        else:  # continue smoothly from the measured value
            start = self._state.E if self._mode == "pot" else self._state.I
        duration = item["step"] / item["rate"]
        for k, value in enumerate(ramp_levels(start, item["to"], item["step"], explicit)):
            yield value, k * duration, (k + 1) * duration

    def _run_levels(self, item: Item, levels: Iterator[Level]) -> str | None:
        analog = self._analog
        recording = item.get("record", True)
        t_start = self.t
        t_seg = charge_seg = 0.0
        previous: State | None = None
        for value, start, end in levels:
            if not analog.open_circuit:
                analog.mode, analog.setpoint = self._mode, value
                self._known_setpoint = True
            mean_t = mean_E = mean_charge = 0.0
            mean_flags = PointFlag(0)
            for t, act in self._schedule(item, start, end):
                dt = t - t_seg
                self._check()
                state = self._state = analog.advance(dt)
                t_seg = t
                self.t = t_start + t_seg
                self._pace()
                self._charge += state.charge
                charge_seg += state.charge
                mean_t += dt
                mean_E += state.E * dt
                mean_charge += state.charge
                mean_flags |= state.flags
                if act & _Act.POINT and recording:
                    self._record(state.E, state.I, state.flags)
                if act & _Act.MEAN and recording:
                    self._record(mean_E / mean_t, mean_charge / mean_t, mean_flags)
                if act & _Act.OPEN:
                    mean_t = mean_E = mean_charge = 0.0
                    mean_flags = PointFlag(0)
                if item["stop"]:
                    values = {
                        "E": state.E,
                        "I": state.I,
                        "Q": self._charge,
                        "Q_seg": charge_seg,
                        "t_seg": t_seg,
                        "E_ce": state.E_ce,
                        "din0": 0.0,
                        "din1": 0.0,
                        "din2": 0.0,
                        "din3": 0.0,
                    }
                    if previous is not None and dt > 0:
                        values["dEdt"] = (state.E - previous.E) / dt
                        values["dIdt"] = (state.I - previous.I) / dt
                    previous = state
                    action = self._check_stops(item["stop"], values)
                    if action is not None:
                        if analog.open_circuit:
                            analog.open_circuit = self._known_setpoint = False
                        return action
        return None

    def _schedule(self, item: Item, start: float, end: float) -> Iterator[tuple[float, _Act]]:
        """Yield the times within one level at which something has to be done."""
        sample = item["sample"]
        duration = end - start
        spacing = duration
        streams: list[Iterable[tuple[float, _Act]]] = []
        per_step = sample.get("per_step")
        if per_step is None:
            spacing = min(duration, sample["interval"])
            streams.append(_grid(sample["interval"], start, end, _Act.POINT))
        elif per_step == "all":
            streams.append(_grid(self._adc_period, start, end, _Act.POINT))
        elif per_step == "start":
            streams.append([(start + sample["avg"] * duration, _Act.MEAN)])
        else:
            if sample["avg"] < 1:
                streams.append([(end - sample["avg"] * duration, _Act.OPEN)])
            streams.append([(end, _Act.MEAN)])
        if item["stop"]:
            tick = min(max(spacing / _TICKS_PER_POINT, self._adc_period), _MAX_TICK)
            streams.append(_grid(tick, start, end, _Act.NONE))
        if math.isfinite(end):
            streams.append([(end, _Act.NONE)])
        return _merge(*streams)

    def _check_stops(self, stops: list[dict[str, Any]], values: dict[str, float]) -> str | None:
        for i, cond in enumerate(stops):
            value = values.get(cond["if"])
            if value is not None and _OPERATORS[cond["op"]](value, cond["value"]):
                action = str(cond["action"])
                details = {"segment": self._segment, "condition": i, "action": action}
                self._event("stop_condition", details)
                return action
        return None

    def _check(self) -> None:
        """End the run if it was interrupted or the host is gone."""
        if self._interrupt is not None:
            raise _Interrupted(self._interrupt)
        if not self._link_alive():
            raise _Interrupted("disconnected")

    def _pace(self) -> None:
        """Wait until the simulated time is due."""
        if self._speed == 0:
            return
        due = self._wall_start + self.t / self._speed
        while (remaining := due - time.monotonic()) > 0:
            if self._rows and time.monotonic() - self._last_flush >= _FLUSH_INTERVAL:
                self._flush()
            self._wake.wait(min(remaining, 0.05))
            self._check()

    # --- Output ---------------------------------------------------------------------

    def _record(self, E: float, I: float, flags: PointFlag) -> None:
        analog = self._analog
        before = analog.active_range
        analog.select_range(I)
        if self._range_known and analog.active_range != before:
            flags |= PointFlag.RANGE_CHANGED
            self._event("range_change", {"from": before, "to": analog.active_range})
        self._range_known = True
        E_meas, I_meas, overload = analog.measure(E, I)
        flags |= overload
        for flag, kind in (
            (PointFlag.CURRENT_OVERLOAD, "overload"),
            (PointFlag.COMPLIANCE, "compliance"),
        ):
            if flags & flag and not self._active_flags & flag:
                self._event(kind)
        self._active_flags = flags
        controlled = not analog.open_circuit
        row = {
            "t": self.t,
            "E": E_meas,
            "I": I_meas,
            "E_set": analog.setpoint if controlled and self._mode == "pot" else math.nan,
            "I_set": analog.setpoint if controlled and self._mode == "gal" else math.nan,
            "E_ce": -E if controlled else 0.0,
            "current_range": analog.active_range,
            "flags": int(flags),
            "I_fwd": math.nan,
            "I_rev": math.nan,
            "Q": self._charge,
            "segment": self._segment,
            "loop": self._iteration & 0xFFFF,
            "tag": 0,
        }
        self._rows.append([row[name] for name in self._columns])
        self._n_points += 1
        if len(self._rows) >= self._block_points:
            self._flush()

    def _flush(self, final: bool = False) -> None:
        """Send the collected points, waiting while the host is behind."""
        while not final and self._backlog() > _MAX_BACKLOG:
            self._check()
            time.sleep(0.001)
        self._last_flush = time.monotonic()
        if not self._rows:
            return
        columns = dict(zip(self._columns, zip(*self._rows, strict=True), strict=True))
        self._send(MsgType.DATA, encode_data_block(self.method_id, self._block_index, columns))
        self._block_index += 1
        self._rows = []

    def _event(self, kind: str, data: dict[str, Any] | None = None, final: bool = False) -> None:
        self._flush(final)  # keep events and data in order
        self._send(MsgType.EVENT, {"t": self.t, "kind": kind, **(data or {})})
