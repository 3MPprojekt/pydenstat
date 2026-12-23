"""Device information, status and single readings (SPEC §4.3, §4.4)."""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, TypeVar

from denstat.errors import ProtocolError
from denstat.protocol import ColumnTable, PointFlag, column_table

_T = TypeVar("_T")


def _number(data: Mapping[str, Any], key: str) -> float:
    value = data[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{key!r} is not a number")
    return float(value)


def _typed(data: Mapping[str, Any], key: str, kind: type[_T]) -> _T:
    value = data[key]
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise TypeError(f"{key!r} is not of type {kind.__name__}")
    return value


def _index_or_auto(data: Mapping[str, Any], key: str) -> int | Literal["auto"]:
    return "auto" if data[key] == "auto" else _typed(data, key, int)


def _pair(data: Mapping[str, Any], key: str) -> tuple[float, float]:
    low, high = _typed(data, key, list)
    return float(low), float(high)


@dataclass(frozen=True)
class Calibration:
    """Calibration status.

    Attributes
    ----------
    valid : bool
        Whether the device holds a valid calibration.
    date : str or None
        ISO 8601 date on which the calibration was done.
    temp_c : float or None
        Temperature during calibration in °C.
    due : str or None
        ISO 8601 date of the last day before the next calibration is overdue;
        None if the device has no such date.
    sha256 : str or None
        SHA-256 of the calibration blob in hex (SPEC §4.10); None without a calibration
        or if the firmware cannot back it up.
    """

    valid: bool
    date: str | None
    temp_c: float | None
    due: str | None = None
    sha256: str | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Calibration":
        """Parse ``INFO.cal``.

        Raises
        ------
        ProtocolError
            If a field has the wrong type.
        """
        try:
            sha256 = data.get("sha256")
            if sha256 is not None and not (
                isinstance(sha256, str) and re.fullmatch("[0-9a-f]{64}", sha256)
            ):
                raise TypeError("'sha256' is not 64 hex digits")
            return cls(
                _typed(data, "valid", bool),
                data.get("date"),
                data.get("temp_c"),
                data.get("due"),
                sha256,
            )
        except KeyError as exc:
            raise ProtocolError(f"calibration lacks field {exc}") from exc
        except (TypeError, AttributeError) as exc:
            raise ProtocolError(f"invalid calibration: {exc}") from exc


@dataclass(frozen=True)
class TempSensor:
    """A temperature sensor of the device.

    Attributes
    ----------
    name : str
        Name given by the firmware. ``"analog"`` is the sensor at the analog front end.
    limit_c : float
        Highest permitted temperature in °C.
    """

    name: str
    limit_c: float


@dataclass(frozen=True)
class SequenceLimits:
    """Limits for ``SEQUENCE`` methods; `max_method_bytes` applies to all methods."""

    max_segments: int
    max_loop_depth: int
    max_stop_conditions: int
    max_method_bytes: int


@dataclass(frozen=True)
class EisLimits:
    """Frequency limits in Hz and maximum AC amplitude in V (peak)."""

    f_min: float
    f_max: float
    amp_max: float


@dataclass(frozen=True)
class IOInfo:
    """Available auxiliary I/O; `mux_channels` is 0 without a multiplexer."""

    dout: int
    din: int
    aout: tuple[float, float]
    trigger: bool
    rs485: bool
    i2c_ext: bool
    mux_channels: int


@dataclass(frozen=True)
class DeviceInfo:
    """Identity, limits and capabilities reported by the device.

    Attributes
    ----------
    potential_range : tuple of float
        Lowest and highest applicable potential in V.
    compliance_v : float
        Compliance voltage in V.
    current_ranges : tuple of float
        Full-scale currents in A; index 0 is the largest.
    techniques : dict
        Native techniques and their schemas, as reported.
    heartbeat_s : float
        Heartbeat timeout of the device during a run, in s.
    max_sample_rate : float
        Highest sampling rate in Hz.
    temps : tuple of TempSensor
        Temperature sensors, in the order of `Device.temperatures`.
    features : tuple of str
        Optional functions of the firmware, e.g. ``"cal_backup"`` (SPEC §4.4).
    columns : mapping of int to Column
        All DATA columns that can be decoded.
    raw : dict
        The complete ``INFO`` payload, including fields unknown to this driver.
    """

    model: str
    hw_rev: str
    variant: str
    serial: str
    fw_version: str
    protocol_version: int
    cal: Calibration
    potential_range: tuple[float, float]
    compliance_v: float
    current_ranges: tuple[float, ...]
    bandwidth_settings: int
    techniques: dict[str, Any]
    sequence: SequenceLimits
    heartbeat_s: float
    eis: EisLimits
    max_sample_rate: float
    io: IOInfo
    temps: tuple[TempSensor, ...]
    features: tuple[str, ...]
    columns: ColumnTable = field(repr=False)
    raw: dict[str, Any] = field(repr=False)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DeviceInfo":
        """Parse an ``INFO`` payload.

        Raises
        ------
        ProtocolError
            If a field is missing or has the wrong type.
        """
        try:
            cal = _typed(data, "cal", dict)
            seq = _typed(data, "sequence", dict)
            eis = _typed(data, "eis", dict)
            io = _typed(data, "io", dict)
            return cls(
                model=_typed(data, "model", str),
                hw_rev=_typed(data, "hw_rev", str),
                variant=_typed(data, "variant", str),
                serial=_typed(data, "serial", str),
                fw_version=_typed(data, "fw_version", str),
                protocol_version=_typed(data, "protocol_version", int),
                cal=Calibration.from_dict(cal),
                potential_range=_pair(data, "potential_range"),
                compliance_v=_number(data, "compliance_v"),
                current_ranges=tuple(float(i) for i in _typed(data, "current_ranges", list)),
                bandwidth_settings=_typed(data, "bandwidth_settings", int),
                techniques=_typed(data, "techniques", dict),
                sequence=SequenceLimits(
                    max_segments=_typed(seq, "max_segments", int),
                    max_loop_depth=_typed(seq, "max_loop_depth", int),
                    max_stop_conditions=_typed(seq, "max_stop_conditions", int),
                    max_method_bytes=_typed(seq, "max_method_bytes", int),
                ),
                heartbeat_s=_number(data, "heartbeat_s"),
                eis=EisLimits(
                    _number(eis, "f_min"), _number(eis, "f_max"), _number(eis, "amp_max")
                ),
                max_sample_rate=_number(data, "max_sample_rate"),
                io=IOInfo(
                    dout=_typed(io, "dout", int),
                    din=_typed(io, "din", int),
                    aout=_pair(io, "aout"),
                    trigger=_typed(io, "trigger", bool),
                    rs485=_typed(io, "rs485", bool),
                    i2c_ext=_typed(io, "i2c_ext", bool),
                    mux_channels=_typed(io, "mux_channels", int),
                ),
                temps=tuple(
                    TempSensor(_typed(s, "name", str), _number(s, "limit_c"))
                    for s in _typed(data, "temps", list)
                ),
                features=tuple(
                    name
                    for name in (_typed(data, "features", list) if "features" in data else [])
                    if isinstance(name, str)
                ),
                columns=column_table(data.get("columns")),
                raw=data,
            )
        except KeyError as exc:
            raise ProtocolError(f"INFO lacks field {exc}") from exc
        except (TypeError, ValueError, AttributeError) as exc:
            raise ProtocolError(f"invalid INFO: {exc}") from exc


@dataclass(frozen=True)
class Control:
    """What the control loop applies to the cell while the cell is on.

    Attributes
    ----------
    mode : str
        ``"pot"`` (potentiostatic) or ``"gal"`` (galvanostatic).
    value : float
        Setpoint in V or A, as it was requested.
    current_range : int or "auto"
        Selected current range index.
    bandwidth : int or "auto"
        Selected control bandwidth index.
    """

    mode: Literal["pot", "gal"]
    value: float
    current_range: int | Literal["auto"]
    bandwidth: int | Literal["auto"]

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Control":
        """Parse ``STATUS.control``; raises `KeyError` or `TypeError` if it is invalid."""
        mode = data["mode"]
        if mode not in ("pot", "gal"):
            raise TypeError(f"unknown mode {mode!r}")
        return cls(
            mode,
            _number(data, "value"),
            _index_or_auto(data, "current_range"),
            _index_or_auto(data, "bandwidth"),
        )


@dataclass(frozen=True)
class Status:
    """Device status.

    Attributes
    ----------
    state : str
        ``"idle"``, ``"loaded"``, ``"running"`` or ``"error"``.
    cell_on : bool
        Whether the cell is connected.
    method_id : int or None
        The loaded or running method.
    t : float
        Time since run start in s; 0 if no run is active.
    control : Control
        What the cell sees, or will see when it is switched on.
    """

    state: str
    cell_on: bool
    method_id: int | None
    t: float
    control: Control

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Status":
        """Parse a ``STATUS`` payload; raises `ProtocolError` if it is invalid."""
        try:
            method_id = None if data["method_id"] is None else _typed(data, "method_id", int)
            return cls(
                _typed(data, "state", str),
                _typed(data, "cell_on", bool),
                method_id,
                _number(data, "t"),
                Control.from_dict(_typed(data, "control", dict)),
            )
        except (KeyError, TypeError) as exc:
            raise ProtocolError(f"invalid STATUS: {exc}") from exc


@dataclass(frozen=True)
class Reading:
    """A single reading.

    Attributes
    ----------
    E : float
        Measured potential, WE vs RE, in V.
    I : float
        Current in A; anodic is positive.
    E_ce : float
        Counter electrode voltage in V.
    current_range : int
        Index of the active current range.
    flags : PointFlag
        Status bits, e.g. overload.
    """

    E: float
    I: float
    E_ce: float
    current_range: int
    flags: PointFlag

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Reading":
        """Parse a ``READING`` payload; raises `ProtocolError` if it is invalid."""
        try:
            return cls(
                _number(data, "E"),
                _number(data, "I"),
                _number(data, "E_ce"),
                _typed(data, "current_range", int),
                PointFlag(_typed(data, "flags", int)),
            )
        except (KeyError, TypeError) as exc:
            raise ProtocolError(f"invalid READING: {exc}") from exc
