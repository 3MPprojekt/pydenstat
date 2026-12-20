"""Simulated auxiliary I/O (SPEC §7)."""

import math
from collections.abc import Sequence

from denstat.info import IOInfo
from denstat.io import DEFAULT_PULSE

PULSE_IN = 1e-3
"""Length of the simulated trigger-in pulses in s."""


class AuxIO:
    """State of outputs, inputs and trigger.

    Parameters
    ----------
    info : IOInfo
        Number of channels.
    loopback : bool
        Whether each digital output is wired to the input with the same number.
    trigger_period : float or None
        Time between trigger-in pulses in s of run time; ``None`` for no pulses.
    """

    def __init__(self, info: IOInfo, loopback: bool, trigger_period: float | None) -> None:
        self.trigger_period = math.inf if trigger_period is None else trigger_period
        self.dout = [False] * info.dout
        self.aout = 0.0
        self.pulses: list[tuple[float, float]] = []  # sent: run time and length in s
        self.out_on_start = False
        self.out_pulse_s = DEFAULT_PULSE
        self.in_start = False
        self.in_edge = "rising"
        self._n_din = info.din
        self._loopback = loopback

    @property
    def din(self) -> list[bool]:
        """Levels of the digital inputs."""
        levels = self.dout if self._loopback else []
        return [i < len(levels) and levels[i] for i in range(self._n_din)]

    def set(self, dout: Sequence[bool | None] | None, aout: float | None) -> None:
        """Change outputs; ``None`` means unchanged."""
        if dout is not None:
            pairs = zip(self.dout, dout, strict=True)
            self.dout = [old if new is None else new for old, new in pairs]
        if aout is not None:
            self.aout = float(aout)

    def next_edge(self, t: float, edge: str) -> float:
        """Return the run time of the first edge at the trigger input after `t`."""
        if math.isinf(self.trigger_period):
            return math.inf
        offset = 0.0 if edge == "rising" else PULSE_IN
        count = math.floor((t - offset) / self.trigger_period + 1e-9) + 1
        return max(count, 1) * self.trigger_period + offset

    def level(self, t: float) -> bool:
        """Return the level of the trigger input at run time `t`."""
        return self.next_edge(t, "falling") < self.next_edge(t, "rising")
