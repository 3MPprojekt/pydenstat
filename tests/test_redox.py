"""The redox couple model against electrochemical theory."""

import math
from typing import Any

import numpy as np
import pytest

from denstat.errors import ParameterError
from denstat.sim import RedoxCouple

F, RT = 96485.33212, 8.314462618 * 298.15


def sweep(model: RedoxCouple, rate: float, low: float, high: float) -> Any:
    """Cyclic linear sweep in fine steps; returns potentials and mean currents."""
    up = np.arange(low, high, 0.5e-3)
    E = np.concatenate([up, up[::-1]])
    dt = 0.5e-3 / rate
    return E, np.array([model.apply_potential(e, dt)[1] / dt for e in E.tolist()])


@pytest.mark.parametrize(("rate", "n"), [(0.01, 1), (0.1, 1), (0.1, 2)])
def test_reversible_voltammogram(rate: float, n: int) -> None:
    E, I = sweep(RedoxCouple(E0=0.2, n=n, k0=1.0), rate, -0.2, 0.6)
    half = len(E) // 2
    randles_sevcik = 0.4463 * n * F * 1e-5 * 1.0 * math.sqrt(n * F * rate * 1e-9 / RT)
    assert I.max() == pytest.approx(randles_sevcik, rel=0.02)
    E_anodic, E_cathodic = E[I.argmax()], E[half + I[half:].argmin()]
    assert E_anodic - E_cathodic == pytest.approx(0.058 / n, abs=0.003)
    assert (E_anodic + E_cathodic) / 2 == pytest.approx(0.2, abs=0.003)


def test_slow_kinetics_separate_the_peaks() -> None:
    E, I = sweep(RedoxCouple(E0=0.2, k0=1e-6), 0.1, -0.5, 0.9)
    half = len(E) // 2
    assert E[I.argmax()] - E[half + I[half:].argmin()] > 0.2


@pytest.mark.parametrize("dt", [1e-3, 0.01, 0.1])
def test_cottrell(dt: float) -> None:
    model = RedoxCouple(E0=0.0, k0=1.0)
    for _ in range(100):
        I, _ = model.apply_potential(1.0, dt)
    cottrell = F * 1e-5 * math.sqrt(1e-9 / (math.pi * 100 * dt))
    assert pytest.approx(cottrell, rel=0.02) == I


def test_open_circuit_and_nernst_potential() -> None:
    model = RedoxCouple(E0=0.2)
    E, _ = model.apply_current(0.0, 10.0)
    assert pytest.approx(0.2 + RT / F * math.log(1e-6), abs=1e-6) == E
    # A potential held at E0 leaves equal surface concentrations behind.
    model = RedoxCouple(E0=0.2, k0=1.0)
    for _ in range(50):
        model.apply_potential(0.2, 0.1)
    assert model.apply_current(0.0, 1e-6)[0] == pytest.approx(0.2, abs=1e-3)


def test_charge_equals_converted_substance() -> None:
    model = RedoxCouple(E0=0.0, D=4e-10)
    charge = sum(model.apply_potential(0.3, 0.1)[1] for _ in range(50))
    widths = 1e-7 * math.sqrt(0.4) * 1.15 ** np.arange(70)
    assert charge == pytest.approx(-F * 1e-5 * float(model._u @ widths), rel=1e-6)


def test_galvanostatic_transition_time() -> None:
    I = 1e-5
    sand = math.pi * 1e-9 * (F * 1e-5 * 1.0 / (2 * I)) ** 2  # Sand equation
    model = RedoxCouple(E0=0.0, k0=1.0)
    t = E = 0.0
    while E < 1.0:
        E, charge = model.apply_current(I, 0.02)
        assert charge == pytest.approx(I * 0.02)
        t += 0.02
    assert t == pytest.approx(sand, rel=0.02)
    assert E == 100.0  # no species left to sustain the current


def test_series_resistance_and_double_layer() -> None:
    # Far from E0 the couple is inactive, so only Rs and Cdl respond.
    model = RedoxCouple(E0=3.0, Rs=100.0, Cdl=1e-6)
    start, _ = model.apply_current(0.0, 1.0)
    I, charge = 0.0, 0.0
    for _ in range(100):
        I, step_charge = model.apply_potential(start - 0.5, 1e-6)
        charge += step_charge
    assert pytest.approx(-5e-3 * math.exp(-1), rel=0.02) == I  # t = Rs * Cdl
    assert charge == pytest.approx(-0.5e-6 * (1 - math.exp(-1)), rel=0.02)
    E, _ = RedoxCouple(E0=3.0, Rs=100.0, Cdl=1e-6).apply_current(-1e-3, 1e-4)
    assert start - 0.2 == pytest.approx(E, rel=1e-3)  # 0.1 V ohmic + 0.1 V charging


@pytest.mark.parametrize(
    "change", [{"c": 0}, {"k0": -1}, {"alpha": 1}, {"Rs": -1}, {"Cdl": math.inf}, {"E0": math.nan}]
)
def test_invalid_parameters(change: dict[str, Any]) -> None:
    with pytest.raises(ParameterError):
        RedoxCouple(**{"E0": 0.0, **change})
