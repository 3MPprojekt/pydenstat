"""Electrochemical cell models for the simulator (SPEC §7).

Models are advanced in time with a constant potential or current per step. The
linear models use the exact solution, so the result does not depend on step size.
"""

import math
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from denstat.errors import ParameterError


def _require_positive(**values: float) -> None:
    for name, value in values.items():
        if not (math.isfinite(value) and value > 0):
            raise ParameterError(f"{name} = {value} must be positive and finite")


class CellModel(ABC):
    """A simulated cell with internal state. A new instance is fully relaxed."""

    @abstractmethod
    def apply_potential(self, E: float, dt: float) -> tuple[float, float]:
        """Hold `E` (V) for `dt` (s); return current (A) at the end and charge passed (C)."""

    @abstractmethod
    def apply_current(self, I: float, dt: float) -> tuple[float, float]:
        """Hold `I` (A) for `dt` (s); return potential (V) at the end and charge passed (C)."""

    @abstractmethod
    def impedance(self, f: float) -> complex:
        """Return the small-signal impedance (Ω) at `f` (Hz) in the present state."""


@dataclass
class Resistor(CellModel):
    """Ohmic resistor.

    Parameters
    ----------
    R : float
        Resistance in Ω.
    """

    R: float

    def __post_init__(self) -> None:
        """Validate the parameters."""
        _require_positive(R=self.R)

    def apply_potential(self, E: float, dt: float) -> tuple[float, float]:
        """Follow Ohm's law."""
        return E / self.R, E / self.R * dt

    def apply_current(self, I: float, dt: float) -> tuple[float, float]:
        """Follow Ohm's law."""
        return I * self.R, I * dt

    def impedance(self, f: float) -> complex:
        """Return ``R``."""
        return complex(self.R)


@dataclass
class RC(CellModel):
    """Resistor and capacitor in series.

    Parameters
    ----------
    R : float
        Resistance in Ω.
    C : float
        Capacitance in F.
    """

    R: float
    C: float
    _v: float = field(default=0.0, init=False, repr=False)  # capacitor voltage

    def __post_init__(self) -> None:
        """Validate the parameters."""
        _require_positive(R=self.R, C=self.C)

    def apply_potential(self, E: float, dt: float) -> tuple[float, float]:
        """Charge the capacitor towards `E`."""
        before = self._v
        self._v = E + (before - E) * math.exp(-dt / (self.R * self.C))
        return (E - self._v) / self.R, (self._v - before) * self.C

    def apply_current(self, I: float, dt: float) -> tuple[float, float]:
        """Charge the capacitor linearly."""
        self._v += I * dt / self.C
        return I * self.R + self._v, I * dt

    def impedance(self, f: float) -> complex:
        """Return ``R + 1/(jωC)``."""
        return self.R + 1 / (2j * math.pi * f * self.C)


@dataclass
class Randles(CellModel):
    """Series resistance with a parallel charge-transfer resistance and capacitance.

    Parameters
    ----------
    Rs : float
        Series resistance in Ω.
    Rct : float
        Charge-transfer resistance in Ω.
    Cdl : float
        Double-layer capacitance in F.
    """

    Rs: float
    Rct: float
    Cdl: float
    _v: float = field(default=0.0, init=False, repr=False)  # voltage across Cdl

    def __post_init__(self) -> None:
        """Validate the parameters."""
        _require_positive(Rs=self.Rs, Rct=self.Rct, Cdl=self.Cdl)

    def apply_potential(self, E: float, dt: float) -> tuple[float, float]:
        """Relax the double layer towards the voltage divider ``Rs``/``Rct``."""
        r_sum = self.Rs + self.Rct
        v_end = E * self.Rct / r_sum
        tau = self.Rs * self.Rct / r_sum * self.Cdl
        before = self._v
        self._v = v_end + (before - v_end) * math.exp(-dt / tau)
        # Steady-state current plus the share that charges the double layer
        charge = E / r_sum * dt + (self._v - before) * tau / self.Rs
        return (E - self._v) / self.Rs, charge

    def apply_current(self, I: float, dt: float) -> tuple[float, float]:
        """Relax the double layer towards ``I * Rct``."""
        v_end = I * self.Rct
        self._v = v_end + (self._v - v_end) * math.exp(-dt / (self.Rct * self.Cdl))
        return I * self.Rs + self._v, I * dt

    def impedance(self, f: float) -> complex:
        """Return ``Rs + Rct / (1 + jωRctCdl)``."""
        return self.Rs + self.Rct / (1 + 2j * math.pi * f * self.Rct * self.Cdl)
