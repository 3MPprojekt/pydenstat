"""Calibrations signed with the simulator's test key (SPEC §4.10, §7)."""

import hashlib

import msgpack

from denstat.calibration import SIGN_PREFIX
from denstat.sim import ed25519

TEST_KEY = hashlib.sha256(b"pydenstat simulator calibration key").digest()
"""Secret key of the simulator. It is public, so real devices never accept it."""

TEST_KEY_ID = 0x51
"""`key_id` of `TEST_KEY`."""

TEST_PUBLIC_KEY = ed25519.public_key(TEST_KEY)


def make_calibration(
    *,
    serial: str = "SIM-0001",
    hw_rev: str = "A",
    variant: str = "HR",
    date: str = "2027-01-15",
    due: str | None = "2028-01-15",
    temp_c: float | None = 23.4,
    counter: int = 1,
    format: int = 1,
    key_id: int = TEST_KEY_ID,
    key: bytes = TEST_KEY,
    data: bytes = b"\x00" * 256,
) -> bytes:
    """Return a calibration blob signed for the simulator, for tests.

    Parameters
    ----------
    serial, hw_rev, variant : str
        The device it belongs to; the simulator is ``SIM-0001``, rev ``A``.
    date, due : str or None
        ISO 8601 dates of the calibration and of the last day it may be used.
    temp_c : float or None
        Temperature during calibration in °C.
    counter : int
        Number of the calibration; see ``SimConfig.cal_min_counter``.
    format : int
        Layout version of the body; the simulator accepts only 1.
    key_id : int
        Key named in the body.
    key : bytes
        32-byte secret key that signs it; another key makes the signature invalid.
    data : bytes
        Stands in for the coefficients.

    Returns
    -------
    bytes
        The blob, as `Device.write_calibration` takes it.
    """
    body: bytes = msgpack.packb(
        {
            "format": format,
            "serial": serial,
            "hw_rev": hw_rev,
            "variant": variant,
            "date": date,
            "due": due,
            "temp_c": temp_c,
            "counter": counter,
            "key_id": key_id,
            "data": data,
        }
    )
    blob: bytes = msgpack.packb({"body": body, "sig": ed25519.sign(key, SIGN_PREFIX + body)})
    return blob
