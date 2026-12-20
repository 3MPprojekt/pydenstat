"""Connection to a device and manual control (SPEC §6.1, §6.2)."""

import logging
import math
import threading
import time
from collections.abc import Mapping
from types import TracebackType
from typing import TYPE_CHECKING, Any, Literal

from denstat.errors import (
    BusyError,
    DenstatConnectionError,
    DenstatError,
    DenstatTimeoutError,
    DeviceError,
    ParameterError,
    ProtocolError,
)
from denstat.framing import PROTOCOL_VERSION, Frame, FrameDecoder
from denstat.info import DeviceInfo, Reading, Status
from denstat.protocol import (
    STANDARD_COLUMNS,
    ErrorCode,
    Message,
    MsgType,
    decode_message,
    encode_message,
)
from denstat.transport import SerialTransport, Transport

if TYPE_CHECKING:
    from denstat.sim import SimConfig

_log = logging.getLogger("denstat")

_LOG_LEVELS = {"debug": logging.DEBUG, "info": logging.INFO, "warn": logging.WARNING}


class _Pending:
    """A request waiting for its reply."""

    def __init__(self, seq: int) -> None:
        self.seq = seq
        self.done = threading.Event()
        self.result: Message | DenstatError | None = None

    def resolve(self, result: Message | DenstatError) -> None:
        self.result = result
        self.done.set()


class Device:
    """A connected DenStat. Create it with `connect`.

    Use it as a context manager to make sure the cell is switched off and the
    connection is closed. All public methods are thread-safe.

    Parameters
    ----------
    transport : Transport
        Open transport; owned and closed by this object.
    timeout : float, optional
        Reply timeout in s.

    Attributes
    ----------
    info : DeviceInfo
        Identity and limits reported by the device.
    """

    info: DeviceInfo

    def __init__(self, transport: Transport, *, timeout: float = 2.0) -> None:
        self._transport = transport
        self._timeout = timeout
        self._lock = threading.RLock()  # held for one request/reply
        self._seq = 0
        self._pending: _Pending | None = None
        self._error: DenstatConnectionError | None = None
        self._state_lock = threading.Lock()  # guards _pending and _error
        self._closed = False
        self._stop = threading.Event()
        self._decoder = FrameDecoder()
        self._columns = STANDARD_COLUMNS
        self._reader = threading.Thread(target=self._read_loop, name="denstat-reader", daemon=True)
        self._reader.start()
        try:
            self.info = self._get_info()
        except BaseException:
            self._shutdown()
            raise
        self._columns = self.info.columns
        if not self.info.cal.valid:
            _log.warning("device %s has no valid calibration", self.info.serial)

    def __enter__(self) -> "Device":
        """Return the device itself."""
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """Switch the cell off and close the connection."""
        self.close()

    def close(self) -> None:
        """Switch the cell off and close the connection. Closing twice is allowed."""
        with self._lock:
            if self._closed:
                return
            try:
                self.cell(False)
            except DenstatError as exc:
                _log.warning("could not switch the cell off on close: %s", exc)
            finally:
                self._shutdown()

    # --- Requests -------------------------------------------------------------------

    def status(self) -> Status:
        """Return the device status."""
        return Status.from_dict(self._request(MsgType.GET_STATUS, MsgType.STATUS))

    def ping(self) -> float:
        """Return the round-trip time to the device in s."""
        start = time.perf_counter()
        self._request(MsgType.PING, MsgType.ACK)
        return time.perf_counter() - start

    def cell(self, on: bool) -> None:
        """Switch the cell on or off.

        Parameters
        ----------
        on : bool
            Whether to connect the cell.
        """
        self._request(MsgType.CELL, MsgType.ACK, {"on": bool(on)})

    def set_potential(
        self,
        E: float,
        *,
        current_range: int | Literal["auto"] = "auto",
        bandwidth: int | Literal["auto"] = "auto",
    ) -> None:
        """Select potentiostatic mode and set the potential. Does not switch the cell on.

        Parameters
        ----------
        E : float
            Potential, WE vs RE, in V.
        current_range : int or "auto", optional
            Current range index; 0 is the largest.
        bandwidth : int or "auto", optional
            Control bandwidth index; 0 is the slowest.

        Raises
        ------
        ParameterError
            If a value is outside the limits of the device.
        """
        low, high = self.info.potential_range
        if not low <= E <= high:  # also catches NaN
            raise ParameterError(f"E = {E} V is outside {low} to {high} V")
        if current_range != "auto":
            self._check_index("current_range", current_range, len(self.info.current_ranges))
        self._manual_set("pot", E, current_range, bandwidth)

    def set_current(
        self, I: float, *, current_range: int, bandwidth: int | Literal["auto"] = "auto"
    ) -> None:
        """Select galvanostatic mode and set the current. Does not switch the cell on.

        Parameters
        ----------
        I : float
            Current in A; anodic is positive.
        current_range : int
            Current range index; must be fixed in galvanostatic mode.
        bandwidth : int or "auto", optional
            Control bandwidth index; 0 is the slowest.

        Raises
        ------
        ParameterError
            If a value is outside the limits of the device.
        """
        self._check_index("current_range", current_range, len(self.info.current_ranges))
        full_scale = self.info.current_ranges[current_range]
        if not abs(I) <= full_scale:
            raise ParameterError(
                f"I = {I} A exceeds the full scale of range {current_range} ({full_scale} A)"
            )
        self._manual_set("gal", I, current_range, bandwidth)

    def read(self, n_avg: int = 1) -> Reading:
        """Take a single reading.

        Parameters
        ----------
        n_avg : int, optional
            Number of samples to average.
        """
        if isinstance(n_avg, bool) or not isinstance(n_avg, int) or n_avg < 1:
            raise ParameterError(f"n_avg = {n_avg!r} is not a positive integer")
        timeout = self._timeout + n_avg / self.info.max_sample_rate
        payload = {"n_avg": n_avg}
        return Reading.from_dict(self._request(MsgType.READ, MsgType.READING, payload, timeout))

    def temperatures(self) -> list[float]:
        """Return the temperatures of all sensors in °C."""
        payload = self._request(MsgType.GET_TEMPS, MsgType.TEMPS)
        try:
            return [float(t) for t in payload["t"]]
        except (KeyError, TypeError, ValueError) as exc:
            raise ProtocolError(f"invalid TEMPS: {exc}") from exc

    def _manual_set(
        self, mode: str, value: float, current_range: int | str, bandwidth: int | str
    ) -> None:
        if bandwidth != "auto":
            self._check_index("bandwidth", bandwidth, self.info.bandwidth_settings)
        payload = {
            "mode": mode,
            "value": float(value),
            "current_range": current_range,
            "bandwidth": bandwidth,
        }
        self._request(MsgType.MANUAL_SET, MsgType.ACK, payload)

    @staticmethod
    def _check_index(name: str, value: object, count: int) -> None:
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < count:
            raise ParameterError(f"{name} = {value!r} is not an index from 0 to {count - 1}")

    def _get_info(self) -> DeviceInfo:
        try:
            return DeviceInfo.from_dict(self._request(MsgType.GET_INFO, MsgType.INFO))
        except DenstatTimeoutError as exc:
            version = self._decoder.foreign_version
            if version is None:
                raise
            raise ProtocolError(
                f"device uses protocol version {version}, "
                f"this driver supports version {PROTOCOL_VERSION}"
            ) from exc

    def _request(
        self,
        msg_type: MsgType,
        reply_type: MsgType,
        payload: Mapping[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Send a request and return the payload of its reply."""
        timeout = self._timeout if timeout is None else timeout
        with self._lock:
            if self._closed:
                raise DenstatConnectionError("the device is closed")
            self._seq = (self._seq + 1) & 0xFFFF
            data = encode_message(msg_type, self._seq, payload)
            pending = _Pending(self._seq)
            with self._state_lock:
                if self._error is not None:
                    raise DenstatConnectionError(str(self._error)) from self._error
                self._pending = pending
            try:
                self._transport.write(data)
                if not pending.done.wait(timeout):
                    raise DenstatTimeoutError(f"no reply to {msg_type.name} within {timeout:g} s")
            finally:
                with self._state_lock:
                    self._pending = None
        reply = pending.result
        if isinstance(reply, DenstatError):
            raise reply
        assert reply is not None
        assert isinstance(reply.payload, dict)  # only DATA has another payload type
        if reply.type == MsgType.NACK:
            code, msg = reply.payload.get("code"), str(reply.payload.get("msg", ""))
            if code == ErrorCode.BUSY:
                raise BusyError(msg or "a method is running")
            raise DeviceError(code if isinstance(code, int) else 0, msg)
        if reply.type != reply_type:
            raise ProtocolError(f"{msg_type.name} was answered with {reply.type.name}")
        return reply.payload

    # --- Reader thread --------------------------------------------------------------

    def _read_loop(self) -> None:
        while not self._stop.is_set():
            try:
                data = self._transport.read()
            except DenstatConnectionError as exc:
                if not self._stop.is_set():
                    _log.warning("connection lost: %s", exc)
                self._fail(exc)
                return
            for frame in self._decoder.feed(data):
                self._dispatch(frame)

    def _fail(self, exc: DenstatConnectionError) -> None:
        """Make the current and all later requests fail."""
        with self._state_lock:
            self._error = exc
            if self._pending is not None:
                self._pending.resolve(exc)

    def _dispatch(self, frame: Frame) -> None:
        result: Message | DenstatError | None
        try:
            result = decode_message(frame, self._columns)
        except ProtocolError as exc:
            result = exc
        if result is None:
            return
        # SPEC §4.3: a reply needs a reply type and the seq of the request.
        if MsgType(frame.header.type).is_reply:
            with self._state_lock:
                if self._pending is not None and self._pending.seq == frame.header.seq:
                    self._pending.resolve(result)
                    return
            _log.debug("ignoring stale reply, seq %d", frame.header.seq)
        elif isinstance(result, Message):
            self._on_unsolicited(result)
        else:
            _log.warning("dropped message: %s", result)

    def _on_unsolicited(self, message: Message) -> None:
        if message.type == MsgType.LOG and isinstance(message.payload, dict):
            level = _LOG_LEVELS.get(str(message.payload.get("level")), logging.INFO)
            _log.log(level, "device: %s", message.payload.get("msg"))
        else:
            _log.debug("ignoring %s without an active run", message.type.name)

    def _shutdown(self) -> None:
        """Stop the reader thread and close the transport."""
        self._closed = True
        self._stop.set()
        self._reader.join(timeout=1.0)
        self._transport.close()


def connect(
    port: str | None = None,
    *,
    simulate: "bool | SimConfig" = False,
    timeout: float = 2.0,
) -> Device:
    """Connect to a device.

    Parameters
    ----------
    port : str, optional
        Serial port. Automatic discovery is not implemented yet, so this is
        required unless `simulate` is given.
    simulate : bool or SimConfig, optional
        Connect to a simulated device instead of real hardware.
    timeout : float, optional
        Reply timeout in s.

    Returns
    -------
    Device
        The connected device.

    Raises
    ------
    DenstatConnectionError
        If the device cannot be opened.
    DenstatTimeoutError
        If the device does not answer.
    """
    if not (math.isfinite(timeout) and timeout > 0):
        raise ParameterError(f"timeout = {timeout} s is not positive")
    transport: Transport
    if simulate is not False:
        from denstat.sim import SimConfig, SimTransport

        if port is not None:
            raise ParameterError("port and simulate exclude each other")
        transport = SimTransport(SimConfig() if simulate is True else simulate)
    elif port is None:
        raise DenstatConnectionError("automatic discovery is not implemented yet; pass port=")
    else:
        transport = SerialTransport(port)
    return Device(transport, timeout=timeout)
