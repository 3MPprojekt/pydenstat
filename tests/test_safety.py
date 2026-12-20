"""Interrupts, aborts and concurrent use (SPEC §4.9, §6.2)."""

import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest

import denstat
from denstat import Sequence
from denstat.device import Device
from denstat.framing import FrameDecoder
from denstat.protocol import MsgType
from denstat.sequence import hold, stop
from denstat.sim import Resistor, SimConfig, SimTransport

ENDLESS = Sequence([hold(0.5, None, stop=[stop("I", ">", 1)])])


class Interrupting(SimTransport):
    """Raises KeyboardInterrupt in `write`, for one message type, as if by Ctrl+C.

    `after` is the number of bytes of the frame that are still sent.
    """

    def __init__(self, msg_type: MsgType, after: int | None = None) -> None:
        super().__init__(SimConfig(cell=Resistor(1000), speed=1))
        self.sent: list[int] = []
        self._msg_type: MsgType | None = msg_type
        self._after = after

    def write(self, data: bytes) -> None:
        (frame,) = FrameDecoder().feed(data)
        self.sent.append(frame.header.type)
        if frame.header.type == self._msg_type:
            self._msg_type = None
            super().write(data[: self._after])
            raise KeyboardInterrupt
        super().write(data)


def use(dev: Device, how: str) -> Any:
    if how == "run_blocking":
        return dev.run_blocking(ENDLESS)
    if how == "run":
        return list(dev.run(ENDLESS))
    return dev.start(ENDLESS)


@pytest.mark.parametrize("how", ["run_blocking", "run", "start"])
@pytest.mark.parametrize("msg_type", [MsgType.METHOD_LOAD, MsgType.RUN])
@pytest.mark.parametrize("after", [None, 5, 0])
def test_interrupt_while_starting(how: str, msg_type: MsgType, after: int | None) -> None:
    transport = Interrupting(msg_type, after)
    with Device(transport) as dev:
        with pytest.raises(KeyboardInterrupt):
            use(dev, how)
        status = dev.status()
        assert not status.cell_on
        if msg_type == MsgType.RUN:
            # ABORT was understood although the frame before it was cut off.
            sent = transport.sent
            assert sent[sent.index(MsgType.RUN) + 1 :][:2] == [MsgType.ABORT, MsgType.CELL]
        dev.run_blocking(Sequence([hold(0, 0.01)]))  # the device is still usable


@pytest.mark.parametrize("how", ["run_blocking", "run"])
def test_interrupt_between_start_and_return(how: str, monkeypatch: pytest.MonkeyPatch) -> None:
    transport = SimTransport(SimConfig(speed=1))
    with Device(transport) as dev:
        original = dev._start

        def start(method: Any, started: list[Any]) -> Any:
            original(method, started)
            raise KeyboardInterrupt

        monkeypatch.setattr(dev, "_start", start)
        with pytest.raises(KeyboardInterrupt):
            use(dev, how)
        assert dev.last_result is not None
        assert dev.last_result.reason == "aborted"
        assert not transport.device.cell_on


def fail(_: Any) -> None:
    raise ValueError


@pytest.mark.parametrize("msg_type", [MsgType.ABORT, MsgType.CELL])
def test_second_interrupt_while_stopping(msg_type: MsgType) -> None:
    transport = Interrupting(msg_type, after=4)
    with Device(transport) as dev:
        with pytest.raises(KeyboardInterrupt):
            dev.run_blocking(ENDLESS, progress=fail)
        deadline = time.monotonic() + 2
        while transport.device.cell_on and time.monotonic() < deadline:
            time.sleep(0.01)
        assert not transport.device.cell_on


CTRL_C = """
import _thread, sys, threading
import denstat
from denstat.sequence import hold, stop

def progress(chunk):
    if chunk.columns and not timers:
        timers.append(threading.Timer(0.1, _thread.interrupt_main))
        timers[0].start()

timers = []
method = denstat.Sequence([hold(0.5, None, stop=[stop("I", ">", 1)])])
dev = denstat.connect(simulate=denstat.SimConfig(speed=1))
try:
    if sys.argv[1] == "run_blocking":
        dev.run_blocking(method, progress=progress)
    elif sys.argv[1] == "result":
        handle = dev.start(method)
        threading.Timer(0.2, _thread.interrupt_main).start()
        handle.result()
    else:
        for chunk in dev.start(method):
            progress(chunk)
except KeyboardInterrupt:
    print("interrupted", dev.status().state, dev.status().cell_on, dev.last_result.reason)
"""


@pytest.mark.parametrize("how", ["run_blocking", "result", "iterate"])
def test_real_interrupt(how: str) -> None:
    done = subprocess.run(
        [sys.executable, "-c", CTRL_C, how], capture_output=True, text=True, timeout=30
    )
    assert done.stdout.split() == ["interrupted", "loaded", "False", "aborted"], done.stderr


# --- Threads ------------------------------------------------------------------------


@pytest.fixture
def dev() -> Iterator[Device]:
    config = SimConfig(cell=Resistor(1000), speed=1, io_loopback=True)
    with denstat.connect(simulate=config) as device:
        yield device


def in_threads(*tasks: Callable[[], Any]) -> list[Any]:
    """Run all tasks at the same time and return their results or exceptions."""
    results: list[Any] = [None] * len(tasks)
    barrier = threading.Barrier(len(tasks))

    def work(i: int, task: Callable[[], Any]) -> None:
        barrier.wait()
        try:
            results[i] = task()
        except Exception as exc:
            results[i] = exc

    threads = [threading.Thread(target=work, args=item) for item in enumerate(tasks)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
        assert not thread.is_alive(), "deadlock"
    return results


def test_only_one_of_many_threads_starts_a_run(dev: Device) -> None:
    method = Sequence([hold(0.5, 0.3)])
    results = in_threads(*[lambda: dev.run_blocking(method)] * 8)
    winners = [r for r in results if isinstance(r, denstat.Result)]
    assert len(winners) == 1
    # The refused threads did not disturb the run.
    assert (winners[0].reason, len(winners[0].data["t"])) == ("completed", 30)
    assert sum(isinstance(r, denstat.BusyError) for r in results) == 7


def test_many_threads_use_the_device_during_a_run(dev: Device) -> None:
    def poll() -> int:
        for i in range(30):
            dev.io.dout = [None, bool(i % 2), None, None]
            assert len(dev.io.din) == 4
            assert dev.ping() < 1
            dev.status()
        return 30

    result, *others = in_threads(lambda: dev.run_blocking(Sequence([hold(0.5, 0.5)])), *[poll] * 6)
    assert others == [30] * 6
    assert (result.reason, len(result.data["t"])) == ("completed", 50)


def handle_reason(handle: denstat.RunHandle) -> Callable[[], str]:
    return lambda: handle.result(timeout=5).reason


def test_abort_from_many_threads(dev: Device) -> None:
    for _ in range(5):
        handle = dev.start(ENDLESS)
        outcomes = in_threads(*[dev.abort] * 4, handle_reason(handle))
        assert outcomes == [None] * 4 + ["aborted"]
        assert not dev.status().cell_on


def test_close_from_another_thread(dev: Device) -> None:
    handle = dev.start(ENDLESS)
    results = in_threads(lambda: handle.result(timeout=5).reason, *[dev.close] * 3)
    assert results == ["aborted", None, None, None]
    with pytest.raises(denstat.DenstatConnectionError, match="closed"):
        dev.ping()
