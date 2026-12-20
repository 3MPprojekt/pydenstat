"""Measurement data: chunks, events and results (SPEC §6.4)."""

import csv
import json
import math
import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import numpy.typing as npt

from denstat.errors import DenstatError, ProtocolError
from denstat.info import DeviceInfo
from denstat.methods import Method

if TYPE_CHECKING:
    import pandas

FILE_FORMAT = "denstat-result/1"

# Columns of an impedance spectrum: dtype and unit
_EIS_COLUMNS = {
    "f": ("float64", "Hz"),
    "Z_re": ("float64", "Ω"),
    "Z_im": ("float64", "Ω"),
    "Z_abs": ("float64", "Ω"),
    "phase_deg": ("float64", "°"),
    "E_dc": ("float64", "V"),
    "I_dc": ("float64", "A"),
    "E_ac": ("float64", "V"),
    "I_ac": ("float64", "A"),
    "current_range": ("uint8", ""),
    "flags": ("uint16", ""),
    "n_cycles": ("uint32", ""),
    "t": ("float64", "s"),
}


def eis_columns(point: dict[str, Any]) -> dict[str, npt.NDArray[Any]]:
    """Convert an ``EIS_POINT`` payload to columns of length 1, adding |Z| and phase."""
    Z_re, Z_im = float(point["Z_re"]), float(point["Z_im"])
    derived = {"Z_abs": math.hypot(Z_re, Z_im), "phase_deg": math.degrees(math.atan2(Z_im, Z_re))}
    values = {**point, **derived}
    return {name: np.array([values[name]], dtype) for name, (dtype, _) in _EIS_COLUMNS.items()}


@dataclass(frozen=True)
class Event:
    """Something that happened during a run.

    Attributes
    ----------
    t : float
        Time since run start in s.
    kind : str
        Event kind (SPEC §4.8), or ``"data_gap"`` for lost data.
    data : dict
        Further details, depending on `kind`.
    """

    t: float
    kind: str
    data: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "Event":
        """Parse an ``EVENT`` payload; raises `ProtocolError` if it is invalid."""
        try:
            data = {key: value for key, value in payload.items() if key not in ("t", "kind")}
            return cls(float(payload["t"]), str(payload["kind"]), data)
        except (KeyError, TypeError, ValueError) as exc:
            raise ProtocolError(f"invalid EVENT: {exc}") from exc

    def to_dict(self) -> dict[str, Any]:
        """Return the event as a flat dictionary."""
        return {"t": self.t, "kind": self.kind, **self.data}


@dataclass(frozen=True)
class Chunk:
    """Data received during a run, for live plotting.

    Attributes
    ----------
    columns : dict of str to ndarray
        New points by column name; empty if the chunk only carries events.
    events : list of Event
        New events.
    """

    columns: dict[str, npt.NDArray[Any]] = field(default_factory=dict)
    events: list[Event] = field(default_factory=list)


def _base_path(path: str | os.PathLike[str]) -> Path:
    """Remove a ``.csv`` or ``.json`` extension, but no other suffix."""
    base = Path(path)
    return base.with_suffix("") if base.suffix.lower() in (".csv", ".json") else base


def _with_extension(base: Path, extension: str) -> Path:
    return base.with_name(base.name + extension)


@dataclass
class Result:
    """The complete outcome of a run.

    Attributes
    ----------
    method : Method
        The method that was run.
    info : DeviceInfo
        The device used.
    started_at, finished_at : datetime
        UTC timestamps.
    reason : str
        Why the run ended, e.g. ``"completed"``, ``"aborted"`` or ``"disconnected"``.
    data : dict of str to ndarray
        All points by column name.
    events : list of Event
        All events, including detected data gaps.
    message : str
        Further explanation from the device, if any.
    """

    method: Method
    info: DeviceInfo
    started_at: datetime
    finished_at: datetime
    reason: str
    data: dict[str, npt.NDArray[Any]]
    events: list[Event]
    message: str = ""

    def to_dataframe(self) -> "pandas.DataFrame":
        """Return the data as a DataFrame. Needs the optional package ``pandas``."""
        import pandas

        return pandas.DataFrame(self.data)

    def save(self, path: str | os.PathLike[str]) -> None:
        """Write ``<path>.csv`` with the data and ``<path>.json`` with everything else.

        Existing files are overwritten.

        Parameters
        ----------
        path : path-like
            Target path; a ``.csv`` or ``.json`` extension is ignored.
        """
        from denstat import __version__

        units = {name: unit for name, (_, unit) in _EIS_COLUMNS.items()}
        units.update({col.name: col.unit for col in self.info.columns.values()})
        columns = [
            {"name": name, "unit": units.get(name, ""), "dtype": values.dtype.name}
            for name, values in self.data.items()
        ]
        meta = {
            "format": FILE_FORMAT,
            "driver_version": __version__,
            "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat(),
            "reason": self.reason,
            "message": self.message,
            "method": self.method.to_dict(),
            "device": self.info.raw,
            "columns": columns,
            "events": [event.to_dict() for event in self.events],
        }
        text = json.dumps(meta, indent=2, ensure_ascii=False)
        base = _base_path(path)
        with _with_extension(base, ".csv").open("w", encoding="utf-8", newline="") as file:
            writer = csv.writer(file)
            writer.writerow(
                f"{col['name']} [{col['unit']}]" if col["unit"] else col["name"] for col in columns
            )
            # astype(str) gives the shortest text that restores the exact value.
            writer.writerows(zip(*(v.astype(str) for v in self.data.values()), strict=True))
        _with_extension(base, ".json").write_text(text, encoding="utf-8")

    @classmethod
    def load(cls, path: str | os.PathLike[str]) -> "Result":
        """Read a result written by `save`.

        Raises
        ------
        DenstatError
            If the files are not a valid result.
        """
        base = _base_path(path)
        try:
            meta = json.loads(_with_extension(base, ".json").read_text(encoding="utf-8"))
            if meta["format"] != FILE_FORMAT:
                raise DenstatError(f"unsupported file format {meta['format']!r}")
            with _with_extension(base, ".csv").open(encoding="utf-8", newline="") as file:
                rows = list(csv.reader(file))[1:]
            columns = meta["columns"]
            if any(len(row) != len(columns) for row in rows):
                raise ValueError("wrong number of CSV columns")
            data = {}
            for i, col in enumerate(columns):
                parse = float if col["dtype"].startswith("float") else int
                data[col["name"]] = np.array([parse(row[i]) for row in rows], dtype=col["dtype"])
            return cls(
                method=Method.from_dict(meta["method"]),
                info=DeviceInfo.from_dict(meta["device"]),
                started_at=datetime.fromisoformat(meta["started_at"]),
                finished_at=datetime.fromisoformat(meta["finished_at"]),
                reason=meta["reason"],
                data=data,
                events=[Event.from_dict(event) for event in meta["events"]],
                message=meta["message"],
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise DenstatError(f"{base} is not a valid result: {exc}") from exc
