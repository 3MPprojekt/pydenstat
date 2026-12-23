"""Firmware images signed with the simulator's test key (SPEC §4.11, §7)."""

import hashlib
from datetime import datetime, timezone

from denstat.firmware import HEADER_SIZE, MAGIC, SIGN_PREFIX, SIGNED_LAYOUT
from denstat.sim import ed25519

TEST_FW_KEY = hashlib.sha256(b"pydenstat simulator firmware key").digest()
"""Secret firmware key of the simulator. It is public, so real devices never accept it."""

TEST_FW_KEY_ID = 0x52
"""`key_id` of `TEST_FW_KEY`."""

TEST_FW_PUBLIC_KEY = ed25519.public_key(TEST_FW_KEY)


def make_firmware(
    version: str = "0.2.0",
    *,
    security_counter: int = 1,
    build: int = 0,
    payload: bytes = b"\x00" * 8192,
    model: int = 1,
    hw_rev_mask: int = 0x0001,
    variant_mask: int = 0x0007,
    min_cal_format: int = 1,
    max_cal_format: int = 1,
    key_id: int = TEST_FW_KEY_ID,
    key: bytes = TEST_FW_KEY,
) -> bytes:
    """Return a firmware image signed for the simulator, for tests.

    Parameters
    ----------
    version : str
        ``"major.minor.patch"``.
    security_counter : int
        Anti-rollback counter; the simulator starts with 1.
    build : int
        Build number.
    payload : bytes
        Stands in for the program.
    model, hw_rev_mask, variant_mask : int
        Where it runs: model 1, rev A (bit 0), HR, LR and WR (bits 0 to 2).
    min_cal_format, max_cal_format : int
        Calibration formats it reads; the simulated calibration has format 1.
    key_id : int
        Key named in the header.
    key : bytes
        32-byte secret key that signs it; another key makes the signature invalid.

    Returns
    -------
    bytes
        The image file, as `Loader.install` takes it.
    """
    major, minor, patch = (int(part) for part in version.split("."))
    signed = SIGNED_LAYOUT.pack(
        MAGIC,
        1,
        HEADER_SIZE,
        model,
        hw_rev_mask,
        variant_mask,
        0,
        major,
        minor,
        patch,
        build,
        security_counter,
        min_cal_format,
        max_cal_format,
        len(payload),
        hashlib.sha256(payload).digest(),
        int(datetime(2027, 1, 1, tzinfo=timezone.utc).timestamp()),
        key_id,
    )
    header = signed + ed25519.sign(key, SIGN_PREFIX + signed)
    return header + bytes(HEADER_SIZE - len(header)) + payload
