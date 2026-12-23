"""Signed firmware images (SPEC §4.11)."""

import hashlib
import struct
from dataclasses import dataclass
from datetime import datetime, timezone

from denstat.errors import ParameterError

MAGIC = b"DSFW"
HEADER_SIZE = 512
SIGN_PREFIX = b"DENSTAT-FW-v1"
"""Put in front of the signed bytes of the header, so the signature is good for nothing else."""

MODELS = {1: "DenStat"}
"""``model`` of the header by `DeviceInfo.model`."""

VARIANT_BITS = {"HR": 0, "LR": 1, "WR": 2}
"""Bit of each variant in ``variant_mask``."""

SIGNED_LAYOUT = struct.Struct("<4sHHHHHH4HIHHI32sQI")
"""Bytes 0 to 79 of the header, which the signature covers (SPEC §4.11)."""
_SIG_OFFSET = SIGNED_LAYOUT.size  # 80
_SIG_SIZE = 64


def version_key(version: str) -> tuple[int, ...]:
    """Return a key that orders versions such as ``"1.10.0"`` after ``"1.9.2"``.

    Parts that are not numbers count as 0.
    """
    return tuple(int(part) if part.isdigit() else 0 for part in version.split("+")[0].split("."))


def hw_rev_bit(hw_rev: str) -> int:
    """Return the bit of a hardware revision in ``hw_rev_mask``: rev A is bit 0."""
    if len(hw_rev) != 1 or not "A" <= hw_rev <= "P":
        return -1
    return ord(hw_rev) - ord("A")


@dataclass(frozen=True)
class FirmwareHeader:
    """The 512-byte header in front of a firmware image.

    Attributes
    ----------
    raw : bytes
        The header as it is sent in ``LDR_BEGIN``.
    model : int
        1 for DenStat V1.
    hw_rev_mask, variant_mask : int
        Hardware revisions and variants it runs on, one bit each.
    version : str
        ``"major.minor.patch"``.
    build : int
        Build number, not part of `version`.
    security_counter : int
        The loader refuses images with a lower counter than the installed one.
    min_cal_format, max_cal_format : int
        Calibration formats this firmware can read.
    payload_size : int
        Bytes after the header.
    payload_sha256 : bytes
        SHA-256 of the payload.
    build_time : datetime
        When it was built, in UTC.
    key_id : int
        Key that signed it.
    signature : bytes
        Ed25519 over `SIGN_PREFIX` and bytes 0 to 79.
    """

    raw: bytes
    model: int
    hw_rev_mask: int
    variant_mask: int
    version: str
    build: int
    security_counter: int
    min_cal_format: int
    max_cal_format: int
    payload_size: int
    payload_sha256: bytes
    build_time: datetime
    key_id: int
    signature: bytes

    @property
    def signed(self) -> bytes:
        """The bytes the signature covers, with their prefix."""
        return SIGN_PREFIX + self.raw[:_SIG_OFFSET]

    @classmethod
    def from_bytes(cls, raw: bytes) -> "FirmwareHeader":
        """Read a header; the signature is not checked.

        Raises
        ------
        ParameterError
            If `raw` is not a firmware header of a known version.
        """
        if len(raw) != HEADER_SIZE:
            raise ParameterError(f"not a firmware image: the header is {len(raw)} bytes")
        (
            magic,
            header_version,
            header_size,
            model,
            hw_rev_mask,
            variant_mask,
            _reserved,
            major,
            minor,
            patch,
            build,
            counter,
            min_cal,
            max_cal,
            payload_size,
            payload_sha256,
            build_time,
            key_id,
        ) = SIGNED_LAYOUT.unpack_from(raw)
        if magic != MAGIC:
            raise ParameterError("not a firmware image")
        if (header_version, header_size) != (1, HEADER_SIZE):
            raise ParameterError(f"unknown firmware header version {header_version}")
        try:
            built = datetime.fromtimestamp(build_time, timezone.utc)
        except (OverflowError, OSError, ValueError) as exc:
            raise ParameterError(f"not a firmware image: build time {build_time}") from exc
        return cls(
            raw=bytes(raw),
            model=model,
            hw_rev_mask=hw_rev_mask,
            variant_mask=variant_mask,
            version=f"{major}.{minor}.{patch}",
            build=build,
            security_counter=counter,
            min_cal_format=min_cal,
            max_cal_format=max_cal,
            payload_size=payload_size,
            payload_sha256=payload_sha256,
            build_time=built,
            key_id=key_id,
            signature=raw[_SIG_OFFSET : _SIG_OFFSET + _SIG_SIZE],
        )

    def mismatch(self, model: str, hw_rev: str, variant: str) -> str:
        """Return why the firmware does not run on a device, or an empty string."""
        if MODELS.get(self.model) != model:
            return f"This firmware is for another model (model {self.model}), not for {model}."
        bit = hw_rev_bit(hw_rev)
        if bit < 0 or not self.hw_rev_mask >> bit & 1:
            return f"This firmware does not run on hardware revision {hw_rev}."
        bit = VARIANT_BITS.get(variant, -1)
        if bit < 0 or not self.variant_mask >> bit & 1:
            return f"This firmware does not run on the variant {variant}."
        return ""


@dataclass(frozen=True)
class FirmwareImage:
    """A firmware image file: the header, then the payload.

    The device checks the signature and the anti-rollback counter; the host can only read
    the header.

    Attributes
    ----------
    data : bytes
        The complete file.
    header : FirmwareHeader
        Its header.
    """

    data: bytes
    header: FirmwareHeader

    @property
    def payload(self) -> bytes:
        """The bytes after the header."""
        return self.data[HEADER_SIZE:]

    @property
    def version(self) -> str:
        """Version of the firmware, ``"major.minor.patch"``."""
        return self.header.version

    @classmethod
    def from_bytes(cls, data: bytes) -> "FirmwareImage":
        """Read an image file and check that it is complete.

        Raises
        ------
        ParameterError
            If `data` is not a complete firmware image.
        """
        data = bytes(data)
        header = FirmwareHeader.from_bytes(data[:HEADER_SIZE])
        if len(data) != HEADER_SIZE + header.payload_size:
            raise ParameterError(
                f"the firmware image is {len(data)} bytes, its header says "
                f"{HEADER_SIZE + header.payload_size}"
            )
        if hashlib.sha256(data[HEADER_SIZE:]).digest() != header.payload_sha256:
            raise ParameterError("the firmware image is damaged: its SHA-256 does not match")
        return cls(data, header)
