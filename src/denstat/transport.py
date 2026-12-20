"""Byte transports between driver and device (SPEC §3)."""

from typing import Protocol

import serial

from denstat.errors import DenstatConnectionError

POLL_INTERVAL = 0.05
"""Longest time `Transport.read` blocks, in s."""


class Transport(Protocol):
    """Bidirectional byte stream. One thread may read while another writes."""

    def read(self) -> bytes:
        """Return available bytes, or ``b""`` after at most `POLL_INTERVAL`.

        Raises
        ------
        DenstatConnectionError
            If the connection is closed or lost.
        """

    def write(self, data: bytes) -> None:
        """Send all of `data`; raises `DenstatConnectionError` on failure."""

    def close(self) -> None:
        """Close the connection. Closing twice is allowed."""


class SerialTransport:
    """USB CDC-ACM virtual serial port.

    Parameters
    ----------
    port : str
        Port name such as ``"COM3"`` or ``"/dev/ttyACM0"``, or a pyserial URL.

    Raises
    ------
    DenstatConnectionError
        If the port cannot be opened.
    """

    def __init__(self, port: str) -> None:
        try:
            self._serial = serial.serial_for_url(
                port, timeout=POLL_INTERVAL, write_timeout=1.0, exclusive=True
            )
        except (OSError, ValueError) as exc:  # SerialException is an OSError
            raise DenstatConnectionError(f"cannot open {port}: {exc}") from exc

    def read(self) -> bytes:
        """Return available bytes; see `Transport.read`."""
        try:
            data: bytes = self._serial.read(max(1, self._serial.in_waiting))
        except (OSError, TypeError) as exc:  # pyserial raises TypeError if closed meanwhile
            raise DenstatConnectionError(f"read failed: {exc}") from exc
        return data

    def write(self, data: bytes) -> None:
        """Send all of `data`."""
        try:
            self._serial.write(data)
        except OSError as exc:
            raise DenstatConnectionError(f"write failed: {exc}") from exc

    def close(self) -> None:
        """Close the port."""
        self._serial.close()
