"""Connection to a device and manual control (SPEC §6.1, §6.2)."""

import dataclasses
import hashlib
import logging
import math
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from types import TracebackType
from typing import TYPE_CHECKING, Any, Literal

from denstat.calibration import CHUNK_SIZE, CalibrationBlob
from denstat.errors import (
    BusyError,
    DenstatConnectionError,
    DenstatError,
    DenstatTimeoutError,
    DeviceError,
    InLoaderError,
    ParameterError,
    ProtocolError,
)
from denstat.framing import PROTOCOL_VERSION, Frame, FrameDecoder
from denstat.info import Calibration, DeviceInfo, Reading, Status
from denstat.io import IO
from denstat.methods import Method, check_index
from denstat.protocol import (
    STANDARD_COLUMNS,
    ErrorCode,
    Message,
    MsgType,
    decode_message,
    encode_message,
)
from denstat.results import Chunk, Result
from denstat.run import RunHandle
from denstat.transport import SerialTransport, Transport

if TYPE_CHECKING:
    from denstat.sim import SimConfig

_log = logging.getLogger("denstat")

_LOAD_TIMEOUT = 5.0
_CAL_WRITE_TIMEOUT = 5.0  # checking the signature and writing flash
_MAX_HEARTBEAT_INTERVAL = 1.0

_LOG_LEVELS = {"debug": logging.DEBUG, "info": logging.INFO, "warn": logging.WARNING}


class _Pending:
    """A request waiting for its reply."""

    def __init__(self, seq: int) -> None:
        self.seq = seq
        self.done = threading.Event()
        self.result: Message | DenstatError | None = None

    def resolve(self, result: Message | DenstatError) -> None:
        if self.done.is_set():
            return  # e.g. the connection was lost after the reply had arrived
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
    io : IO
        Auxiliary inputs and outputs, trigger and multiplexer.
    """

    info: DeviceInfo
    io: IO

    def __init__(self, transport: Transport, *, timeout: float = 2.0) -> None:
        self._transport = transport
        self._timeout = timeout
        self._lock = threading.RLock()  # held for one request/reply
        self._seq = 0
        self._pending: _Pending | None = None
        self._error: DenstatConnectionError | None = None
        self._run: RunHandle | None = None
        self._last_result: Result | None = None
        self._state_lock = threading.Lock()  # guards _pending, _error and _run
        self._closed = False
        self._resync = False  # whether a frame may have been sent incompletely
        self._restarting = False  # the device was asked to restart in its bootloader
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
        self.io = IO(self.info.io, self._request)
        if not self.info.cal.valid:
            _log.warning("device %s has no valid calibration", self.info.serial)
        threading.Thread(target=self._heartbeat, name="denstat-heartbeat", daemon=True).start()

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
        """Abort a run, switch the cell off and close the connection.

        Closing twice is allowed.
        """
        with self._lock:
            if self._closed:
                return
            try:
                run = self._run
                if run is not None and not run.done:
                    self._stop_run(run)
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
            check_index("current_range", current_range, len(self.info.current_ranges))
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
        check_index("current_range", current_range, len(self.info.current_ranges))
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

    # --- Calibration ----------------------------------------------------------------

    def read_calibration(self) -> CalibrationBlob:
        """Read the calibration of the device, for a backup (SPEC §4.10).

        Returns
        -------
        CalibrationBlob
            The signed calibration; save `CalibrationBlob.blob` to restore it later.

        Raises
        ------
        DeviceError
            If the device has no calibration (code ``CAL_INVALID``) or cannot back it up.
        BusyError
            If a method is running or the cell is on.
        ProtocolError
            If the data read does not match its checksum.
        """
        data = bytearray()
        with self._lock:  # no other request may come between the pieces
            while True:
                payload = {"offset": len(data), "length": CHUNK_SIZE}
                reply = self._request(MsgType.CAL_READ, MsgType.CAL_DATA, payload)
                try:
                    total, offset = int(reply["total"]), int(reply["offset"])
                    chunk, sha256 = bytes(reply["data"]), bytes(reply["sha256"])
                except (KeyError, TypeError, ValueError) as exc:
                    raise ProtocolError(f"invalid CAL_DATA: {exc}") from exc
                if offset != len(data) or offset + len(chunk) > total:
                    raise ProtocolError(f"CAL_DATA at offset {offset} does not fit")
                if not chunk and len(data) < total:
                    raise ProtocolError("CAL_DATA stopped before the end")
                data += chunk
                if len(data) == total:
                    break
        if hashlib.sha256(data).digest() != sha256:
            raise ProtocolError("the calibration read does not match its SHA-256")
        try:
            return CalibrationBlob.from_bytes(bytes(data))
        except ParameterError as exc:
            raise ProtocolError(f"the device sent an invalid calibration: {exc}") from exc

    def write_calibration(self, calibration: CalibrationBlob | bytes) -> Calibration:
        """Write a calibration back to the device (SPEC §4.10).

        The device checks the factory's signature and that the calibration belongs to
        it. If anything fails, it keeps the calibration it had.

        Parameters
        ----------
        calibration : CalibrationBlob or bytes
            A blob from `read_calibration`, of this device.

        Returns
        -------
        Calibration
            The calibration now in use; `info` is updated with it.

        Raises
        ------
        ParameterError
            If `calibration` is not a calibration blob.
        DeviceError
            If the device refuses it; ``code`` is e.g. ``BAD_SIGNATURE``,
            ``WRONG_DEVICE`` or ``CAL_WITHDRAWN``.
        BusyError
            If a method is running or the cell is on.
        """
        if not isinstance(calibration, CalibrationBlob):
            calibration = CalibrationBlob.from_bytes(calibration)
        blob = calibration.blob
        with self._lock:
            begin = {"size": len(blob), "sha256": bytes.fromhex(calibration.sha256)}
            self._request(MsgType.CAL_WRITE_BEGIN, MsgType.ACK, begin)
            for offset in range(0, len(blob), CHUNK_SIZE):
                chunk = {"offset": offset, "data": blob[offset : offset + CHUNK_SIZE]}
                self._request(MsgType.CAL_WRITE_CHUNK, MsgType.ACK, chunk)
            timeout = max(self._timeout, _CAL_WRITE_TIMEOUT)
            reply = self._request(MsgType.CAL_WRITE_END, MsgType.ACK, None, timeout)
            cal = Calibration.from_dict(reply.get("cal") or {})
            self.info = dataclasses.replace(
                self.info, cal=cal, raw={**self.info.raw, "cal": reply.get("cal")}
            )
        return cal

    # --- Firmware update -------------------------------------------------------------

    def enter_loader(self) -> None:
        """Restart the device in its bootloader, to install firmware (SPEC §4.11).

        The connection ends; the bootloader appears as another port within a few seconds.
        Connect to it with `connect_loader`.

        Raises
        ------
        BusyError
            If a method is running or the cell is on.
        """
        with self._lock:
            self._restarting = True
            try:
                self._request(MsgType.ENTER_LOADER, MsgType.ACK)
            except BaseException:
                self._restarting = False
                raise
            self._shutdown()  # the device resets; there is no cell to switch off

    # --- Runs -----------------------------------------------------------------------

    @property
    def last_result(self) -> Result | None:
        """Result of the last run, including a run that was cut short."""
        return self._last_result

    def start(self, method: Method) -> RunHandle:
        """Start a method without waiting for it.

        Parameters
        ----------
        method : Method
            The method to run; validated first.

        Returns
        -------
        RunHandle
            Gives access to the data while the run continues in the background.

        Raises
        ------
        ParameterError
            If the method is invalid for this device.
        BusyError
            If a method is running already.
        """
        return self._start(method, [])

    def _start(self, method: Method, started: list[RunHandle]) -> RunHandle:
        """Start a method and put its handle into `started` before the device runs it.

        An interrupt can arrive after the start but before the caller has the returned
        handle; `started` lets it stop the run nevertheless.
        """
        payload = method.to_payload(self.info)
        with self._lock:
            if self._run is not None and not self._run.done:
                raise BusyError("a method is running")
            timeout = max(self._timeout, _LOAD_TIMEOUT)
            reply = self._request(MsgType.METHOD_LOAD, MsgType.ACK, payload, timeout)
            method_id = reply.get("method_id")
            if not isinstance(method_id, int):
                raise ProtocolError("METHOD_LOAD was acknowledged without a method_id")
            run = RunHandle(
                method, method_id, self.info, self.abort, self._set_result, self._stop_run
            )
            started.append(run)
            with self._state_lock:
                self._run = run  # before RUN, as data may follow immediately
            try:
                self._request(MsgType.RUN, MsgType.ACK, {"method_id": method_id})
            except BaseException:
                started.clear()
                self._stop_run(run, started=False)  # it may have started nevertheless
                with self._state_lock:
                    self._run = None
                raise
        return run

    def run(self, method: Method) -> Iterator[Chunk]:
        """Run a method and yield data as it arrives.

        The method is validated and started when the first chunk is requested.
        Leaving the loop early, for any reason, aborts the run and switches the cell
        off. Afterwards, the complete data is available as `last_result`.

        Parameters
        ----------
        method : Method
            The method to run.

        Yields
        ------
        Chunk
            New points or events.
        """
        started: list[RunHandle] = []
        try:
            yield from self._start(method, started)
        finally:
            self._stop_started(started)

    def run_blocking(
        self, method: Method, *, progress: Callable[[Chunk], None] | None = None
    ) -> Result:
        """Run a method and wait for its result.

        Parameters
        ----------
        method : Method
            The method to run.
        progress : callable, optional
            Called with each `Chunk` as it arrives.

        Returns
        -------
        Result
            The complete result; check `Result.reason` for how the run ended.
        """
        started: list[RunHandle] = []
        try:
            run = self._start(method, started)
            for chunk in run:
                if progress is not None:
                    progress(chunk)
            return run.result()
        finally:
            self._stop_started(started)

    def abort(self) -> None:
        """Abort the active run, if any. The device opens the cell."""
        self._request(MsgType.ABORT, MsgType.ACK)

    def _set_result(self, result: Result) -> None:
        self._last_result = result

    def _stop_started(self, started: list[RunHandle]) -> None:
        for run in started:
            if not run.done:
                self._stop_run(run)

    def _stop_run(self, run: RunHandle, started: bool = True) -> None:
        """Abort a run, switch the cell off and wait until that is done.

        With ``started=False``, it is unknown whether the device has started the run.
        """
        try:
            self.abort()
        except DenstatError as exc:
            _log.warning("could not abort the run: %s", exc)
        finally:
            try:
                self.cell(False)
            except DenstatError as exc:
                _log.warning("could not switch the cell off: %s", exc)
        if not (run._finished.wait(self._timeout) if started else self._wait_until_idle()):
            _log.warning("the device did not confirm the end of the run")

    def _wait_until_idle(self) -> bool:
        """Wait until no run is active; there may be no ``DONE`` to wait for."""
        deadline = time.monotonic() + self._timeout
        while time.monotonic() < deadline:
            try:
                if self.status().state != "running":
                    return True
            except DenstatError as exc:
                _log.debug("could not read the status: %s", exc)
                return False
            time.sleep(0.005)
        return False

    def _heartbeat(self) -> None:
        """Show the device that the host is alive (SPEC §4.9)."""
        interval = min(_MAX_HEARTBEAT_INTERVAL, self.info.heartbeat_s / 3)
        timeout = max(self._timeout, 1.0)
        failures = 0
        while not self._stop.wait(interval):
            try:
                self._request(MsgType.PING, MsgType.ACK, timeout=timeout)
                failures = 0
            except DenstatTimeoutError:
                failures += 1
                _log.warning("heartbeat was not answered")
                if failures == 2:
                    self._fail(DenstatConnectionError("the device does not respond"))
                    return
            except DenstatConnectionError:
                return
            except DenstatError as exc:
                _log.warning("heartbeat failed: %s", exc)

    def _manual_set(
        self, mode: str, value: float, current_range: int | str, bandwidth: int | str
    ) -> None:
        if bandwidth != "auto":
            check_index("bandwidth", bandwidth, self.info.bandwidth_settings)
        payload = {
            "mode": mode,
            "value": float(value),
            "current_range": current_range,
            "bandwidth": bandwidth,
        }
        self._request(MsgType.MANUAL_SET, MsgType.ACK, payload)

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
            resync, self._resync = self._resync, True  # until the frame is sent
            try:
                # A delimiter keeps the rest of an interrupted frame from spoiling this one.
                self._transport.write(b"\0" + data if resync else data)
                self._resync = False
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
        if reply.type == MsgType.LDR_INFO and msg_type == MsgType.GET_INFO:
            raise InLoaderError(reply.payload)
        if reply.type != reply_type:
            raise ProtocolError(f"{msg_type.name} was answered with {reply.type.name}")
        return reply.payload

    # --- Reader thread --------------------------------------------------------------

    def _read_loop(self) -> None:
        while not self._stop.is_set():
            try:
                data = self._transport.read()
            except DenstatConnectionError as exc:
                if not self._stop.is_set() and not self._restarting:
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
            if self._run is not None:
                self._run._fail(exc)

    def _dispatch(self, frame: Frame) -> None:
        result: Message | ProtocolError | None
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
        elif frame.header.type == MsgType.DATA and self._run is not None:
            self._run._on_bad_block(result)
        else:
            _log.warning("dropped message: %s", result)

    def _on_unsolicited(self, message: Message) -> None:
        if message.type == MsgType.LOG and isinstance(message.payload, dict):
            level = _LOG_LEVELS.get(str(message.payload.get("level")), logging.INFO)
            _log.log(level, "device: %s", message.payload.get("msg"))
            return
        run = self._run
        if run is not None:
            run._on_message(message)
        else:
            _log.debug("ignoring %s without an active run", message.type.name)

    def _shutdown(self) -> None:
        """Stop the reader thread and close the transport."""
        self._closed = True
        self._stop.set()
        self._reader.join(timeout=1.0)
        self._transport.close()
        if self._run is not None:
            self._run._fail(DenstatConnectionError("the device was closed"))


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
        Serial port; by default the first device found is used. See `list_devices`.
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
        If no device is found or it cannot be opened.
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
        return _connect_first(timeout)
    else:
        transport = SerialTransport(port)
    return Device(transport, timeout=timeout)


def _connect_first(timeout: float) -> Device:
    """Connect to the first device that answers."""
    from denstat.discovery import find_ports

    problems = []
    for port in find_ports():
        try:
            return connect(port, timeout=timeout)
        except DenstatError as exc:
            problems.append(f"{port}: {exc}")
    details = f" ({'; '.join(problems)})" if problems else ""
    raise DenstatConnectionError(f"no DenStat found{details}; pass port= to choose one")
