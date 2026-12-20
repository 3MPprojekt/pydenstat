"""Measurement methods and their validation (SPEC §4.4, §5, §6.3)."""

import logging
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

import numpy.typing as npt

from denstat.errors import ParameterError
from denstat.info import DeviceInfo
from denstat.io import check_mux_channel
from denstat.protocol import encode_map

_log = logging.getLogger("denstat")

Estimate = tuple[float | None, int | None]
"""Duration in s and number of points; ``None`` if unbounded or unknown."""

SEQUENCE_SCHEMA = "builtin/sequence/1"

_TYPE_CHECKS: dict[str, type | tuple[type, ...]] = {
    "float": (int, float),
    "int": int,
    "bool": bool,
    "str": str,
    "list": (list, tuple),
}


def check_index(name: str, value: object, count: int) -> int:
    """Return `value` if it is an int from 0 to ``count - 1``, else raise `ParameterError`."""
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < count:
        raise ParameterError(f"{name} = {value!r} is not an index from 0 to {count - 1}")
    return value


def _has_type(value: object, type_name: str) -> bool:
    if isinstance(value, bool):
        return type_name == "bool"
    return isinstance(value, _TYPE_CHECKS[type_name])


def check_params(params: Mapping[str, Any], schema: Mapping[str, Any]) -> dict[str, Any]:
    """Validate parameters against an inline technique schema.

    Parameters
    ----------
    params : mapping
        Parameter values.
    schema : mapping
        The ``params`` map of a technique in ``INFO.techniques`` (SPEC §4.4).

    Returns
    -------
    dict
        The parameters, completed with defaults.

    Raises
    ------
    ParameterError
        Naming the first invalid, missing or unknown parameter.
    """
    unknown = sorted(set(params) - set(schema))
    if unknown:
        raise ParameterError(f"unknown parameter {unknown[0]!r}")
    result: dict[str, Any] = {}
    for name, spec in schema.items():
        if name in params:
            result[name] = _check_value(name, params[name], spec)
        elif "default" in spec:
            result[name] = spec["default"]
        elif spec.get("required", True):
            raise ParameterError(f"parameter {name!r} is missing")
    return result


def _check_value(name: str, value: Any, spec: Mapping[str, Any]) -> Any:
    types = str(spec.get("type", "")).split("|")
    if any(t not in _TYPE_CHECKS for t in types):
        _log.debug("parameter %s has a type unknown to this driver: %s", name, spec.get("type"))
        return value
    if not any(_has_type(value, t) for t in types):
        raise ParameterError(f"{name} = {value!r} is not of type {' or '.join(types)}")
    # In a union such as float|str, the enum restricts the strings only.
    if "enum" in spec and (isinstance(value, str) or len(types) == 1) and value not in spec["enum"]:
        raise ParameterError(f"{name} = {value!r} is not one of {spec['enum']}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        unit = f" {spec['unit']}" if spec.get("unit") else ""
        if not math.isfinite(value):
            raise ParameterError(f"{name} = {value} is not finite")
        if "min" in spec and value < spec["min"]:
            raise ParameterError(f"{name} = {value}{unit} is below {spec['min']}{unit}")
        if "max" in spec and value > spec["max"]:
            raise ParameterError(f"{name} = {value}{unit} is above {spec['max']}{unit}")
    return value


def check_common(common: Mapping[str, Any], info: DeviceInfo) -> None:
    """Validate the ``common`` map of ``METHOD_LOAD`` (SPEC §5.0)."""
    if common.get("current_range", "auto") != "auto":
        check_index("current_range", common["current_range"], len(info.current_ranges))
    if common.get("auto_range_min") is not None:
        check_index("auto_range_min", common["auto_range_min"], len(info.current_ranges))
    if common.get("bandwidth", "auto") != "auto":
        check_index("bandwidth", common["bandwidth"], info.bandwidth_settings)
    if not isinstance(common.get("cell_off_at_end", True), bool):
        raise ParameterError("cell_off_at_end is not a bool")
    trigger = common.get("trigger") or {}
    if set(trigger) - {"wait_in", "pulse_out"} or not all(
        isinstance(value, bool) for value in trigger.values()
    ):
        raise ParameterError(f"trigger = {trigger!r} may only contain bools wait_in and pulse_out")
    if any(trigger.values()) and not info.io.trigger:
        raise ParameterError("trigger is set, but the device has no trigger")
    if common.get("mux_channel") is not None:
        check_mux_channel(common["mux_channel"], info.io)


def check_payload(payload: Mapping[str, Any], info: DeviceInfo) -> tuple[dict[str, Any], Estimate]:
    """Validate a ``METHOD_LOAD`` payload against the limits in `info`.

    Returns
    -------
    params : dict
        The technique parameters, completed with defaults.
    estimate : tuple
        Duration in s and number of points.

    Raises
    ------
    ParameterError
        If anything is invalid or not supported by the device.
    """
    technique = payload["technique"]
    schema = info.techniques.get(technique)
    if schema is None:
        raise ParameterError(f"technique {technique!r} is not supported by this device")
    common = payload.get("common", {})
    check_common(common, info)
    if "params" in schema:
        params = check_params(payload["params"], schema["params"])
        if technique == "EIS":
            from denstat.eis import estimate_eis

            return params, estimate_eis(params)
        return params, (None, None)
    if schema.get("schema") == SEQUENCE_SCHEMA:
        from denstat.sequence import check_sequence

        return dict(payload["params"]), check_sequence(payload["params"], common, info)
    raise ParameterError(
        f"technique {technique!r} uses schema {schema.get('schema')!r}, "
        "which needs a newer driver version"
    )


@dataclass
class Method:
    """A measurement method using a native technique of the device.

    Use it directly for techniques the driver has no class for.

    Parameters
    ----------
    technique : str
        Native technique name, as listed in `DeviceInfo.techniques`.
    params : dict
        Technique parameters.
    current_range : int or "auto"
        Current range index; 0 is the largest.
    auto_range_min : int, optional
        Lowest-current range (highest index) allowed with ``current_range="auto"``.
    bandwidth : int or "auto"
        Control bandwidth index; 0 is the slowest.
    cell_off_at_end : bool
        Whether to switch the cell off after the run.
    trigger : dict, optional
        ``{"wait_in": bool, "pulse_out": bool}``: start only when a trigger arrives;
        send a trigger pulse at the start.
    mux_channel : int, optional
        Multiplexer channel to select; it stays selected after the run.
    """

    technique: str
    params: dict[str, Any] = field(default_factory=dict)
    current_range: int | Literal["auto"] = field(default="auto", kw_only=True)
    auto_range_min: int | None = field(default=None, kw_only=True)
    bandwidth: int | Literal["auto"] = field(default="auto", kw_only=True)
    cell_off_at_end: bool = field(default=True, kw_only=True)
    trigger: dict[str, bool] | None = field(default=None, kw_only=True)
    mux_channel: int | None = field(default=None, kw_only=True)

    def _common(self) -> dict[str, Any]:
        common: dict[str, Any] = {
            "current_range": self.current_range,
            "bandwidth": self.bandwidth,
            "cell_off_at_end": self.cell_off_at_end,
            "trigger": {"wait_in": False, "pulse_out": False, **(self.trigger or {})},
            "mux_channel": self.mux_channel,
        }
        if self.auto_range_min is not None:
            common["auto_range_min"] = self.auto_range_min
        return common

    def _options(self) -> dict[str, Any]:
        """Return the common options as given, for `to_dict`."""
        return {**self._common(), "trigger": self.trigger}

    def _payload(self, info: DeviceInfo) -> dict[str, Any]:
        """Return the ``METHOD_LOAD`` payload without validating it."""
        return {
            "technique": self.technique,
            "params": self.params,
            "common": self._common(),
            "meta": {},
        }

    def to_payload(self, info: DeviceInfo) -> dict[str, Any]:
        """Validate the method and return its ``METHOD_LOAD`` payload.

        Parameters
        ----------
        info : DeviceInfo
            The device to validate against.

        Raises
        ------
        ParameterError
            If the method is invalid for this device.
        """
        payload = self._payload(info)
        payload["params"], _ = check_payload(payload, info)
        size = len(encode_map(payload))
        if size > info.sequence.max_method_bytes:
            raise ParameterError(
                f"the encoded method has {size} bytes, "
                f"the device accepts at most {info.sequence.max_method_bytes}"
            )
        return payload

    def validate(self, info: DeviceInfo) -> None:
        """Raise `ParameterError` if the method is invalid for this device."""
        self.to_payload(info)

    def estimate(self, info: DeviceInfo) -> Estimate:
        """Return the expected duration in s and number of points.

        Stop conditions are ignored, so the values are upper bounds. A value is
        ``None`` if it is unbounded or cannot be computed.
        """
        return check_payload(self._payload(info), info)[1]

    def derive_columns(self, columns: dict[str, npt.NDArray[Any]]) -> dict[str, npt.NDArray[Any]]:
        """Add columns computed from received ones; called for each block of data.

        Parameters
        ----------
        columns : dict of str to ndarray
            Columns sent by the device.

        Returns
        -------
        dict of str to ndarray
            All columns to pass to the user.
        """
        return columns

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible representation; see `from_dict`."""
        return {"technique": self.technique, "params": self.params, "common": self._options()}

    @staticmethod
    def from_dict(data: Mapping[str, Any]) -> "Method":
        """Recreate a method from `to_dict` output.

        Raises
        ------
        ParameterError
            If `data` is not a valid representation.
        """
        from denstat.eis import EIS
        from denstat.recipes.base import recipe_from_dict
        from denstat.sequence import Sequence

        try:
            if "recipe" in data:
                return recipe_from_dict(dict(data))
            params, common = dict(data["params"]), dict(data["common"])
            if data["technique"] == "SEQUENCE":
                return Sequence(**params, **common)
            if data["technique"] == "EIS":
                return EIS(**params, **common)
            return Method(data["technique"], params, **common)
        except (KeyError, TypeError, ValueError) as exc:
            raise ParameterError(f"invalid method description: {exc}") from exc
