"""Receiving side of a run (SPEC §6.2)."""

import logging
import queue
import threading
from collections.abc import Callable, Iterator
from datetime import datetime, timezone
from typing import Any

import numpy as np
import numpy.typing as npt

from denstat.errors import DenstatError, DenstatTimeoutError, ProtocolError, UnknownColumnError
from denstat.info import DeviceInfo
from denstat.methods import Method
from denstat.protocol import DataBlock, Message, MsgType
from denstat.results import Chunk, Event, Result, eis_columns

_log = logging.getLogger("denstat")

# Blocking waits are split up, because on Windows they cannot be interrupted by Ctrl+C.
_WAIT_SLICE = 0.1


class RunHandle:
    """A run in progress, returned by `Device.start`.

    Iterate over it to get each `Chunk` as it arrives; several iterators share the
    chunks between them. Data is collected for `result` whether or not it is iterated.
    Pressing Ctrl+C while waiting for chunks or the result aborts the run and switches
    the cell off.

    Attributes
    ----------
    method : Method
        The running method.
    method_id : int
        Id assigned by the device.
    """

    def __init__(
        self,
        method: Method,
        method_id: int,
        info: DeviceInfo,
        abort: Callable[[], None],
        on_result: Callable[[Result], None],
        stop: Callable[["RunHandle"], None],
    ) -> None:
        self.method = method
        self.method_id = method_id
        self._info = info
        self._abort = abort
        self._on_result = on_result
        self._stop = stop
        self._started_at = datetime.now(timezone.utc)
        self._queue: queue.SimpleQueue[Chunk] = queue.SimpleQueue()
        self._finished = threading.Event()
        self._finish_lock = threading.Lock()
        self._error: DenstatError | None = None
        self._result: Result | None = None
        # Written by the reader thread only
        self._chunks: list[dict[str, npt.NDArray[Any]]] = []
        self._events: list[Event] = []
        self._next_block = 0
        self._n_points = 0
        self._t = 0.0

    @property
    def done(self) -> bool:
        """Whether the run has ended."""
        return self._finished.is_set()

    def abort(self) -> None:
        """Ask the device to abort the run; `result` still returns the data so far."""
        self._abort()

    def result(self, timeout: float | None = None) -> Result:
        """Wait for the end of the run.

        Parameters
        ----------
        timeout : float, optional
            Longest time to wait in s; by default without limit.

        Raises
        ------
        DenstatTimeoutError
            If the run has not ended in time. It continues.
        DenstatError
            If the connection was lost. The data received until then is available as
            `Device.last_result`.
        """
        waited = 0.0
        try:
            while not self._finished.wait(_WAIT_SLICE):
                waited += _WAIT_SLICE
                if timeout is not None and waited >= timeout:
                    raise DenstatTimeoutError(f"the run has not ended within {timeout:g} s")
        except KeyboardInterrupt:
            self._stop_if_running()
            raise
        if self._error is not None:
            raise self._error
        assert self._result is not None
        return self._result

    def __iter__(self) -> Iterator[Chunk]:
        """Yield chunks until the run ends; raises if the connection is lost."""
        try:  # around everything, as an interrupt can arrive at any line
            while True:
                finished = self._finished.is_set()  # before looking for remaining chunks
                try:
                    yield self._queue.get(block=not finished, timeout=_WAIT_SLICE)
                except queue.Empty:
                    if finished:
                        break
        except KeyboardInterrupt:
            self._stop_if_running()
            raise
        if self._error is not None:
            raise self._error

    def _stop_if_running(self) -> None:
        if not self.done:
            self._stop(self)

    # --- Called by the reader thread ------------------------------------------------

    def _on_message(self, message: Message) -> None:
        if self.done:
            return
        if isinstance(message.payload, DataBlock):
            self._on_block(message.payload)
        elif message.type == MsgType.EVENT:
            try:
                self._add_event(Event.from_dict(message.payload))
            except ProtocolError as exc:
                _log.warning("dropped message: %s", exc)
        elif message.type == MsgType.EIS_POINT:
            self._on_eis_point(message.payload)
        elif message.type == MsgType.DONE:
            self._on_done(message.payload)
        else:
            _log.debug("ignoring %s", message.type.name)

    def _on_block(self, block: DataBlock) -> None:
        if block.method_id != self.method_id:
            _log.debug("ignoring data of method %d", block.method_id)
            return
        self._check_index(block.block_index)
        self._next_block = block.block_index + 1
        sizes = [values.size for values in block.columns.values()]
        if not sizes or not sizes[0]:
            return
        self._n_points += sizes[0]
        if "t" in block.columns:
            self._t = float(block.columns["t"][-1])
        columns = block.columns
        try:
            columns = self.method.derive_columns(columns)
        except Exception:  # a faulty recipe must not stop the reader thread
            _log.exception("derive_columns failed; using the data as received")
        self._chunks.append(columns)
        self._queue.put(Chunk(columns=columns))

    def _on_eis_point(self, payload: dict[str, Any]) -> None:
        try:
            index = int(payload["index"])
            columns = eis_columns(payload)
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            _log.warning("dropped invalid EIS_POINT: %r", exc)  # reported as gap later
            return
        self._check_index(index)
        self._next_block = index + 1
        self._n_points += 1
        self._t = float(columns["t"][0])
        self._chunks.append(columns)
        self._queue.put(Chunk(columns=columns))

    def _on_bad_block(self, exc: ProtocolError) -> None:
        """Handle an undecodable DATA block."""
        _log.warning("dropped DATA block: %s", exc)
        if isinstance(exc, UnknownColumnError) and exc.method_id == self.method_id:
            self._check_index(exc.block_index)
            self._add_gap(exc.block_index, 1)
            self._next_block = exc.block_index + 1
        # Otherwise the index is not reliable; the next block reveals the gap.

    def _check_index(self, index: int) -> None:
        if index != self._next_block:
            _log.warning("lost data: expected block %d, received %d", self._next_block, index)
            self._add_gap(self._next_block, index - self._next_block)

    def _add_gap(self, first_block: int, n_blocks: int | None) -> None:
        data = {"first_block": first_block, "n_blocks": n_blocks}
        self._add_event(Event(self._t, "data_gap", data))

    def _add_event(self, event: Event) -> None:
        self._events.append(event)
        self._queue.put(Chunk(events=[event]))

    def _on_done(self, payload: dict[str, Any]) -> None:
        n_points = payload.get("n_points", self._n_points)
        if n_points != self._n_points and not any(e.kind == "data_gap" for e in self._events):
            # The last blocks were lost, so no later index revealed it.
            _log.warning("lost data: received %d of %s points", self._n_points, n_points)
            self._add_gap(self._next_block, None)
        self._finish(str(payload.get("reason", "error")), str(payload.get("msg") or ""))

    def _fail(self, error: DenstatError) -> None:
        """End the run because the connection was lost."""
        self._finish("disconnected", str(error), error)

    def _finish(self, reason: str, message: str, error: DenstatError | None = None) -> None:
        with self._finish_lock:  # DONE and a lost connection may coincide
            if not self.done:
                self._error = error
                self._build_result(reason, message)
                self._finished.set()

    def _build_result(self, reason: str, message: str) -> None:
        names = list(dict.fromkeys(name for chunk in self._chunks for name in chunk))
        self._result = Result(
            method=self.method,
            info=self._info,
            started_at=self._started_at,
            finished_at=datetime.now(timezone.utc),
            reason=reason,
            data={n: np.concatenate([c[n] for c in self._chunks if n in c]) for n in names},
            events=self._events,
            message=message,
        )
        self._on_result(self._result)
