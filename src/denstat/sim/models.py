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
    def apply_potential(self, E: float, dt: float) -> float:
        """Hold `E` (V) for `dt` (s) and return the current (A) at the end."""

    @abstractmethod
    def apply_current(self, I: float, dt: float) -> float:
        """Hold `I` (A) for `dt` (s) and return the potential (V) at the end."""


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

    def apply_potential(self, E: float, dt: float) -> float:
        """Return ``E / R``."""
        return E / self.R

    def apply_current(self, I: float, dt: float) -> float:
        """Return ``I * R``."""
        return I * self.R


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

    def apply_potential(self, E: float, dt: float) -> float:
        """Charge the capacitor towards `E`."""
        self._v = E + (self._v - E) * math.exp(-dt / (self.R * self.C))
        return (E - self._v) / self.R

    def apply_current(self, I: float, dt: float) -> float:
        """Charge the capacitor linearly."""
        self._v += I * dt / self.C
        return I * self.R + self._v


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

    def apply_potential(self, E: float, dt: float) -> float:
        """Relax the double layer towards the voltage divider ``Rs``/``Rct``."""
        r_sum = self.Rs + self.Rct
        v_end = E * self.Rct / r_sum
        tau = self.Rs * self.Rct / r_sum * self.Cdl
        self._v = v_end + (self._v - v_end) * math.exp(-dt / tau)
        return (E - self._v) / self.Rs

    def apply_current(self, I: float, dt: float) -> float:
        """Relax the double layer towards ``I * Rct``."""
        v_end = I * self.Rct
        self._v = v_end + (self._v - v_end) * math.exp(-dt / (self.Rct * self.Cdl))
        return I * self.Rs + self._v
