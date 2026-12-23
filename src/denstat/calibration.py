"""Signed calibration blobs, for backup and restore (SPEC §4.10)."""

import hashlib
from dataclasses import dataclass
from typing import Any

import msgpack

from denstat.errors import ParameterError

SIGN_PREFIX = b"DENSTAT-CAL-v1"
"""Put in front of the body before it is signed, so the signature is good for nothing else."""

CHUNK_SIZE = 2048
"""Largest piece of a blob in one ``CAL_READ`` reply or ``CAL_WRITE_CHUNK`` request."""


def _unpack(data: bytes) -> dict[str, Any]:
    try:
        value = msgpack.unpackb(data)
    except (ValueError, RecursionError, msgpack.UnpackException) as exc:
        raise ParameterError(f"not a calibration: {exc}") from exc
    if not isinstance(value, dict):
        raise ParameterError("not a calibration: not a map")
    return value


def _field(body: dict[str, Any], key: str, kind: type | tuple[type, ...]) -> Any:
    if key not in body:
        raise ParameterError(f"not a calibration: no {key!r}")
    value = body[key]
    if isinstance(value, bool) or not isinstance(value, kind):
        raise ParameterError(f"not a calibration: {key!r} has the wrong type")
    return value


@dataclass(frozen=True)
class CalibrationBlob:
    """A calibration as the device stores it, signed by the factory.

    The host can read the fields below but cannot check the signature or change the
    blob; the device checks the signature when the blob is written back.

    Attributes
    ----------
    blob : bytes
        The complete blob, as read from or written to the device.
    format : int
        Layout version of the calibration body.
    serial, hw_rev, variant : str
        The device the calibration belongs to.
    date : str
        ISO 8601 date on which the calibration was done.
    due : str or None
        ISO 8601 date of the last day on which it may be used.
    temp_c : float or None
        Temperature during calibration in °C.
    counter : int
        Number of the calibration; the device refuses those the factory has withdrawn.
    key_id : int
        Key that signed it.
    """

    blob: bytes
    format: int
    serial: str
    hw_rev: str
    variant: str
    date: str
    due: str | None
    temp_c: float | None
    counter: int
    key_id: int

    @property
    def sha256(self) -> str:
        """SHA-256 of the blob in hex; compare it with ``DeviceInfo.cal.sha256``."""
        return hashlib.sha256(self.blob).hexdigest()

    @classmethod
    def from_bytes(cls, blob: bytes) -> "CalibrationBlob":
        """Read the fields of a blob without checking its signature.

        Raises
        ------
        ParameterError
            If `blob` is not a calibration blob.
        """
        outer = _unpack(bytes(blob))
        body = _unpack(_field(outer, "body", bytes))
        if len(_field(outer, "sig", bytes)) != 64:
            raise ParameterError("not a calibration: the signature is not 64 bytes")
        _field(body, "data", bytes)
        due = body.get("due")
        temp_c = body.get("temp_c")
        if due is not None and not isinstance(due, str):
            raise ParameterError("not a calibration: 'due' has the wrong type")
        if temp_c is not None and (isinstance(temp_c, bool) or not isinstance(temp_c, int | float)):
            raise ParameterError("not a calibration: 'temp_c' has the wrong type")
        return cls(
            blob=bytes(blob),
            format=_field(body, "format", int),
            serial=_field(body, "serial", str),
            hw_rev=_field(body, "hw_rev", str),
            variant=_field(body, "variant", str),
            date=_field(body, "date", str),
            due=due,
            temp_c=None if temp_c is None else float(temp_c),
            counter=_field(body, "counter", int),
            key_id=_field(body, "key_id", int),
        )
