"""Recipes: compilation, validation, registry and end-to-end runs."""

import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pytest

import denstat
from denstat import CA, CP, CV, LSV, OCP, Method, ParameterError, Recipe, Result, Sequence
from denstat.info import DeviceInfo
from denstat.recipes import base
from denstat.sequence import hold
from denstat.sim import RC, RedoxCouple, Resistor, SimConfig


@pytest.fixture(scope="module")
def info() -> DeviceInfo:
    with denstat.connect(simulate=True) as dev:
        return dev.info


def run(method: Method, cell: Any = None, **config: Any) -> Result:
    sim = SimConfig(cell=cell or Resistor(1000), noise_rel=0, noise_abs=0, **config)
    with denstat.connect(simulate=sim) as dev:
        result = dev.run_blocking(method)
        if not any(event.kind == "stop_condition" for event in result.events):
            assert len(result.data["t"]) == method.estimate(dev.info)[1]
    return result


# --- End to end ---------------------------------------------------------------------


def test_ocp() -> None:
    result = run(OCP(2), RedoxCouple(E0=0.2))
    assert list(result.data) == ["t", "E", "flags"]
    assert result.data["t"] == pytest.approx(np.arange(1, 21) * 0.1)
    assert result.data["E"] == pytest.approx(0.2 - 0.0592 * 6, abs=1e-3)


def test_ca() -> None:
    result = run(CA([(0.5, 0.1), (-0.5, 0.2)], t_interval=0.05))
    assert result.data["I"] == pytest.approx([0.5e-3] * 2 + [-0.5e-3] * 4)
    assert result.data["cycle"].tolist() == [0, 0, 1, 1, 1, 1]
    assert result.data["cycle"].dtype == np.uint16


def test_ca_cottrell_decay() -> None:
    result = run(CA([(0.6, 10)], t_interval=0.1), RedoxCouple(E0=0.2))
    product = result.data["I"] * np.sqrt(result.data["t"])
    expected = 96485 * 1e-5 * np.sqrt(1e-9 / np.pi)
    assert product[5:] == pytest.approx(expected, rel=0.03)


def test_cp() -> None:
    result = run(CP([(1e-3, 0.02), (-2e-3, 0.02)], current_range=0))
    assert result.data["E"] == pytest.approx([1, 1, -2, -2])
    assert result.data["I_set"] == pytest.approx([1e-3, 1e-3, -2e-3, -2e-3])
    assert result.data["cycle"].tolist() == [0, 0, 1, 1]
    assert result.reason == "completed"


@pytest.mark.parametrize(("sign", "condition"), [(1, 1), (-1, 0)])
def test_cp_stops_at_the_potential_limits(sign: int, condition: int) -> None:
    method = CP([(sign * 1e-3, 100)], t_interval=0.1, E_limits=(-2, 2), current_range=1)
    result = run(method, RC(100, 1e-3))  # 1 V/s
    (event,) = (e for e in result.events if e.kind == "stop_condition")
    assert (event.data["condition"], result.reason) == (condition, "completed")
    assert event.t == pytest.approx(1.9, abs=0.02)


def test_cp_limits_also_apply_during_equilibration() -> None:
    method = CP([(1e-3, 1)], E_limits=(-2, 2), current_range=1, equilibration_t=100)
    result = run(method, RC(100, 1e-3))
    assert result.data == {}
    assert [e.kind for e in result.events].count("stop_condition") == 1


def test_lsv() -> None:
    result = run(LSV(0.5, -0.5, scan_rate=0.1, E_step=0.01))
    assert len(result.data["t"]) == 101
    assert result.data["E_set"] == pytest.approx(np.linspace(0.5, -0.5, 101), abs=1e-7)
    assert result.data["I"] == pytest.approx(result.data["E_set"] / 1000)
    assert result.data["t"][-1] == pytest.approx(10.1)


CYCLE = [0.1, 0.2, 0.1, 0, -0.1, 0]


@pytest.mark.parametrize(
    ("n_cycles", "E_end", "levels", "cycles"),
    [
        (1, None, [0, *CYCLE], [0] * 7),
        (3, None, [0, *CYCLE * 3], [0] * 7 + [1] * 6 + [2] * 6),
        (1, 0.1, [0, *CYCLE, 0.1], [0] * 8),
        (3, 0.1, [0, *CYCLE * 3, 0.1], [0] * 7 + [1] * 6 + [2] * 7),
        (2, -0.1, [0, *CYCLE, *CYCLE[:-1]], [0] * 7 + [1] * 5),
    ],
)
@pytest.mark.parametrize(
    "leading", [{}, {"pretreatment": [(1, 0.1), (-1, 0.1)], "equilibration_t": 0.5}]
)
def test_cv_waveform(
    n_cycles: int, E_end: float | None, levels: list[float], cycles: list[int], leading: Any
) -> None:
    cv = CV(0, 0.2, -0.1, scan_rate=1, E_step=0.1, n_cycles=n_cycles, E_end=E_end, **leading)
    data = run(cv).data
    assert data["E_set"] == pytest.approx(levels, abs=1e-7)
    assert data["cycle"].tolist() == cycles
    assert np.diff(data["t"]) == pytest.approx(0.1)


def test_cv_starting_at_a_vertex() -> None:
    data = run(CV(0, 0.2, 0, scan_rate=1, E_step=0.1, n_cycles=2)).data
    assert data["E_set"] == pytest.approx([0, 0.1, 0.2, 0.1, 0, 0.1, 0.2, 0.1, 0], abs=1e-7)


def test_cv_of_a_redox_couple() -> None:
    cv = CV(-0.2, 0.6, -0.2, scan_rate=0.1, n_cycles=2)
    data = run(cv, RedoxCouple(E0=0.2)).data
    first = data["cycle"] == 0
    E, I = data["E"][first], data["I"][first]
    peak = 0.4463 * 96485 * 1e-5 * np.sqrt(96485 * 0.1 * 1e-9 / (8.314 * 298.15))
    assert I.max() == pytest.approx(peak, rel=0.1)  # staircase peaks are slightly lower
    assert E[I.argmax()] - E[I.argmin()] == pytest.approx(0.06, abs=0.01)
    assert data["I"][~first].max() < I.max()  # depleted after the first cycle


# --- Common options -----------------------------------------------------------------


def test_pretreatment_and_equilibration() -> None:
    result = run(CA([(0.5, 0.1)], pretreatment=[(1.0, 2.0)], equilibration_t=3.0))
    assert result.data["t"][0] == pytest.approx(5.01)
    assert set(result.data["cycle"].tolist()) == {0}


@pytest.mark.parametrize("equilibration_t", [0.0, 1.0])
def test_pretreatment_is_potentiostatic_for_galvanostatic_recipes(equilibration_t: float) -> None:
    method = CP(
        [(1e-3, 0.1)],
        current_range=1,
        pretreatment=[(1.0, 2.0)],
        equilibration_t=equilibration_t,
    )
    data = run(method).data
    assert data["I_set"] == pytest.approx(1e-3)
    assert data["Q"][0] == pytest.approx(1e-3 * (2 + equilibration_t + 0.01))


def test_options_reach_the_device(info: DeviceInfo) -> None:
    cv = CV(0, 1, 0, 0.1, current_range=2, bandwidth=1, cell_off_at_end=False)
    payload = cv.to_payload(info)
    assert payload["common"]["current_range"] == 2
    assert payload["common"]["bandwidth"] == 1
    assert payload["common"]["cell_off_at_end"] is False
    assert payload["technique"] == "SEQUENCE"
    assert payload["meta"]["recipe"] == "CV"
    assert payload["meta"]["recipe_params"]["E_vertex1"] == 1
    assert "pretreatment" not in payload["meta"]["recipe_params"]


# --- Validation ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "message"),
    [
        (OCP(0), "t_run = 0"),
        (OCP(1, t_interval=1e-6), "t_interval = 1e-06 s is shorter"),
        (OCP(1, equilibration_t=1), "OCP does not support equilibration_t"),
        (CA([]), "at least one pair"),
        (CA([(0.1,)]), r"steps\[0\] = \(0.1,\) is not a pair"),  # type: ignore[list-item]
        (CA([(0.1, 0)]), r"steps\[0\] time = 0"),
        (CA([(0, 1), (6, 1)]), r"steps\[1\] potential = 6 V is outside -5.0 to 5.0 V"),
        (CA([(0, 1)], pretreatment=[(9, 1)]), "outside"),
        (CA([(0, 1)], pretreatment=[(0, -1)]), r"pretreatment\[0\] time"),
        (CA([(0, 1)], equilibration_t=-1), "equilibration_t"),
        (CA([(0, 1)] * 65), "65 segments"),
        (CP([(0, 1)]), "CP needs a fixed current_range"),
        (CP([(1, 1)], current_range=0), r"steps\[0\] current = 1 A exceeds"),
        (CP([(0, 1)], current_range=7), "current_range = 7"),
        (CP([(0, 1)], current_range=0, E_limits=(1, -1)), "E_limits"),
        (CP([(0, 1)], current_range=0, E_limits=5), "E_limits"),  # type: ignore[arg-type]
        (LSV(0, 6, 0.1), "E_end = 6 V"),
        (LSV(float("nan"), 1, 0.1), "E_begin = nan is not a finite number"),
        (LSV(1, 1, 0.1), "equal"),
        (LSV(0, 1, -0.1), "scan_rate = -0.1 is not a positive number"),
        (LSV(0, 1, 100), "increase E_step"),
        (CV(0, 1, 1, 0.1), "E_vertex1 and E_vertex2 are equal"),
        (CV(0, 1, 0, 0.1, n_cycles=0), "n_cycles = 0"),
        (CV(0, 1, 0, 0.1, n_cycles=1.5), "n_cycles = 1.5"),  # type: ignore[arg-type]
        (CV(0, 1, 0, 0.1, E_end=-9), "E_end = -9 V"),
        (CV(0, 1, 0, 0.1, bandwidth=9), "bandwidth"),
    ],
)
def test_invalid_parameters(info: DeviceInfo, method: Method, message: str) -> None:
    with pytest.raises(ParameterError, match=message):
        method.validate(info)


def test_cp_without_limits(info: DeviceInfo) -> None:
    sequence = CP([(0, 1)], current_range=0, E_limits=None).compile(info)
    assert "stop" not in sequence.params["items"][0]


# --- Registry and serialisation -----------------------------------------------------


@pytest.mark.parametrize(
    "method",
    [
        OCP(1),
        CA([(0.1, 1), (0.2, 2)], pretreatment=[(0, 1)]),
        CP([(1e-3, 1)], E_limits=(-1, 1), current_range=0, trigger={"pulse_out": True}),
        LSV(0, 1, np.float64(0.1)),
        CV(0, 1, -1, 0.1, n_cycles=3, E_end=0.5, equilibration_t=2, auto_range_min=1),
    ],
)
def test_round_trip_through_json(info: DeviceInfo, method: Recipe) -> None:
    data = method.to_dict()
    restored = Method.from_dict(json.loads(json.dumps(data)))
    assert type(restored) is type(method)
    assert restored.to_dict() == data
    assert restored.to_payload(info) == method.to_payload(info)


def test_saved_result_contains_the_recipe(tmp_path: Path) -> None:
    result = run(CV(0, 0.1, 0, 1, E_step=0.01))
    result.save(tmp_path / "cv")
    loaded = Result.load(tmp_path / "cv")
    assert isinstance(loaded.method, CV)
    assert loaded.method.E_vertex1 == 0.1
    assert loaded.data["cycle"].tolist() == result.data["cycle"].tolist()


@pytest.fixture
def clean_registry(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(base, "_registry", dict(base._registry))
    yield


def define(name: str, version: int = 1) -> type[Recipe]:
    @denstat.register_recipe(name, version=version)
    @dataclass
    class Pulse(denstat.Recipe):
        E: float
        n: int = 2

        def compile(self, info: DeviceInfo) -> Sequence:
            return self.build_sequence([hold(self.E, 0.01)] * self.n, initial=self.E)

    return Pulse


def test_custom_recipe(clean_registry: None) -> None:
    pulse = define("PULSE")
    assert denstat.recipes()["PULSE"] is pulse
    method: Any = pulse(0.5, n=3, equilibration_t=1)  # type: ignore[call-arg]
    result = run(method)
    assert result.data["I"] == pytest.approx([0.5e-3] * 3)
    assert Method.from_dict(method.to_dict()) == method


def test_registry_rules(clean_registry: None, caplog: pytest.LogCaptureFixture) -> None:
    assert set(denstat.recipes()) == {
        *("OCP", "CA", "CP", "LSV", "CV", "DPV", "SWV", "NPV", "CCD", "PAD")
    }
    saved = define("PULSE", version=2)(0.5).to_dict()  # type: ignore[call-arg]
    define("PULSE", version=3)  # defining the same class again is fine
    Method.from_dict(saved)
    assert "saved with version 2, now at 3" in caplog.text
    define("PULSE", version=1)
    with pytest.raises(ParameterError, match="only version 1 is available"):
        Method.from_dict(saved)
    with pytest.raises(ParameterError, match="'NONE' is not registered"):
        Method.from_dict({**saved, "recipe": "NONE"})
    with pytest.raises(ParameterError, match="invalid method description"):
        Method.from_dict({**saved, "recipe_version": 1, "params": {"x": 1}})
    with pytest.raises(ValueError, match="already registered by CV"):
        define("CV")


def test_only_dataclass_recipes_can_be_registered() -> None:
    class Plain(Recipe):
        pass

    with pytest.raises(TypeError, match="not a dataclass"):
        denstat.register_recipe("PLAIN")(Plain)


def test_failing_column_hook_keeps_the_data(
    clean_registry: None, caplog: pytest.LogCaptureFixture
) -> None:
    pulse = define("PULSE")

    def fail(self: Any, columns: Any) -> Any:
        raise RuntimeError("bug")

    pulse.derive_columns = fail  # type: ignore[method-assign]
    result = run(pulse(0.5))  # type: ignore[call-arg]
    assert len(result.data["t"]) == 2
    assert "derive_columns" in caplog.text
