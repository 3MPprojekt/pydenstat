"""Life cycle shared by all runs of the simulated firmware."""

import logging
import math
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import Any

from denstat.protocol import MsgType, PointFlag
from denstat.sim.analog import AnalogFrontEnd, State
from denstat.sim.io import AuxIO

_log = logging.getLogger("denstat")

_HOST_GRACE = 1.0  # s, pause for a silent host to show that it is alive


class Interrupted(Exception):
    """The run was ended from outside; the message is the ``DONE`` reason."""


class SimRun(ABC):
    """One run of a method, executed in its own thread.

    Parameters
    ----------
    method_id : int
        Id of the loaded method.
    common : dict
        The ``common`` map of the method.
    analog : AnalogFrontEnd
        Front end, owned by the run until it ends.
    io : AuxIO
        Auxiliary I/O, which the host can change during the run.
    send : callable
        Sends a message type with an encoded or unencoded payload.
    on_end : callable
        Called before ``DONE`` is sent.
    link_alive : callable
        Returns whether the host heartbeat is intact.
    backlog : callable
        Returns the number of bytes the host has not read yet.
    speed : float
        Speed relative to real time; 0 = as fast as possible.
    max_sample_rate : float
        ADC sample rate in Hz.
    """

    def __init__(
        self,
        *,
        method_id: int,
        common: dict[str, Any],
        analog: AnalogFrontEnd,
        io: AuxIO,
        send: Callable[[MsgType, Any], None],
        on_end: Callable[[], None],
        link_alive: Callable[[], bool],
        backlog: Callable[[], int],
        speed: float,
        max_sample_rate: float,
    ) -> None:
        self.method_id = method_id
        self.t = 0.0
        self._common = common
        self._analog = analog
        self._io = io
        self._send = send
        self._on_end = on_end
        self._link_alive = link_alive
        self._backlog = backlog
        self._speed = speed
        self._adc_period = 1 / max_sample_rate
        self._interrupt: str | None = None
        self._wake = threading.Event()
        self._thread = threading.Thread(target=self._main, name="denstat-sim-run", daemon=True)
        self._n_points = 0
        self._t_last_point = 0.0
        self._state = State(0.0, 0.0, 0.0, 0.0, PointFlag(0))

    def start(self) -> None:
        """Start the run."""
        self._thread.start()

    def interrupt(self, reason: str) -> None:
        """End the run as soon as possible with the given ``DONE`` reason."""
        self._interrupt = reason
        self._wake.set()

    def join(self, timeout: float) -> None:
        """Wait for the run to end."""
        self._thread.join(timeout)

    @abstractmethod
    def _execute(self) -> str:
        """Run the method and return the ``DONE`` reason."""

    def _flush(self, final: bool = False) -> None:  # noqa: B027
        """Send collected data; `final` must not wait or raise."""

    def _idle(self) -> None:  # noqa: B027
        """Do periodic work while waiting in real time."""

    def _main(self) -> None:
        message = None
        cell_off = self._common.get("cell_off_at_end", True)
        try:
            self._synchronise()
            self._begin()
            reason = self._execute()
        except Interrupted as exc:
            reason = str(exc)
        except Exception as exc:
            _log.exception("simulated run failed")
            reason, message = "error", str(exc)
        self._analog.open_circuit = False
        if cell_off or reason != "completed":
            self._analog.on = False
            self._event("cell_off", final=True)
        self._flush(final=True)
        done = {"method_id": self.method_id, "reason": reason, "n_points": self._n_points}
        if message is not None:
            done["msg"] = message
        self._on_end()
        self._send(MsgType.DONE, done)

    def _synchronise(self) -> None:
        """Wait for the start trigger and send the start pulse, as configured."""
        trigger = self._common.get("trigger") or {}
        if self._io.in_start or trigger.get("wait_in"):
            period = self._io.trigger_period
            instant = self._speed == 0 and math.isfinite(period)
            due = time.monotonic() + (0 if instant else period / (self._speed or 1))
            while (remaining := due - time.monotonic()) > 0:
                self._wake.wait(min(remaining, 0.05))
                self._check()
            self._analog.advance(period)
            self._event("trigger_in")
        if self._io.out_on_start or trigger.get("pulse_out"):
            self._io.pulses.append((0.0, self._io.out_pulse_s))

    def _trigger_flag(self) -> PointFlag:
        """Return ``TRIGGER_IN`` if a trigger came since the previous point."""
        edge = self._io.next_edge(self._t_last_point, self._io.in_edge)
        self._t_last_point = self.t
        return PointFlag.TRIGGER_IN if edge <= self.t + 1e-9 else PointFlag(0)

    def _begin(self) -> None:
        self._wall_start = time.monotonic()
        current_range = self._common.get("current_range", "auto")
        self._analog.fixed_range = None if current_range == "auto" else current_range
        self._analog.auto_range_min = self._common.get("auto_range_min")
        self._analog.bandwidth = self._common.get("bandwidth", "auto")
        self._analog.on = False
        self._state = self._analog.advance(0.0)  # open-circuit potential
        self._analog.on = True
        self._event("cell_on")

    def _check(self) -> None:
        """End the run if it was interrupted or the host is gone."""
        if self._interrupt is not None:
            raise Interrupted(self._interrupt)
        if not self._link_alive():
            self._wait_for_host()

    def _wait_for_host(self) -> None:
        """Pause for a silent host, and end the run if it stays silent.

        The run shares Python's interpreter lock with the host. Computing as fast as
        possible, it can keep the threads of the host from running for seconds.
        """
        deadline = time.monotonic() + _HOST_GRACE
        while not self._link_alive():
            if time.monotonic() >= deadline:
                raise Interrupted("disconnected")
            self._wake.wait(0.01)
            if self._interrupt is not None:
                raise Interrupted(self._interrupt)

    def _pace(self) -> None:
        """Wait until the simulated time is due."""
        if self._speed == 0:
            return
        due = self._wall_start + self.t / self._speed
        while (remaining := due - time.monotonic()) > 0:
            self._idle()
            self._wake.wait(min(remaining, 0.05))
            self._check()

    def _event(self, kind: str, data: dict[str, Any] | None = None, final: bool = False) -> None:
        self._flush(final)  # keep events and data in order
        self._send(MsgType.EVENT, {"t": self.t, "kind": kind, **(data or {})})
