"""Builder and validator for the ``SEQUENCE`` technique (SPEC §5.1, §6.3).

The builder functions return plain dictionaries in the protocol's format.
"""

import copy
import math
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from denstat.errors import ParameterError
from denstat.info import DeviceInfo
from denstat.io import EDGES, check_outputs, check_pulse
from denstat.methods import Estimate, Method, check_index
from denstat.protocol import STANDARD_COLUMNS

Item = dict[str, Any]
"""A segment or loop."""

DEFAULT_COLUMNS = ("t", "E", "I", "current_range", "flags", "segment")
DEFAULT_INTERVAL = 0.01
DEFAULT_AVG = 0.2

_EPS = 1e-9
_STOP_VARIABLES = {"E", "I", "Q", "Q_seg", "t_seg", "E_ce", "dEdt", "dIdt"} | {
    f"din{i}" for i in range(4)
}
_STOP_OPERATORS = {">", ">=", "<", "<="}
_STOP_ACTIONS = {"next", "end_loop", "end", "abort"}
_COMMON_FIELDS = {"seg", "label", "mode", "record", "sample", "stop"}
_FIELDS = {
    "hold": {"value", "t"},
    "ramp": {"from", "to", "rate", "step"},
    "pulse_train": {
        "base_from",
        "base_to",
        "base_step",
        "pulse",
        "t_pulse",
        "t_period",
        "pulse_step",
        "n_pulses",
    },
    "square_train": {"base_from", "base_to", "base_step", "amplitude", "frequency"},
    "ocp": {"t"},
    "set_range": {"current_range", "bandwidth"},
    "set_io": {"dout", "aout", "trigger_pulse_s"},
    "wait_trigger": {"edge", "timeout"},
}
TRAINS = {"pulse_train", "square_train"}
_SAMPLE_POINTS = {"pulse_end", "base_end"}


# --- Builder ------------------------------------------------------------------------


def sample(
    *,
    interval: float | None = None,
    per_step: str | None = None,
    points: list[str] | None = None,
    avg: float | None = None,
) -> dict[str, Any]:
    """Describe when points are recorded.

    Parameters
    ----------
    interval : float, optional
        Record periodically, every `interval` s.
    per_step : str, optional
        For ramps: ``"end"`` or ``"start"`` records one averaged point per step,
        ``"all"`` records every ADC sample. For trains, ``"end"`` records one point per
        period, which is the default.
    points : list of str, optional
        For trains: record ``"pulse_end"`` and/or ``"base_end"`` as separate points.
    avg : float, optional
        Fraction of each step to average over, 0 to 1; default 0.2.
    """
    given = {"interval": interval, "per_step": per_step, "points": points, "avg": avg}
    return {key: value for key, value in given.items() if value is not None}


def stop(variable: str, op: str, value: float, action: str = "next") -> dict[str, Any]:
    """Describe a stop condition.

    Parameters
    ----------
    variable : str
        ``E``, ``I``, ``Q``, ``Q_seg``, ``t_seg``, ``E_ce``, ``dEdt``, ``dIdt`` or
        ``din0`` to ``din3``.
    op : str
        ``>``, ``>=``, ``<`` or ``<=``.
    value : float
        Threshold in SI units.
    action : str, optional
        ``"next"``, ``"end_loop"``, ``"end"`` or ``"abort"``.
    """
    return {"if": variable, "op": op, "value": value, "action": action}


def _segment(kind: str, fields: Item, options: Mapping[str, Any]) -> Item:
    unknown = set(options) - (_COMMON_FIELDS - {"seg"})
    if unknown:
        raise TypeError(f"{kind}() got an unexpected keyword argument {min(unknown)!r}")
    return {"seg": kind, **fields, **{k: v for k, v in options.items() if v is not None}}


def hold(value: float, t: float | None, **options: Any) -> Item:
    """Hold a potential in V or current in A.

    Parameters
    ----------
    value : float
        Potential (mode ``"pot"``) or current (mode ``"gal"``).
    t : float or None
        Duration in s; ``None`` holds until a stop condition fires.
    **options
        Common segment options: `label`, `mode`, `record`, `sample` and `stop`.
    """
    return _segment("hold", {"value": value, "t": t}, options)


def ramp(start: float | None, to: float, *, rate: float, step: float, **options: Any) -> Item:
    """Ramp linearly, as a staircase.

    Parameters
    ----------
    start : float or None
        First value; ``None`` continues from the current value.
    to : float
        Final value.
    rate : float
        Positive rate in V/s or A/s.
    step : float
        Positive step height in V or A.
    **options
        Common segment options; see `hold`.
    """
    return _segment("ramp", {"from": start, "to": to, "rate": rate, "step": step}, options)


def pulse_train(
    base_from: float,
    base_to: float,
    base_step: float,
    *,
    pulse: float,
    t_pulse: float,
    t_period: float,
    pulse_step: float | None = None,
    n_pulses: int | None = None,
    **options: Any,
) -> Item:
    """Apply pulses on a staircase. Each period ends with its pulse.

    Parameters
    ----------
    base_from, base_to : float
        First and last base value.
    base_step : float
        Positive step height; 0 for a constant base, which needs `n_pulses`.
    pulse : float
        Signed height of the first pulse, relative to the base.
    t_pulse, t_period : float
        Duration of a pulse and of a whole period in s.
    pulse_step : float, optional
        Signed change of the pulse height from pulse to pulse.
    n_pulses : int, optional
        Number of periods, for a constant base only.
    **options
        Common segment options; see `hold`.
    """
    fields: Item = {
        "base_from": base_from,
        "base_to": base_to,
        "base_step": base_step,
        "pulse": pulse,
        "t_pulse": t_pulse,
        "t_period": t_period,
    }
    if pulse_step is not None:
        fields["pulse_step"] = pulse_step
    if n_pulses is not None:
        fields["n_pulses"] = n_pulses
    return _segment("pulse_train", fields, options)


def square_train(
    base_from: float,
    base_to: float,
    base_step: float,
    *,
    amplitude: float,
    frequency: float,
    **options: Any,
) -> Item:
    """Apply a square wave on a staircase, one cycle per step.

    Parameters
    ----------
    base_from, base_to : float
        First and last base value.
    base_step : float
        Positive step height.
    amplitude : float
        Signed amplitude; the forward half-cycle at ``base + amplitude`` comes first.
    frequency : float
        Frequency in Hz.
    **options
        Common segment options; see `hold`.
    """
    fields = {
        "base_from": base_from,
        "base_to": base_to,
        "base_step": base_step,
        "amplitude": amplitude,
        "frequency": frequency,
    }
    return _segment("square_train", fields, options)


def ocp(t: float | None, **options: Any) -> Item:
    """Measure the open-circuit potential for `t` s; for options see `hold`."""
    return _segment("ocp", {"t": t}, options)


def set_range(
    current_range: int | str | None = None, bandwidth: int | str | None = None, **options: Any
) -> Item:
    """Change current range and bandwidth; ``None`` leaves a setting unchanged."""
    fields = {"current_range": current_range, "bandwidth": bandwidth}
    return _segment("set_range", fields, options)


def set_io(
    *,
    dout: list[bool | None] | None = None,
    aout: float | None = None,
    trigger_pulse_s: float | None = None,
    **options: Any,
) -> Item:
    """Change auxiliary outputs; ``None`` leaves a setting unchanged.

    Parameters
    ----------
    dout : list of bool or None, optional
        Level of every digital output.
    aout : float, optional
        Analog output in V.
    trigger_pulse_s : float, optional
        Send a trigger pulse of this length in s.
    **options
        Common segment options; see `hold`.
    """
    fields = {"dout": dout, "aout": aout, "trigger_pulse_s": trigger_pulse_s}
    return _segment("set_io", fields, options)


def wait_trigger(edge: str = "rising", timeout: float = 0.0, **options: Any) -> Item:
    """Hold the current value until a trigger arrives.

    Points are recorded as in `hold`, unless ``record=False`` is given. The event
    ``trigger_in`` tells an arrived trigger from a timeout.

    Parameters
    ----------
    edge : str, optional
        ``"rising"`` or ``"falling"``.
    timeout : float, optional
        Continue without a trigger after this time in s; 0 waits forever.
    **options
        Common segment options; see `hold`.
    """
    return _segment("wait_trigger", {"edge": edge, "timeout": timeout}, options)


def loop(count: int, items: Iterable[Item], label: str | None = None) -> Item:
    """Repeat `items`.

    Parameters
    ----------
    count : int
        Number of repetitions; 0 repeats until a stop condition ends the loop.
    items : iterable
        Segments and loops.
    label : str, optional
        Name of the loop.
    """
    item: Item = {"loop": count, "items": list(items)}
    if label is not None:
        item["label"] = label
    return item


def _column_id(column: str | int) -> int:
    for col in STANDARD_COLUMNS.values():
        if column in (col.name, col.id):
            return col.id
    raise ParameterError(f"unknown column {column!r}")


class Sequence(Method):
    """A freely programmed waveform.

    Parameters
    ----------
    items : iterable
        Segments and loops, made with the functions in this module.
    mode : str, optional
        Initial control mode, ``"pot"`` or ``"gal"``.
    columns : iterable of str or int, optional
        Names or ids of the columns to record.
    **common
        Common options; see `Method`.
    """

    def __init__(
        self,
        items: Iterable[Item],
        *,
        mode: str = "pot",
        columns: Iterable[str | int] = DEFAULT_COLUMNS,
        **common: Any,
    ) -> None:
        params = {
            "mode": mode,
            "columns": [_column_id(column) for column in columns],
            "items": list(items),
        }
        super().__init__("SEQUENCE", params, **common)


# --- Validation and interpretation --------------------------------------------------


def ramp_levels(start: float, to: float, step: float, include_start: bool) -> list[float]:
    """Return the levels of a staircase ramp, ending exactly at `to`."""
    count = math.ceil(abs(to - start) / step - _EPS)
    signed = math.copysign(step, to - start)
    first = 0 if include_start else 1
    return [to if k == count else start + k * signed for k in range(first, count + 1)]


def count_periods(item: Item) -> int:
    """Return the number of periods of a pulse or square train."""
    if item["base_step"] == 0:
        return int(item["n_pulses"])
    steps: float = abs(item["base_to"] - item["base_from"]) / item["base_step"]
    return math.ceil(steps - _EPS) + 1


def train_window(item: Item) -> float:
    """Return the time in s over which both samples of a period are averaged."""
    t_pulse: float = 0.5 / item["frequency"] if item["seg"] == "square_train" else item["t_pulse"]
    avg: float = item["sample"]["avg"]
    return avg * t_pulse


def train_levels(item: Item) -> Iterator[tuple[float, float, str]]:
    """Yield value, duration in s and phase (``"base"``, ``"pulse"``) of a valid train."""
    if item["base_step"] == 0:
        bases = [item["base_from"]] * item["n_pulses"]
    else:
        bases = ramp_levels(item["base_from"], item["base_to"], item["base_step"], True)
    for k, base in enumerate(bases):
        if item["seg"] == "square_train":
            half = 0.5 / item["frequency"]
            yield base + item["amplitude"], half, "pulse"
            yield base - item["amplitude"], half, "base"
        else:
            yield base, item["t_period"] - item["t_pulse"], "base"
            yield base + item["pulse"] + k * item.get("pulse_step", 0.0), item["t_pulse"], "pulse"


def _number(item: Item, key: str, path: str, *, positive: bool = False) -> float:
    if key not in item:
        raise ParameterError(f"{path}: {key} is missing")
    value = item[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ParameterError(f"{path}: {key} = {value!r} is not a finite number")
    if positive and value <= 0:
        raise ParameterError(f"{path}: {key} = {value} must be positive")
    return float(value)


def resolve_items(params: Mapping[str, Any], info: DeviceInfo) -> list[Item]:
    """Check the structure of a sequence and fill in inherited settings.

    Parameters
    ----------
    params : mapping
        ``SEQUENCE`` parameters.
    info : DeviceInfo
        Device limits.

    Returns
    -------
    list of dict
        A copy of the items. Segments have a complete ``sample`` and ``stop``, and
        segments and loops are numbered by ``index`` in order of description.

    Raises
    ------
    ParameterError
        If the structure is invalid.
    """
    unknown = set(params) - {"mode", "columns", "items"}
    if unknown:
        raise ParameterError(f"unknown parameter {min(unknown)!r}")
    if params.get("mode") not in ("pot", "gal"):
        raise ParameterError(f"mode = {params.get('mode')!r} is not 'pot' or 'gal'")
    columns = params.get("columns")
    if not isinstance(columns, list) or not columns or len(set(columns)) != len(columns):
        raise ParameterError("columns must be a list of different column ids")
    for column in columns:
        if column not in STANDARD_COLUMNS or column == 8:  # cycle is derived in the driver
            raise ParameterError(f"column {column!r} is not available in a sequence")
    resolver = _Resolver(info)
    items = resolver.resolve(params.get("items"), "items", depth=0)
    if resolver.n_segments > info.sequence.max_segments:
        raise ParameterError(
            f"the sequence has {resolver.n_segments} segments, "
            f"the device accepts at most {info.sequence.max_segments}"
        )
    return items


class _Resolver:
    """Structural checks that do not depend on the execution order."""

    def __init__(self, info: DeviceInfo) -> None:
        self.info = info
        self.n_segments = 0
        self.n_loops = 0
        self.sample: dict[str, Any] = {"interval": DEFAULT_INTERVAL}
        self.interval = DEFAULT_INTERVAL
        self.train_sample: dict[str, Any] = {"per_step": "end", "avg": DEFAULT_AVG}

    def resolve(self, items: Any, path: str, depth: int) -> list[Item]:
        if not isinstance(items, list) or not items:
            raise ParameterError(f"{path} must be a list with at least one item")
        resolved = []
        for i, item in enumerate(items):
            item_path = f"{path}[{i}]"
            if not isinstance(item, dict) or ("seg" in item) == ("loop" in item):
                raise ParameterError(f"{item_path} is neither a segment nor a loop")
            if "label" in item and not isinstance(item["label"], str):
                raise ParameterError(f"{item_path}: label is not a string")
            if "loop" in item:
                resolved.append(self._loop(item, item_path, depth + 1))
            else:
                resolved.append(self._segment(item, f"{item_path} ({item['seg']})", depth))
        return resolved

    def _loop(self, item: Item, path: str, depth: int) -> Item:
        if depth > self.info.sequence.max_loop_depth:
            limit = self.info.sequence.max_loop_depth
            raise ParameterError(f"{path}: loops are nested deeper than {limit} levels")
        if set(item) - {"loop", "label", "items"}:
            raise ParameterError(f"{path}: unknown field in loop")
        count = item["loop"]
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ParameterError(f"{path}: loop = {count!r} is not a count")
        index = self.n_loops
        self.n_loops += 1
        items = self.resolve(item.get("items"), f"{path}.items", depth)
        if count == 0 and not _can_end(items, own_loop=True):
            raise ParameterError(f"{path}: an endless loop needs a stop condition that ends it")
        return {**item, "items": items, "index": index}

    def _segment(self, item: Item, path: str, depth: int) -> Item:
        kind = item["seg"]
        if not isinstance(kind, str) or kind not in _FIELDS:
            raise ParameterError(f"{path}: unknown segment kind")
        unknown = set(item) - _COMMON_FIELDS - _FIELDS[kind]
        if unknown:
            raise ParameterError(f"{path}: unknown field {min(unknown)!r}")
        if item.get("mode", "pot") not in ("pot", "gal"):
            raise ParameterError(f"{path}: mode = {item['mode']!r} is not 'pot' or 'gal'")
        if not isinstance(item.get("record", True), bool):
            raise ParameterError(f"{path}: record is not a bool")
        resolved = copy.deepcopy(item)
        resolved["index"] = self.n_segments
        self.n_segments += 1
        resolved["stop"] = self._stops(item.get("stop"), path, depth)
        if kind in TRAINS:
            if "sample" in item:
                self._set_train_sample(item["sample"], path)
            resolved["sample"] = dict(self.train_sample)
            return resolved
        if "sample" in item:
            self._set_sample(item["sample"], path, steps=kind == "ramp")
        resolved["sample"] = dict(self.sample)
        if kind == "set_io":
            self._check_io(item, path)
        if kind in ("hold", "ocp", "wait_trigger"):  # no steps to inherit per_step for
            resolved["sample"] = {"interval": self.interval}
        if kind == "wait_trigger":
            self._wait(resolved, path)
        if kind in ("hold", "ocp") and (item.get("t") is not None or not resolved["stop"]):
            _number(item, "t", path, positive=True)
        return resolved

    def _check_io(self, item: Item, path: str) -> None:
        try:
            check_outputs(item.get("dout"), item.get("aout"), self.info.io)
            if item.get("trigger_pulse_s") is not None:
                check_pulse("trigger_pulse_s", item["trigger_pulse_s"], self.info.io)
        except ParameterError as exc:
            raise ParameterError(f"{path}: {exc}") from None

    def _wait(self, resolved: Item, path: str) -> None:
        """Check a wait_trigger segment and fill in its defaults."""
        if not self.info.io.trigger:
            raise ParameterError(f"{path}: the device has no trigger")
        if resolved.setdefault("edge", "rising") not in EDGES:
            raise ParameterError(
                f"{path}: edge = {resolved['edge']!r} is not 'rising' or 'falling'"
            )
        resolved.setdefault("timeout", 0.0)
        timeout = _number(resolved, "timeout", path)
        if timeout < 0:
            raise ParameterError(f"{path}: timeout = {timeout} must not be negative")

    def _set_sample(self, given: Any, path: str, steps: bool) -> None:
        max_rate = self.info.max_sample_rate
        if not isinstance(given, dict) or ("interval" in given) == ("per_step" in given):
            raise ParameterError(f"{path}: sample needs either interval or per_step")
        if "interval" in given:
            if set(given) != {"interval"}:
                raise ParameterError(f"{path}: interval cannot be combined with other settings")
            interval = _number(given, "interval", path, positive=True)
            if interval * max_rate < 1 - _EPS:
                raise ParameterError(
                    f"{path}: interval = {interval} s is shorter than {1 / max_rate} s"
                )
            self.interval = interval
            self.sample = {"interval": interval}
            return
        if not steps:
            raise ParameterError(f"{path}: per_step sampling is only possible for ramps")
        if set(given) - {"per_step", "avg"} or given["per_step"] not in ("end", "start", "all"):
            raise ParameterError(f"{path}: invalid sample setting {given!r}")
        self.sample = {"per_step": given["per_step"], "avg": self._avg(given, path)}

    def _set_train_sample(self, given: Any, path: str) -> None:
        """Set the sampling of trains, which is independent of other segments."""
        if not isinstance(given, dict) or ("points" in given) == ("per_step" in given):
            raise ParameterError(f"{path}: sample of a train needs either per_step or points")
        points = given.get("points")
        if (
            set(given) - {"per_step", "points", "avg"}
            or given.get("per_step", "end") != "end"
            or ("points" in given and (not isinstance(points, list) or not points))
            or not set(points or []) <= _SAMPLE_POINTS
        ):
            raise ParameterError(f"{path}: invalid sample setting {given!r} for a train")
        self.train_sample = {**given, "avg": self._avg(given, path)}

    @staticmethod
    def _avg(given: dict[str, Any], path: str) -> float:
        avg = _number({"avg": DEFAULT_AVG, **given}, "avg", path, positive=True)
        if avg > 1:
            raise ParameterError(f"{path}: avg = {avg} is above 1")
        return avg

    def _stops(self, stops: Any, path: str, depth: int) -> list[dict[str, Any]]:
        if stops is None:
            return []
        if not isinstance(stops, list):
            raise ParameterError(f"{path}: stop is not a list")
        if len(stops) > self.info.sequence.max_stop_conditions:
            limit = self.info.sequence.max_stop_conditions
            raise ParameterError(f"{path}: more than {limit} stop conditions")
        for cond in stops:
            if not isinstance(cond, dict) or set(cond) != {"if", "op", "value", "action"}:
                raise ParameterError(f"{path}: invalid stop condition {cond!r}")
            for key, allowed in (
                ("if", _STOP_VARIABLES),
                ("op", _STOP_OPERATORS),
                ("action", _STOP_ACTIONS),
            ):
                if cond[key] not in allowed:
                    raise ParameterError(f"{path}: stop condition has invalid {key} {cond[key]!r}")
            _number(cond, "value", f"{path}: stop condition")
            if cond["action"] == "end_loop" and depth == 0:
                raise ParameterError(f"{path}: end_loop is used outside a loop")
        return copy.deepcopy(stops)


def _can_end(items: list[Item], own_loop: bool) -> bool:
    """Return whether a stop condition in `items` can end the enclosing loop."""
    actions = {"end", "abort"} | ({"end_loop"} if own_loop else set())
    return any(
        _can_end(item["items"], own_loop=False)
        if "loop" in item
        else any(cond["action"] in actions for cond in item["stop"])
        for item in items
    )


@dataclass
class _State:
    """Settings carried from segment to segment during execution."""

    mode: str
    current_range: int | str
    value: float | None = None  # setpoint if known in advance


def check_sequence(
    params: Mapping[str, Any], common: Mapping[str, Any], info: DeviceInfo
) -> Estimate:
    """Validate ``SEQUENCE`` parameters against the limits in `info`.

    Returns
    -------
    tuple
        Upper bounds of duration in s and number of points; see `Method.estimate`.

    Raises
    ------
    ParameterError
        Naming the invalid item.
    """
    items = resolve_items(params, info)
    state = _State(params["mode"], common.get("current_range", "auto"))
    return _walk(items, "items", state, info)


def _add(a: Estimate, b: Estimate) -> Estimate:
    return (
        None if a[0] is None or b[0] is None else a[0] + b[0],
        None if a[1] is None or b[1] is None else a[1] + b[1],
    )


def _walk(items: list[Item], path: str, state: _State, info: DeviceInfo) -> Estimate:
    """Follow the execution order, updating `state`."""
    total: Estimate = (0.0, 0)
    for i, item in enumerate(items):
        if "seg" in item:
            result = _walk_segment(item, f"{path}[{i}] ({item['seg']})", state, info)
        else:
            count, inner = item["loop"], f"{path}[{i}].items"
            result = _walk(item["items"], inner, state, info)
            if count != 1:
                # From the second iteration on, all iterations start in the same state.
                again = _walk(item["items"], inner, state, info)
                if count == 0 or again[0] is None or again[1] is None:
                    result = (None, None)
                else:
                    result = _add(result, ((count - 1) * again[0], (count - 1) * again[1]))
        total = _add(total, result)
    return total


def _walk_segment(item: Item, path: str, state: _State, info: DeviceInfo) -> Estimate:
    kind = item["seg"]
    if kind == "set_io":
        return 0.0, 0
    if kind == "set_range":
        if item.get("current_range") is not None:
            if item["current_range"] != "auto":
                n_ranges = len(info.current_ranges)
                check_index(f"{path}: current_range", item["current_range"], n_ranges)
            state.current_range = item["current_range"]
        if item.get("bandwidth") not in (None, "auto"):
            check_index(f"{path}: bandwidth", item["bandwidth"], info.bandwidth_settings)
        return 0.0, 0
    mode = item.get("mode", state.mode)
    if mode != state.mode:
        state.mode, state.value = mode, None
    if kind == "ocp":
        state.value = None
        return _timed(item["t"], item)

    low, high = info.potential_range
    unit = "V"
    if mode == "gal":
        if not isinstance(state.current_range, int):
            raise ParameterError(f"{path}: galvanostatic control needs a fixed current_range")
        high = info.current_ranges[state.current_range]
        low, unit = -high, "A"

    if kind == "wait_trigger":
        return _timed(item["timeout"] or None, item)

    def setpoint(key: str) -> float:
        value = _number(item, key, path)
        if not low <= value <= high:
            raise ParameterError(
                f"{path}: {key} = {value} {unit} is outside {low} to {high} {unit}"
            )
        return value

    if kind == "hold":
        state.value = setpoint("value")
        return _timed(item["t"], item)

    if kind in TRAINS:
        duration = _check_train(item, path, info)
        extremes = list(_train_extremes(item))
        for value in extremes:
            if not low - _EPS <= value <= high + _EPS:
                raise ParameterError(
                    f"{path}: reaches {value:g} {unit}, outside {low} to {high} {unit}"
                )
        state.value = None if item["stop"] else extremes[-1]
        n_points = count_periods(item) * len(item["sample"].get("points", [0]))
        return duration, n_points if item.get("record", True) else 0

    to = setpoint("to")
    explicit = item.get("from") is not None
    start = setpoint("from") if explicit else state.value
    rate = _number(item, "rate", path, positive=True)
    step = _number(item, "step", path, positive=True)
    if rate / step > info.max_sample_rate * (1 + _EPS):
        raise ParameterError(
            f"{path}: rate / step = {rate / step:g} steps/s exceeds {info.max_sample_rate:g}"
        )
    state.value = None if item["stop"] else to  # a stop condition may end the ramp early
    if start is None:
        return None, None
    # Count arithmetically; a long ramp must not allocate all levels here.
    n_levels = math.ceil(abs(to - start) / step - _EPS) + (1 if explicit else 0)
    duration = n_levels * step / rate
    per_step = item["sample"].get("per_step")
    if per_step in ("end", "start"):
        return duration, n_levels if item.get("record", True) else 0
    if per_step == "all":
        item = {**item, "sample": {"interval": 1 / info.max_sample_rate}}
    return _timed(duration, item)


def _check_train(item: Item, path: str, info: DeviceInfo) -> float:
    """Check the fields of a train and return its duration in s."""
    for key in ("base_from", "base_to"):
        _number(item, key, path)
    step = _number(item, "base_step", path)
    period: float
    if item["seg"] == "square_train":
        _number(item, "base_step", path, positive=True)
        _number(item, "amplitude", path)
        period = 1 / _number(item, "frequency", path, positive=True)
        shortest, name = period / 2, "half a cycle"
    else:
        _number(item, "pulse", path)
        _number({"pulse_step": 0.0, **item}, "pulse_step", path)
        t_pulse = _number(item, "t_pulse", path, positive=True)
        period = _number(item, "t_period", path, positive=True)
        if t_pulse >= period:
            raise ParameterError(f"{path}: t_pulse = {t_pulse} s must be shorter than t_period")
        shortest, name = min(t_pulse, period - t_pulse), "a pulse or the time between pulses"
        n_pulses = item.get("n_pulses")
        if step < 0:
            raise ParameterError(f"{path}: base_step = {step} must not be negative")
        if step == 0:
            if isinstance(n_pulses, bool) or not isinstance(n_pulses, int) or n_pulses < 1:
                raise ParameterError(f"{path}: a constant base needs a positive n_pulses")
            if item["base_from"] != item["base_to"]:
                raise ParameterError(f"{path}: base_step = 0, but base_from and base_to differ")
        elif n_pulses is not None:
            raise ParameterError(f"{path}: n_pulses is only allowed if base_step is 0")
    if shortest * info.max_sample_rate < 1 - _EPS:
        raise ParameterError(f"{path}: {name} is shorter than {1 / info.max_sample_rate} s")
    return count_periods(item) * period


def _train_extremes(item: Item) -> Iterator[float]:
    """Yield the outermost values of a train, ending with its last value."""
    first, last = item["base_from"], item["base_to"]
    yield first
    yield last
    if item["seg"] == "square_train":
        amplitude = item["amplitude"]
        yield from (first + amplitude, first - amplitude, last + amplitude, last - amplitude)
    else:
        growth = (count_periods(item) - 1) * item.get("pulse_step", 0.0)
        yield from (first + item["pulse"], last + item["pulse"] + growth)


def _timed(duration: float | None, item: Item) -> Estimate:
    """Estimate a segment sampled periodically."""
    recording = item.get("record", True)
    if duration is None:
        return None, None if recording else 0
    points = math.floor(duration / item["sample"]["interval"] + 1e-6) if recording else 0
    return duration, points


__all__ = [
    "Item",
    "Sequence",
    "check_sequence",
    "hold",
    "loop",
    "ocp",
    "pulse_train",
    "ramp",
    "ramp_levels",
    "resolve_items",
    "sample",
    "set_io",
    "set_range",
    "square_train",
    "stop",
    "wait_trigger",
]
