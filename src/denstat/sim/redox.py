"""Redox couple with planar diffusion and Butler-Volmer kinetics (SPEC §7)."""

import cmath
import math
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np
import numpy.typing as npt

from denstat.errors import ParameterError
from denstat.sim.models import CellModel, _require_positive

_F = 96485.33212  # C/mol
_R = 8.314462618  # J/(mol K)
_T = 298.15  # K

_N_CELLS = 70
_GROWTH = 1.15
_FIRST_CELL = 1e-7  # m, for D = 1e-9 m²/s
_OXIDISED_FRACTION = 1e-6
_MIN_DT = 1e-9
_E_BOUND = 100.0  # V, returned if a current cannot be sustained

# Every step is divided with growing sub-steps, as the current changes fastest right
# after a change of the setpoint.
_SUB_STEPS = (1 / 16, 1 / 16, 1 / 8, 1 / 4, 1 / 2)

# Potential steps above this height (V), such as pulses, need a finer division.
_JUMP = 0.01
_FINE_GROWTH = 1.2
_FINE_SUB_STEPS = tuple(
    _FINE_GROWTH**i * (_FINE_GROWTH - 1) / (_FINE_GROWTH**30 - 1) for i in range(30)
)


def _find_root(f: Callable[[float], float], guess: float) -> float:
    """Return the root of the decreasing function `f`, limited to ``±_E_BOUND``."""
    f_guess = f(guess)
    if f_guess == 0:
        return guess
    direction = 1.0 if f_guess > 0 else -1.0
    a, fa = guess, f_guess
    width = 1e-3
    while True:
        b = max(-_E_BOUND, min(_E_BOUND, guess + direction * width))
        fb = f(b)
        if fb * direction <= 0:
            break
        if abs(b) >= _E_BOUND:
            return b
        a, fa = b, fb
        width *= 4
    # Regula falsi, Illinois variant
    side = 0
    for _ in range(100):
        if abs(b - a) < 1e-12 or fa == fb:
            break
        c = (a * fb - b * fa) / (fb - fa)
        fc = f(c)
        if fc == 0:
            return c
        if fc * fb > 0:
            if abs(c - b) < 1e-12:
                return c
            b, fb = c, fc
            if side == 1:
                fa /= 2
            side = 1
        else:
            if abs(c - a) < 1e-12:
                return c
            a, fa = c, fc
            if side == -1:
                fb /= 2
            side = -1
    return b


@dataclass
class RedoxCouple(CellModel):
    """Dissolved redox couple O + n e⁻ ⇌ R at a planar electrode at 25 °C.

    Initially, only the reduced form R is present (apart from a trace of O, which
    defines the open-circuit potential), so an anodic sweep gives a positive peak.
    Both forms have the same diffusion coefficient.

    Parameters
    ----------
    E0 : float
        Formal potential vs RE in V.
    n : int
        Number of electrons.
    c : float
        Bulk concentration in mol/m³; 1 mol/m³ = 1 mM.
    D : float
        Diffusion coefficient in m²/s.
    A : float
        Electrode area in m².
    k0 : float
        Standard rate constant in m/s.
    alpha : float
        Cathodic transfer coefficient, between 0 and 1.
    Rs : float
        Uncompensated series resistance in Ω; may be 0.
    Cdl : float
        Double-layer capacitance in F; may be 0.
    """

    E0: float
    n: int = 1
    c: float = 1.0
    D: float = 1e-9
    A: float = 1e-5
    k0: float = 1e-2
    alpha: float = 0.5
    Rs: float = 0.0
    Cdl: float = 0.0

    # Deviation of the concentration of R from its bulk value in each cell
    _u: npt.NDArray[np.float64] = field(init=False, repr=False, compare=False)
    _surface: float = field(init=False, repr=False, compare=False)  # R at the electrode
    _E_int: float = field(init=False, repr=False, compare=False)  # without ohmic drop
    _E_applied: float = field(init=False, repr=False, compare=False)
    _inverse: dict[float, npt.NDArray[np.float64]] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        """Validate the parameters and set up the grid."""
        _require_positive(n=self.n, c=self.c, D=self.D, A=self.A, k0=self.k0)
        for name in ("Rs", "Cdl"):
            value = getattr(self, name)
            if not (math.isfinite(value) and value >= 0):
                raise ParameterError(f"{name} = {value} must be finite and not negative")
        if not 0 < self.alpha < 1:
            raise ParameterError(f"alpha = {self.alpha} must be between 0 and 1")
        if not math.isfinite(self.E0):
            raise ParameterError(f"E0 = {self.E0} must be finite")
        self._u = np.zeros(_N_CELLS)
        self._surface = self.c
        self._nf = self.n * _F / (_R * _T)
        self._nFA = self.n * _F * self.A
        self._total = self.c * (1 + _OXIDISED_FRACTION)
        self._E_int = self.E0 + math.log(_OXIDISED_FRACTION) / self._nf
        self._E_applied = self._E_int
        h = _FIRST_CELL * math.sqrt(self.D / 1e-9) * _GROWTH ** np.arange(_N_CELLS)
        exchange = self.D / ((h[1:] + h[:-1]) / 2)
        operator = np.zeros((_N_CELLS, _N_CELLS))
        inner = np.arange(_N_CELLS - 1)
        operator[inner, inner] += exchange
        operator[inner + 1, inner + 1] += exchange
        operator[inner, inner + 1] -= exchange
        operator[inner + 1, inner] -= exchange
        self._h0 = float(h[0])
        self._operator = operator / h[:, None]

    def apply_potential(self, E: float, dt: float) -> tuple[float, float]:
        """Hold `E` for `dt`; see `CellModel.apply_potential`."""
        I = charge = 0.0
        jumped = abs(E - self._E_applied) > _JUMP
        self._E_applied = E
        for fraction in _FINE_SUB_STEPS if jumped else _SUB_STEPS:
            h = max(dt * fraction, _MIN_DT)
            flux = self._prepare(h)
            before = self._E_int
            if self.Rs == 0:
                self._E_int = E
            else:
                self._E_int = self._solve(lambda e: (E - e) / self.Rs, flux, h)
            I = self._commit(flux(self._E_int), before, h)
            charge += I * dt * fraction
        return I, charge

    def apply_current(self, I: float, dt: float) -> tuple[float, float]:
        """Hold `I` for `dt`; see `CellModel.apply_current`."""
        for fraction in _SUB_STEPS:
            h = max(dt * fraction, _MIN_DT)
            flux = self._prepare(h)
            before = self._E_int
            self._E_int = self._solve(lambda _: I, flux, h)
            self._commit(flux(self._E_int), before, h)
        self._E_applied = self._E_int + I * self.Rs
        return self._E_applied, I * dt

    def impedance(self, f: float) -> complex:
        """Return the impedance for kinetics, semi-infinite diffusion, Cdl and Rs."""
        omega = 2 * math.pi * f
        oxidation, reduction = self._rates(self._E_int)
        slope = self._nf * (
            (1 - self.alpha) * oxidation * self._surface
            + self.alpha * reduction * (self._total - self._surface)
        )
        diffusion = 1 + (oxidation + reduction) / cmath.sqrt(1j * omega * self.D)
        admittance = self._nFA * slope / diffusion + 1j * omega * self.Cdl
        return self.Rs + 1 / admittance

    def _rates(self, E_int: float) -> tuple[float, float]:
        """Return the rate constants of oxidation and reduction in m/s."""
        x = max(-300.0, min(300.0, self._nf * (E_int - self.E0)))
        return self.k0 * math.exp((1 - self.alpha) * x), self.k0 * math.exp(-self.alpha * x)

    def _solve(
        self, supplied: Callable[[float], float], flux: Callable[[float], float], h: float
    ) -> float:
        """Return the interfacial potential at which the supplied current is consumed."""
        before = self._E_int
        return _find_root(
            lambda e: supplied(e) - self._nFA * flux(e) - self.Cdl * (e - before) / h, before
        )

    def _prepare(self, h: float) -> Callable[[float], float]:
        """Solve diffusion for one sub-step, up to the still unknown surface flux.

        Returns the flux of R being oxidised, in mol/(m² s), as a function of the
        interfacial potential.
        """
        key = float(f"{h:.9g}")
        inverse = self._inverse.get(key)
        if inverse is None:
            if len(self._inverse) >= 256:
                self._inverse.clear()
            inverse = np.linalg.inv(np.eye(_N_CELLS) + h * self._operator)
            self._inverse[key] = inverse
        self._free = inverse @ self._u
        self._response = inverse[:, 0] * (h / self._h0)
        # Surface concentration = free - flux * resistance
        free = self.c + float(self._free[0])
        resistance = float(self._response[0]) + self._h0 / (2 * self.D)

        def flux(E_int: float) -> float:
            oxidation, reduction = self._rates(E_int)
            total = oxidation + reduction
            return (total * free - reduction * self._total) / (1 + total * resistance)

        return flux

    def _commit(self, flux: float, E_before: float, h: float) -> float:
        """Complete a sub-step and return the total current."""
        self._u = self._free - flux * self._response
        self._surface = self.c + float(self._u[0]) - flux * self._h0 / (2 * self.D)
        return self._nFA * flux + self.Cdl * (self._E_int - E_before) / h
