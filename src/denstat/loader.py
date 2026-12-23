"""The bootloader of the device and the firmware update (SPEC §4.11)."""

import logging
import math
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import TracebackType
from typing import TYPE_CHECKING, Any

from denstat.errors import (
    BusyError,
    DenstatConnectionError,
    DenstatError,
    DenstatTimeoutError,
    DeviceError,
    ParameterError,
    ProtocolError,
)
from denstat.firmware import FirmwareImage
from denstat.framing import FrameDecoder
from denstat.protocol import ErrorCode, MsgType, decode_message, encode_message
from denstat.transport import SerialTransport, Transport

if TYPE_CHECKING:
    from denstat.sim import SimConfig

_log = logging.getLogger("denstat")

_FLASH_TIMEOUT = 5.0  # erasing the application area or checking the payload
REASONS = ("no_app", "invalid", "boot_failed", "requested", "button")
"""Why the device is in its bootloader (``LoaderInfo.reason``)."""


@dataclass(frozen=True)
class LoaderInfo:
    """What the bootloader reports (``LDR_INFO``).

    Attributes
    ----------
    loader_version : str
        Version of the bootloader itself, which is never updated.
    model, hw_rev, variant, serial : str
        Identity of the device.
    app_valid : bool
        Whether a verified firmware is installed.
    app_version : str or None
        Version of the installed firmware, also if it is not valid.
    min_version : str or None
        Lowest version that may be installed (anti-rollback), for display.
    pending : bool
        A new firmware is installed but has not confirmed that it runs yet.
    max_image_size : int
        Largest image in bytes, header included.
    chunk_size : int
        Largest piece of the payload in one ``LDR_CHUNK``.
    reason : str
        Why the device is in the bootloader, one of `REASONS` or another string.
    raw : dict
        The complete payload.
    """

    loader_version: str
    model: str
    hw_rev: str
    variant: str
    serial: str
    app_valid: bool
    app_version: str | None
    min_version: str | None
    pending: bool
    max_image_size: int
    chunk_size: int
    reason: str
    raw: dict[str, Any] = field(repr=False)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "LoaderInfo":
        """Parse an ``LDR_INFO`` payload.

        Raises
        ------
        ProtocolError
            If a field is missing or has the wrong type.
        """

        def typed(key: str, kind: type, optional: bool = False) -> Any:
            value = data.get(key)
            if value is None and optional:
                return None
            if isinstance(value, bool) is not (kind is bool) or not isinstance(value, kind):
                raise ProtocolError(f"invalid LDR_INFO: {key!r}")
            return value

        info = cls(
            loader_version=typed("loader_version", str),
            model=typed("model", str),
            hw_rev=typed("hw_rev", str),
            variant=typed("variant", str),
            serial=typed("serial", str),
            app_valid=typed("app_valid", bool),
            app_version=typed("app_version", str, optional=True),
            min_version=typed("min_version", str, optional=True),
            pending=bool(data.get("pending", False)),
            max_image_size=typed("max_image_size", int),
            chunk_size=typed("chunk_size", int),
            reason=typed("reason", str),
            raw=dict(data),
        )
        if info.chunk_size < 1:
            raise ProtocolError("invalid LDR_INFO: 'chunk_size'")
        return info


Progress = Callable[[int, int], None]
"""Called with the bytes sent and the size of the payload."""


class Loader:
    """A connection to the bootloader of a device. Create it with `connect_loader`.

    The bootloader never switches the cell on and has no heartbeat. Unlike `Device`, it
    is not thread-safe: use it from one thread.

    Parameters
    ----------
    transport : Transport
        Open transport; owned and closed by this object.
    timeout : float, optional
        Reply timeout in s.

    Raises
    ------
    ProtocolError
        If the port is not a bootloader, e.g. because the device runs its firmware.
    """

    info: LoaderInfo

    def __init__(self, transport: Transport, *, timeout: float = 2.0) -> None:
        self._transport = transport
        self._timeout = timeout
        self._decoder = FrameDecoder()
        self._seq = 0
        self._closed = False
        try:
            self.info = self._get_info()
        except BaseException:
            self.close()
            raise

    def __enter__(self) -> "Loader":
        """Return the loader itself."""
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """Close the connection."""
        self.close()

    def close(self) -> None:
        """Close the connection; the device stays in the bootloader. Closing twice is allowed."""
        if not self._closed:
            self._closed = True
            self._transport.close()

    def refresh(self) -> LoaderInfo:
        """Ask the bootloader again for its state."""
        self.info = self._get_info()
        return self.info

    def check(self, image: FirmwareImage) -> str:
        """Return why an image cannot be installed on this device, or an empty string.

        The bootloader checks the signature and the anti-rollback counter as well, which
        the host cannot.
        """
        info = self.info
        problem = image.header.mismatch(info.model, info.hw_rev, info.variant)
        if not problem and len(image.data) > info.max_image_size:
            problem = (
                f"The firmware image is {len(image.data)} bytes; the device takes at most "
                f"{info.max_image_size}."
            )
        return problem

    def install(self, image: FirmwareImage | bytes, progress: Progress | None = None) -> str:
        """Install a firmware image; then call `boot` to start it.

        The bootloader checks the image before it erases anything. If the transfer is
        interrupted afterwards, the device stays in the bootloader and the image can be
        installed again.

        Parameters
        ----------
        image : FirmwareImage or bytes
            The image file.
        progress : callable, optional
            Called after each piece with the bytes sent and the total.

        Returns
        -------
        str
            Version of the installed firmware.

        Raises
        ------
        ParameterError
            If `image` is not a firmware image or does not fit the device.
        DeviceError
            If the bootloader refuses it; ``code`` is e.g. ``BAD_SIGNATURE``,
            ``WRONG_DEVICE`` or ``DOWNGRADE``.
        """
        if not isinstance(image, FirmwareImage):
            image = FirmwareImage.from_bytes(image)
        problem = self.check(image)
        if problem:
            raise ParameterError(problem)
        payload = image.payload
        timeout = max(self._timeout, _FLASH_TIMEOUT)
        self._request(MsgType.LDR_BEGIN, MsgType.ACK, {"header": image.header.raw}, timeout)
        size = self.info.chunk_size
        if progress is not None:
            progress(0, len(payload))
        for offset in range(0, len(payload), size):
            piece = {"offset": offset, "data": payload[offset : offset + size]}
            self._request(MsgType.LDR_CHUNK, MsgType.ACK, piece)
            if progress is not None:
                progress(min(offset + size, len(payload)), len(payload))
        reply = self._request(MsgType.LDR_END, MsgType.ACK, None, timeout)
        self.refresh()
        return str(reply.get("version", image.version))

    def boot(self) -> None:
        """Start the installed firmware. The port disappears; connect with `connect` again.

        Raises
        ------
        DeviceError
            With code ``BAD_STATE`` if no valid firmware is installed.
        """
        self._request(MsgType.LDR_BOOT, MsgType.ACK)
        self.close()

    def _get_info(self) -> LoaderInfo:
        return LoaderInfo.from_dict(self._request(MsgType.GET_INFO, MsgType.LDR_INFO))

    def _request(
        self,
        msg_type: MsgType,
        reply_type: MsgType,
        payload: Mapping[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Send a request and wait for its reply, reading in this thread."""
        if self._closed:
            raise DenstatConnectionError("the bootloader connection is closed")
        timeout = self._timeout if timeout is None else timeout
        self._seq = (self._seq + 1) & 0xFFFF
        seq = self._seq
        self._transport.write(encode_message(msg_type, seq, payload))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for frame in self._decoder.feed(self._transport.read()):
                try:
                    message = decode_message(frame)
                except ProtocolError as exc:
                    _log.warning("dropped message: %s", exc)
                    continue
                if message is None or not isinstance(message.payload, dict):
                    continue
                if message.type == MsgType.LOG:
                    _log.info("loader: %s", message.payload.get("msg"))
                elif message.type.is_reply and message.seq == seq:
                    return self._result(msg_type, reply_type, message.type, message.payload)
        raise DenstatTimeoutError(f"no reply to {msg_type.name} within {timeout:g} s")

    @staticmethod
    def _result(
        msg_type: MsgType, reply_type: MsgType, got: MsgType, payload: dict[str, Any]
    ) -> dict[str, Any]:
        if got == MsgType.NACK:
            code, msg = payload.get("code"), str(payload.get("msg", ""))
            if code == ErrorCode.BUSY:
                raise BusyError(msg or "the bootloader is busy")
            raise DeviceError(code if isinstance(code, int) else 0, msg)
        if got == MsgType.INFO and msg_type == MsgType.GET_INFO:
            raise ProtocolError("the device runs its firmware, not the bootloader")
        if got != reply_type:
            raise ProtocolError(f"{msg_type.name} was answered with {got.name}")
        return payload


def connect_loader(
    port: str | None = None,
    *,
    simulate: "bool | SimConfig" = False,
    timeout: float = 2.0,
) -> Loader:
    """Connect to the bootloader of a device.

    A device is in its bootloader after `Device.enter_loader`, or if its firmware is not
    valid, e.g. after an interrupted update.

    Parameters
    ----------
    port : str, optional
        Serial port; by default the first bootloader found is used.
    simulate : bool or SimConfig, optional
        Connect to the bootloader of a simulated device; give the `SimConfig` with the
        `SimUnit` of the device.
    timeout : float, optional
        Reply timeout in s.

    Raises
    ------
    DenstatConnectionError
        If no bootloader is found.
    """
    if not (math.isfinite(timeout) and timeout > 0):
        raise ParameterError(f"timeout = {timeout} s is not positive")
    if simulate is not False:
        from denstat.sim import SimConfig, SimTransport

        if port is not None:
            raise ParameterError("port and simulate exclude each other")
        return Loader(SimTransport(SimConfig() if simulate is True else simulate), timeout=timeout)
    if port is not None:
        return Loader(SerialTransport(port), timeout=timeout)
    from denstat.discovery import find_ports

    problems = []
    for candidate in find_ports(loaders=True):
        try:
            return Loader(SerialTransport(candidate), timeout=timeout)
        except DenstatError as exc:
            problems.append(f"{candidate}: {exc}")
    details = f" ({'; '.join(problems)})" if problems else ""
    raise DenstatConnectionError(f"no DenStat bootloader found{details}; pass port= to choose one")
