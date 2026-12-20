"""Simulated analog front end: cell control, range selection and noise (SPEC §7)."""

import copy
import math
from dataclasses import dataclass

import numpy as np

from denstat.protocol import PointFlag
from denstat.sim.models import CellModel

# In auto mode, a smaller range is selected below this fraction of its full scale.
_DOWN_THRESHOLD = 0.9


@dataclass(frozen=True)
class State:
    """True (noise-free) values at the end of a time step.

    Attributes
    ----------
    E, I, E_ce : float
        Potential in V, current in A, counter electrode voltage in V.
    charge : float
        Charge passed during the step in C.
    flags : PointFlag
        Limits that were active.
    """

    E: float
    I: float
    E_ce: float
    charge: float
    flags: PointFlag


class AnalogFrontEnd:
    """Applies setpoints to a cell model and measures it.

    Parameters
    ----------
    cell : CellModel
        The connected cell; modified in place.
    ranges : list of float
        Full-scale currents in A, largest first.
    potential_range : tuple of float
        Potential limits in V.
    compliance : float
        Compliance voltage in V.
    noise_rel, noise_abs : float
        Noise settings; see `SimConfig`.
    seed : int
        Seed of the noise generator.
    """

    def __init__(
        self,
        cell: CellModel,
        ranges: list[float],
        potential_range: tuple[float, float],
        compliance: float,
        noise_rel: float,
        noise_abs: float,
        seed: int,
    ) -> None:
        self._cell = cell
        self._ranges = ranges
        self._potential_range = potential_range
        self._compliance = compliance
        self._noise_rel = noise_rel
        self._noise_abs = noise_abs
        self._rng = np.random.default_rng(seed)
        self.on = False
        self.open_circuit = False
        """Disconnects the cell temporarily, for ``ocp`` segments."""
        self.mode = "pot"
        self.setpoint = 0.0
        self.fixed_range: int | None = None  # None = auto
        self.auto_range_min: int | None = None
        self.bandwidth: int | str = "auto"  # reported only, has no effect
        self.active_range = 0

    def advance(self, dt: float) -> State:
        """Advance the cell by `dt` s at the present setpoint."""
        flags = PointFlag(0)
        if not self.on or self.open_circuit:
            E, _ = self._cell.apply_current(0.0, dt)
            return State(E, 0.0, 0.0, 0.0, flags)
        if self.mode == "pot":
            E = self.setpoint
            I, charge = self._cell.apply_potential(E, dt)
        else:
            before = copy.copy(self._cell)
            I = self.setpoint
            E, charge = self._cell.apply_current(I, dt)
            if abs(E) >= self._compliance:
                # The CE amplifier saturates and acts as a voltage source.
                self._cell = before
                E = math.copysign(self._compliance, E)
                I, charge = self._cell.apply_potential(E, dt)
                flags |= PointFlag.COMPLIANCE
        low, high = self._potential_range
        if not low <= E <= high:
            flags |= PointFlag.POTENTIAL_RANGE
        return State(E, I, -E, charge, flags)

    def select_range(self, I: float) -> None:
        """Set `active_range`, with hysteresis in auto mode."""
        if self.fixed_range is not None:
            self.active_range = self.fixed_range
            return
        last = len(self._ranges) - 1 if self.auto_range_min is None else self.auto_range_min
        active = min(self.active_range, last)
        while active > 0 and abs(I) > self._ranges[active]:
            active -= 1
        while active < last and abs(I) <= _DOWN_THRESHOLD * self._ranges[active + 1]:
            active += 1
        self.active_range = active

    def measure(self, E: float, I: float, n_avg: int = 1) -> tuple[float, float, PointFlag]:
        """Return noisy readings of `E` and `I` in the active range, and overload flags."""
        full_scale = self._ranges[self.active_range]
        scale = 1 / math.sqrt(n_avg)
        noise_E, noise_rel, noise_abs = self._rng.standard_normal(3).tolist()
        E_meas = E + noise_E * self._noise_rel * abs(E) * scale
        noise_I = noise_rel * self._noise_rel * abs(I) + noise_abs * self._noise_abs
        I_meas = min(max(I + noise_I * scale, -full_scale), full_scale)  # ADC saturates
        overload = abs(I) > full_scale
        return E_meas, I_meas, PointFlag.CURRENT_OVERLOAD if overload else PointFlag(0)

    @property
    def full_scale(self) -> float:
        """Full scale of the active range in A."""
        return self._ranges[self.active_range]

    def impedance(self, f: float) -> complex:
        """Return the impedance of the cell in its present state, in Ω."""
        return self._cell.impedance(f)

    def gain_noise(self, I: float, n_avg: int) -> complex:
        """Return a noisy complex factor close to 1 for a signal of amplitude `I`."""
        re, im = self._rng.standard_normal(2).tolist()
        sigma = math.hypot(self._noise_rel, self._noise_abs / I) / math.sqrt(n_avg)
        return 1 + sigma * complex(re, im)

    def connect(self, cell: CellModel) -> None:
        """Connect another cell."""
        self._cell = cell
