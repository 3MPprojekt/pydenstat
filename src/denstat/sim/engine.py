"""Execution of ``SEQUENCE`` methods in the simulated firmware (SPEC §5.1)."""

import heapq
import math
import operator
import time
from collections.abc import Callable, Iterable, Iterator
from enum import IntFlag
from typing import Any

from denstat.framing import MAX_PAYLOAD_SIZE
from denstat.protocol import STANDARD_COLUMNS, MsgType, PointFlag, encode_data_block
from denstat.sequence import TRAINS, Item, ramp_levels, train_levels, train_window
from denstat.sim.analog import State
from denstat.sim.base import SimRun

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


Level = tuple[float, float, float, str | None]
"""Setpoint, start and end time within the segment; phase of a train."""

_Sample = tuple[float, float, PointFlag]
"""Averaged E, I and flags."""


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


class SequenceRun(SimRun):
    """One run of a sequence; for the other parameters see `SimRun`.

    Parameters
    ----------
    items : list
        Output of `denstat.sequence.resolve_items`.
    params : dict
        The ``SEQUENCE`` parameters.
    """

    def __init__(self, *, items: list[Item], params: dict[str, Any], **options: Any) -> None:
        super().__init__(**options)
        self._items = items
        self._columns = [STANDARD_COLUMNS[i].name for i in params["columns"]]
        row_bytes = 8 * len(self._columns)  # upper bound
        header_bytes = 9 + len(self._columns)
        self._block_points = min(_MAX_BLOCK_POINTS, (MAX_PAYLOAD_SIZE - header_bytes) // row_bytes)
        self._rows: list[list[float]] = []
        self._block_index = 0
        self._last_flush = time.monotonic()

        self._mode = params["mode"]
        self._known_setpoint = False  # whether the setpoint belongs to the present mode
        self._charge = 0.0
        self._segment = 0
        self._iteration = 0
        self._range_known = False
        self._active_flags = PointFlag(0)

    # --- Control flow ---------------------------------------------------------------

    def _execute(self) -> str:
        return "error" if self._run_items(self._items) == "abort" else "completed"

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
            if item.get("bandwidth") is not None:
                self._analog.bandwidth = item["bandwidth"]
            return None
        if item["seg"] == "set_io":
            self._io.set(item.get("dout"), item.get("aout"))
            if item.get("trigger_pulse_s") is not None:
                self._io.pulses.append((self.t, item["trigger_pulse_s"]))
            return None
        mode = item.get("mode", self._mode)
        if mode != self._mode:
            self._mode, self._known_setpoint = mode, False
        return self._run_levels(item, self._levels(item))

    def _present_value(self) -> float:
        """Return the last setpoint, or the measured value if there is none."""
        if self._known_setpoint:
            return self._analog.setpoint
        return self._state.E if self._mode == "pot" else self._state.I

    def _levels(self, item: Item) -> Iterator[Level]:
        """Yield the setpoints of a segment with their start and end times."""
        analog = self._analog
        if item["seg"] in TRAINS:
            start = 0.0
            for value, duration, phase in train_levels(item):
                yield value, start, start + duration, phase
                start += duration
            return
        if item["seg"] == "wait_trigger":
            due = self._io.next_edge(self.t, item["edge"]) - self.t
            timeout = item["timeout"] or math.inf
            yield self._present_value(), 0.0, min(due, timeout), None
            if due <= timeout:  # not reached after a stop condition
                self._event("trigger_in")
            return
        if item["seg"] != "ramp":
            end = math.inf if item["t"] is None else item["t"]
            analog.open_circuit = item["seg"] == "ocp"
            yield item.get("value", math.nan), 0.0, end, None
            if analog.open_circuit:
                analog.open_circuit = self._known_setpoint = False
            return
        explicit = item["from"] is not None
        start = item["from"] if explicit else self._present_value()
        duration = item["step"] / item["rate"]
        for k, value in enumerate(ramp_levels(start, item["to"], item["step"], explicit)):
            yield value, k * duration, (k + 1) * duration, None

    def _run_levels(self, item: Item, levels: Iterator[Level]) -> str | None:
        analog = self._analog
        recording = item.get("record", True)
        t_start = self.t
        t_seg = charge_seg = 0.0
        previous: State | None = None
        train_samples: dict[str, _Sample] = {}
        for value, start, end, phase in levels:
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
                    mean = (mean_E / mean_t, mean_charge / mean_t, mean_flags)
                    if phase is None:
                        self._record(*mean)
                    elif "points" in item["sample"]:
                        if f"{phase}_end" in item["sample"]["points"]:
                            self._record(*mean, tag=1 if phase == "pulse" else 2)
                    else:
                        train_samples[phase] = mean
                        if len(train_samples) == 2:
                            self._record_period(item, train_samples)
                            train_samples = {}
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
                        **{f"din{i}": float(on) for i, on in enumerate(self._io.din)},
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
        if "interval" in sample:
            spacing = min(duration, sample["interval"])
            streams.append(_grid(sample["interval"], start, end, _Act.POINT))
        elif item["seg"] in TRAINS:
            # Both samples of a period are averaged over the same time.
            window = train_window(item)
            if window < duration - _EPS:
                streams.append([(end - window, _Act.OPEN)])
            streams.append([(end, _Act.MEAN)])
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

    def _idle(self) -> None:
        if self._rows and time.monotonic() - self._last_flush >= _FLUSH_INTERVAL:
            self._flush()

    # --- Output ---------------------------------------------------------------------

    def _record_period(self, item: Item, samples: dict[str, _Sample]) -> None:
        """Record one row for a period of a pulse or square train."""
        E_pulse, I_fwd, flags_pulse = samples["pulse"]
        E_base, I_rev, flags_base = samples["base"]
        setpoint = self._analog.setpoint
        if item["seg"] == "square_train":
            # The last half-cycle is base - amplitude; report the level between both.
            E, base = (E_pulse + E_base) / 2, setpoint + item["amplitude"]
        elif item["base_step"] == 0:
            E, base = E_pulse, setpoint
        else:
            E, base = E_base, setpoint - item["pulse"]
        self._record(E, I_fwd, flags_pulse | flags_base, I_rev=I_rev, setpoint=base)

    def _record(
        self,
        E: float,
        I: float,
        flags: PointFlag,
        *,
        I_rev: float | None = None,
        setpoint: float | None = None,
        tag: int = 0,
    ) -> None:
        analog = self._analog
        flags |= self._trigger_flag()
        if setpoint is None:
            setpoint = analog.setpoint
        before = analog.active_range
        analog.select_range(I if I_rev is None else max(I, I_rev, key=abs))
        if self._range_known and analog.active_range != before:
            flags |= PointFlag.RANGE_CHANGED
            self._event("range_change", {"from": before, "to": analog.active_range})
        self._range_known = True
        E_meas, I_meas, overload = analog.measure(E, I)
        flags |= overload
        I_fwd_meas = I_rev_meas = math.nan
        if I_rev is not None:
            I_fwd_meas = I_meas
            _, I_rev_meas, overload = analog.measure(E, I_rev)
            I_meas = I_fwd_meas - I_rev_meas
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
            "E_set": setpoint if controlled and self._mode == "pot" else math.nan,
            "I_set": setpoint if controlled and self._mode == "gal" else math.nan,
            "E_ce": -E if controlled else 0.0,
            "current_range": analog.active_range,
            "flags": int(flags),
            "I_fwd": I_fwd_meas,
            "I_rev": I_rev_meas,
            "Q": self._charge,
            "segment": self._segment,
            "loop": self._iteration & 0xFFFF,
            "tag": tag,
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
