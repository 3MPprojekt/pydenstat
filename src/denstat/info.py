"""Device information, status and single readings (SPEC §4.3, §4.4)."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, TypeVar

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
        ISO 8601 date of the calibration.
    temp_c : float or None
        Temperature during calibration in °C.
    """

    valid: bool
    date: str | None
    temp_c: float | None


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
    temps : int
        Number of temperature sensors.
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
    temps: int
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
                cal=Calibration(_typed(cal, "valid", bool), cal.get("date"), cal.get("temp_c")),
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
                temps=_typed(data, "temps", int),
                columns=column_table(data.get("columns")),
                raw=data,
            )
        except KeyError as exc:
            raise ProtocolError(f"INFO lacks field {exc}") from exc
        except (TypeError, ValueError, AttributeError) as exc:
            raise ProtocolError(f"invalid INFO: {exc}") from exc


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
    """

    state: str
    cell_on: bool
    method_id: int | None
    t: float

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
