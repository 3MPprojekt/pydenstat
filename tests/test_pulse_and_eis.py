"""Pulse techniques, CCD, PAD, EIS and techniques announced by the device."""

import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest

import denstat
from denstat import (
    CCD,
    DPV,
    EIS,
    NPV,
    PAD,
    SWV,
    Method,
    ParameterError,
    Recipe,
    Result,
    Sequence,
)
from denstat.info import DeviceInfo
from denstat.protocol import MsgType, encode_message
from denstat.sequence import hold, pulse_train, ramp, sample, square_train, stop
from denstat.sim import RC, Randles, RedoxCouple, Resistor, SimConfig
from test_device import Scripted

COLUMNS = ["t", "E", "I", "E_set", "I_fwd", "I_rev", "tag", "flags", "segment", "Q"]
F_RT = 96485.33212 / (8.314462618 * 298.15)


@pytest.fixture(scope="module")
def info() -> DeviceInfo:
    with denstat.connect(simulate=True) as dev:
        return dev.info


def run(method: Any, cell: Any = None, **config: Any) -> Result:
    if isinstance(method, list):
        method = Sequence(method, columns=COLUMNS)
    config = {"noise_rel": 0, "noise_abs": 0, **config}
    with denstat.connect(simulate=SimConfig(cell=cell or Resistor(1000), **config)) as dev:
        return dev.run_blocking(method)


# --- Trains -------------------------------------------------------------------------

PULSES: dict[str, Any] = {"pulse": 0.05, "t_pulse": 0.02, "t_period": 0.1}


def test_pulse_train_rows() -> None:
    data = run([pulse_train(0, 0.3, 0.1, **PULSES)]).data
    assert data["t"] == pytest.approx([0.1, 0.2, 0.3, 0.4])
    assert data["E_set"] == pytest.approx([0, 0.1, 0.2, 0.3])  # the base
    assert data["E"] == pytest.approx([0, 0.1, 0.2, 0.3])
    assert data["I_rev"] == pytest.approx(data["E"] / 1000)
    assert data["I_fwd"] == pytest.approx((data["E"] + 0.05) / 1000)
    assert data["I"] == pytest.approx(0.05e-3)
    assert data["Q"][0] == pytest.approx(0.02 * 0.05e-3)


def test_pulse_train_order_and_points() -> None:
    both = sample(points=["pulse_end", "base_end"])
    data = run([pulse_train(0.1, 0.2, 0.1, **PULSES, sample=both)]).data
    assert data["tag"].tolist() == [2, 1, 2, 1]  # base first, the pulse ends the period
    assert data["t"] == pytest.approx([0.08, 0.1, 0.18, 0.2])
    assert data["E_set"] == pytest.approx([0.1, 0.15, 0.2, 0.25])
    assert data["I"] == pytest.approx(data["E_set"] / 1000)
    assert np.isnan(data["I_fwd"]).all()
    data = run([pulse_train(0.1, 0.2, 0.1, **PULSES, sample=sample(points=["pulse_end"]))]).data
    assert data["tag"].tolist() == [1, 1]


def test_growing_pulses_on_a_constant_base() -> None:
    train = pulse_train(0.1, 0.1, 0, **PULSES, pulse_step=-0.1, n_pulses=3)
    data = run([train]).data
    assert data["E_set"] == pytest.approx([0.15, 0.05, -0.05])  # the pulse
    assert data["I_rev"] == pytest.approx(0.1e-3)
    assert data["I_fwd"] == pytest.approx(data["E"] / 1000)


def test_square_train() -> None:
    train = square_train(0, -0.2, 0.1, amplitude=-0.03, frequency=10)
    data = run([train]).data
    assert data["t"] == pytest.approx([0.1, 0.2, 0.3])
    assert data["E_set"] == pytest.approx([0, -0.1, -0.2], abs=1e-7)
    assert data["I_fwd"] == pytest.approx((data["E_set"] - 0.03) / 1000)
    assert data["I_rev"] == pytest.approx((data["E_set"] + 0.03) / 1000)
    points = sample(points=["pulse_end", "base_end"])
    assert run([{**train, "sample": points}]).data["tag"].tolist() == [1, 2] * 3


def test_both_samples_are_averaged_over_the_same_time() -> None:
    cell = RC(100, 1e-3)  # tau = 0.1 s
    train = pulse_train(0, 0, 0, pulse=1.0, t_pulse=0.1, t_period=0.3, n_pulses=2)
    data = run([{**train, "sample": sample(per_step="end", avg=0.5)}], cell).data

    def mean(I0: float, start: float) -> float:
        return I0 * 2 * (math.exp(-start / 0.1) - math.exp(-(start + 0.05) / 0.1))

    charged = 1 - math.exp(-1)
    assert data["I_fwd"][0] == pytest.approx(mean(0.01, 0.05))
    assert data["I_rev"][1] == pytest.approx(mean(-0.01 * charged, 0.15))


def test_train_sampling_is_independent_of_other_segments() -> None:
    items = [
        ramp(0, 0.1, rate=1, step=0.05, sample=sample(per_step="end")),
        pulse_train(0, 0.1, 0.1, **PULSES, sample=sample(points=["pulse_end"])),
        ramp(0, 0.1, rate=1, step=0.05),
        pulse_train(0, 0.1, 0.1, **PULSES),
        pulse_train(0, 0.1, 0.1, **PULSES, record=False),
    ]
    data = run(items).data
    assert data["segment"].tolist() == [0] * 3 + [1] * 2 + [2] * 3 + [3] * 2
    assert data["tag"].tolist() == [0] * 3 + [1] * 2 + [0] * 3 + [1] * 2


def test_stop_condition_during_a_train() -> None:
    train = pulse_train(0, 1, 0.1, **PULSES, stop=[stop("I", ">", 0.5e-3, "end")])
    result = run([train])
    assert len(result.data["t"]) == 5  # stopped in the pulse on 0.5 V
    assert result.events[-2].t == pytest.approx(0.582)


def test_train_estimate_and_continuation(info: DeviceInfo) -> None:
    items = [
        pulse_train(0, 0.3, 0.1, **PULSES),
        ramp(None, 0, rate=1, step=0.05, sample=sample(per_step="end")),
        square_train(0, 0.3, 0.1, amplitude=0.05, frequency=10),
        ramp(None, 0, rate=1, step=0.05),
    ]
    duration, points = Sequence(items).estimate(info)
    data = run(items).data
    assert len(data["t"]) == points == 4 + 7 + 4 + 5
    assert data["t"][-1] == pytest.approx(duration)


TRAIN = pulse_train(0, 0.3, 0.1, **PULSES)
SQUARE = square_train(0, 0.3, 0.1, amplitude=0.05, frequency=10)


@pytest.mark.parametrize(
    ("item", "message"),
    [
        ({**TRAIN, "pulse": 4.8}, "reaches 5.1 V, outside"),
        ({**TRAIN, "base_step": -0.1}, "base_step"),
        ({**TRAIN, "base_step": 0}, "positive n_pulses"),
        ({**TRAIN, "base_step": 0, "n_pulses": 2}, "differ"),
        ({**TRAIN, "n_pulses": 2}, "only allowed if base_step is 0"),
        ({**TRAIN, "t_pulse": 0.1}, "shorter than t_period"),
        ({**TRAIN, "t_pulse": 1e-5}, "shorter than 0.0001 s"),
        ({**TRAIN, "pulse_step": "x"}, "pulse_step"),
        ({**TRAIN, "sample": sample(interval=0.1)}, "per_step or points"),
        ({**TRAIN, "sample": sample(per_step="all")}, "invalid sample"),
        ({**TRAIN, "sample": sample(points=[])}, "invalid sample"),
        ({**TRAIN, "sample": sample(points=["middle"])}, "invalid sample"),
        ({**SQUARE, "amplitude": 4.9}, "outside"),
        ({**SQUARE, "frequency": 6000}, "half a cycle is shorter"),
        ({**SQUARE, "base_step": 0}, "base_step"),
        (hold(0, 1, sample=sample(points=["pulse_end"])), "either interval or per_step"),
    ],
)
def test_invalid_trains(info: DeviceInfo, item: Any, message: str) -> None:
    with pytest.raises(ParameterError, match=message):
        Sequence([item]).validate(info)


# --- Pulse recipes ------------------------------------------------------------------


def peak_potential(result: Result) -> float:
    return float(result.data["E"][np.abs(result.data["I"]).argmax()])


def exact_means(levels: list[tuple[float, float]], window: float) -> Any:
    """Mean current at the end of each level (E, duration) for a reversible couple.

    Exact solution for planar diffusion: every change of the surface concentration adds
    a Cottrell decay. Parameters as in ``RedoxCouple(E0=0.2)``.
    """
    E, durations = np.array(levels).T
    ends = np.cumsum(durations)
    oxidised = 1 / (1 + np.exp(-F_RT * (E - 0.2)))
    ages = ends[:, None] - (ends - durations)
    decay = 2 * (np.sqrt(np.maximum(ages, 0)) - np.sqrt(np.maximum(ages - window, 0))) / window
    return 96485 * 1e-5 * math.sqrt(1e-9 / math.pi) * decay @ np.diff(oxidised, prepend=0)


BASES = [-0.1 + 0.005 * k for k in range(121)]


def test_dpv_of_a_redox_couple() -> None:
    cell = RedoxCouple(E0=0.2, k0=1.0)
    result = run(DPV(-0.1, 0.5, 0.005, 0.05, t_pulse=0.05, scan_rate=0.01), cell)
    levels = [level for E in BASES for level in ((E, 0.45), (E + 0.05, 0.05))]
    exact = exact_means(levels, 0.01)
    net = exact[1::2] - exact[::2]
    assert result.data["I"] == pytest.approx(net, abs=0.02 * net.max())
    assert peak_potential(result) == pytest.approx(0.2 - 0.025, abs=0.003)  # E0 - E_pulse/2


def test_dpv_pulses_follow_the_scan_direction(info: DeviceInfo) -> None:
    data = run(DPV(0.3, 0, 0.1, 0.05, t_pulse=0.1, scan_rate=0.1)).data
    assert data["E"] == pytest.approx([0.3, 0.2, 0.1, 0], abs=1e-7)
    assert data["I"] == pytest.approx(-0.05e-3)


def test_swv_of_a_redox_couple() -> None:
    result = run(SWV(-0.1, 0.5, 0.005, 0.025, 25), RedoxCouple(E0=0.2, k0=1.0))
    levels = [level for E in BASES for level in ((E + 0.025, 0.02), (E - 0.025, 0.02))]
    exact = exact_means(levels, 0.004)
    peak = (exact[::2] - exact[1::2]).max()
    assert result.data["I"] == pytest.approx(exact[::2] - exact[1::2], abs=0.02 * peak)
    assert result.data["I_rev"] == pytest.approx(exact[1::2], abs=0.02 * peak)
    assert peak_potential(result) == pytest.approx(0.2, abs=0.003)
    at_peak = result.data["I"].argmax()
    assert result.data["I_fwd"][at_peak] > 0 > result.data["I_rev"][at_peak]


def test_npv_reaches_the_limiting_current() -> None:
    cell = RedoxCouple(E0=0.2, k0=1.0)
    result = run(NPV(-0.2, -0.1, 0.5, 0.02, t_pulse=0.05, t_period=2), cell)
    assert len(result.data["E"]) == 31
    assert result.data["E"][[0, -1]] == pytest.approx([-0.1, 0.5])
    cottrell = 96485 * 1e-5 * math.sqrt(1e-9 / (math.pi * 0.045))
    assert result.data["I_fwd"][-1] == pytest.approx(cottrell, rel=0.02)
    half_wave = np.interp(cottrell / 2, result.data["I_fwd"], result.data["E"])
    assert half_wave == pytest.approx(0.2, abs=0.01)


# --- CCD and PAD --------------------------------------------------------------------


def test_ccd() -> None:
    method = CCD(
        1e-3, 2e-3, E_max=1, E_min=0, n_cycles=2, t_rest=0.2, t_interval=0.01, current_range=0
    )
    result = run(method, RC(1, 1e-3))  # 1 V/s charging, 2 V/s discharging
    data = result.data
    assert result.reason == "completed"
    assert [e.kind for e in result.events].count("stop_condition") == 4
    labels = [e.data["label"] for e in result.events if e.kind == "segment_start"]
    assert labels == ["charge", "rest", "discharge", "rest"] * 2
    assert data["E"].max() == pytest.approx(1, abs=0.02)
    assert data["E"].min() == pytest.approx(0, abs=0.02)
    assert data["t"][-1] == pytest.approx(2 * (1 + 0.2 + 0.5 + 0.2), abs=0.05)
    assert sorted(set(data["cycle"].tolist())) == [0, 1]
    assert np.unique(data["I_set"]) == pytest.approx([-2e-3, 0, 1e-3])


def test_pad() -> None:
    method = PAD([(0.1, 0.4, True), (0.8, 0.2), (-0.3, 0.4, False)], n_repeats=3)
    data = run(method).data
    assert data["t"] == pytest.approx([0.4, 1.4, 2.4])
    assert data["I"] == pytest.approx(0.1e-3)
    assert data["cycle"].tolist() == [0, 1, 2]


def test_pad_averages_the_end_of_the_step() -> None:
    data = run(PAD([(1.0, 0.1, True)]), RC(100, 1e-3)).data
    assert data["I"] == pytest.approx([0.01 * 5 * (math.exp(-0.8) - math.exp(-1))])


GOOD_CCD: dict[str, Any] = {
    "I_charge": 1e-3,
    "I_discharge": 1e-3,
    "E_max": 1,
    "E_min": 0,
    "current_range": 0,
}


@pytest.mark.parametrize(
    ("method", "message"),
    [
        (DPV(0, 0, 0.01, 0.05, 0.05, 0.1), "equal"),
        (DPV(0, 1, 0.01, -0.05, 0.05, 0.1), "E_pulse = -0.05 is not a positive"),
        (DPV(0, 1, 0.01, 0.05, 0.1, 0.1), "shorter than E_step / scan_rate = 0.1 s"),
        (DPV(0, 1, 0.01, 0.05, 1e-6, 0.1), "t_pulse = 1e-06 s is shorter than"),
        (DPV(0, 5, 0.01, 0.05, 0.05, 0.1), "E_end with pulse = 5.05 V"),
        (SWV(0, 1, 0.01, 0.05, 1e4), "frequency = 10000.0 Hz is above 5000.0 Hz"),
        (SWV(0, 5, 0.01, 0.05, 10), "E_end with amplitude"),
        (NPV(0, 0, 1, 0.1, 0.05, 0.05), "t_period"),
        (NPV(9, 0, 1, 0.1, 0.05, 1), "E_base = 9 V"),
        (CCD(**{**GOOD_CCD, "I_discharge": -1e-3}), "I_discharge"),
        (CCD(**{**GOOD_CCD, "I_charge": 1}), "I_charge = 1 A exceeds"),
        (CCD(**{**GOOD_CCD, "E_min": 2}), "E_min must be below E_max"),
        (CCD(**{**GOOD_CCD, "current_range": "auto"}), "CCD needs a fixed current_range"),
        (CCD(**{**GOOD_CCD, "n_cycles": 0}), "n_cycles = 0 is not from 1 to 65535"),
        (CCD(**{**GOOD_CCD, "t_rest": -1}), "t_rest"),
        (PAD([]), "at least one pair"),
        (PAD(5), "steps must be a list"),  # type: ignore[arg-type]
        (PAD([(0, 1)]), "no step is marked"),
        (PAD([(0, 1, 1)]), r"steps\[0\] sample = 1 is not a bool"),
        (PAD([(0, 1, True)], n_repeats=70000), "n_repeats"),
    ],
)
def test_invalid_recipes(info: DeviceInfo, method: Recipe, message: str) -> None:
    with pytest.raises(ParameterError, match=message):
        method.validate(info)


# --- EIS ----------------------------------------------------------------------------


def spectrum(result: Result) -> Any:
    return result.data["Z_re"] + 1j * result.data["Z_im"]


def test_eis_of_a_randles_cell(info: DeviceInfo) -> None:
    method = EIS(0.1, 0.01, 1e5, 1, points_per_decade=5, t_equilibrate=0.1)
    result = run(method, Randles(100, 1e3, 1e-6))
    f = result.data["f"]
    assert f == pytest.approx(np.logspace(5, 0, 26))
    expected = 100 + 1e3 / (1 + 2j * np.pi * f * 1e-3)
    assert spectrum(result) == pytest.approx(expected)
    assert (result.data["Z_im"] < 0).all()  # capacitive
    assert result.data["Z_abs"] == pytest.approx(np.abs(expected))
    assert result.data["phase_deg"] == pytest.approx(np.degrees(np.angle(expected)))
    assert result.data["I_ac"] == pytest.approx(0.01 / np.abs(expected))
    assert result.data["I_dc"] == pytest.approx(0.1 / 1100, rel=1e-3)
    duration, points = method.estimate(info)
    assert (len(f), result.data["t"][-1]) == (points, pytest.approx(duration))
    starts = [e for e in result.events if e.kind == "eis_freq_start"]
    assert [e.data["f"] for e in starts] == f.tolist()


def test_eis_cycles_and_time() -> None:
    assert run(EIS(0, 0.01, 10, 10)).data["f"].tolist() == [10]
    data = run(EIS(0, 0.01, 1, 100, 1, min_cycles=2, min_t_per_point=0.5, t_equilibrate=3)).data
    assert data["n_cycles"].tolist() == [2, 5, 50]
    assert data["t"] == pytest.approx([5, 5.5, 6])


def test_eis_at_open_circuit() -> None:
    cell = RedoxCouple(E0=0.2)
    data = run(EIS("ocp", 0.005, 100, 10), cell).data
    assert data["E_dc"] == pytest.approx(0.2 + math.log(1e-6) / F_RT, abs=1e-4)
    assert data["I_dc"] == pytest.approx(0, abs=1e-10)


def test_eis_of_a_redox_couple() -> None:
    cell = RedoxCouple(E0=0.2, k0=1e-4, Rs=50, Cdl=1e-7)
    Z = spectrum(run(EIS(0.2, 0.005, 1e5, 0.1, t_equilibrate=100), cell))
    assert Z[0].real == pytest.approx(50, rel=0.2)
    # Charge-transfer resistance with both surface concentrations at half the total
    R_ct = 1 / (F_RT * 96485 * 1e-5 * 1e-4 * 0.5)
    assert Z[0].real + R_ct < Z[-1].real
    warburg = Z[-1] - Z[-5]
    assert math.degrees(math.atan2(warburg.imag, warburg.real)) == pytest.approx(-45, abs=1)


def test_eis_ranges_overload_and_noise() -> None:
    cell = RC(10, 1e-6)
    result = run(EIS(0, 0.03, 1e5, 10), cell)
    assert [e.kind for e in result.events].count("range_change") == 3
    result = run(EIS(0, 0.03, 1e5, 10, current_range=3), cell)
    flags = result.data["flags"]
    assert (flags[0], flags[-1]) == (denstat.PointFlag.CURRENT_OVERLOAD, 0)
    noisy = run(EIS(0, 0.01, 100, 1, 50), Resistor(100), noise_rel=1e-2)
    assert 1e-3 < np.std(noisy.data["Z_re"] / 100) < 1e-2  # averaged over 3 cycles


def test_eis_can_be_aborted() -> None:
    with denstat.connect(simulate=SimConfig(speed=1)) as dev:
        handle = dev.start(EIS(0, 0.01, 100, 0.01))
        for chunk in handle:
            if chunk.columns:
                break
        handle.abort()
        assert handle.result(timeout=2).reason == "aborted"
        assert not dev.status().cell_on


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"amplitude": 0.05}, "amplitude = 0.05 V is above 0.033 V"),
        ({"f_end": 1e6}, "f_end"),
        ({"E_dc": "max"}, "not one of"),
        ({"points_per_decade": 0}, "points_per_decade"),
    ],
)
def test_invalid_eis(info: DeviceInfo, change: dict[str, Any], message: str) -> None:
    valid = {"E_dc": 0.0, "amplitude": 0.01, "f_start": 1e3, "f_end": 1.0}
    with pytest.raises(ParameterError, match=message):
        EIS(**{**valid, **change}).validate(info)


def test_eis_rejects_recipe_options() -> None:
    for option in ({"pretreatment": [(0, 1)]}, {"equilibration_t": 1.0}):
        with pytest.raises(ParameterError, match="use t_equilibrate"):
            EIS(0, 0.01, 1e3, 1, **option)  # type: ignore[arg-type]


def test_lost_and_invalid_eis_points() -> None:
    def point(index: int, **change: Any) -> bytes:
        payload = {"index": index, "f": 10.0, "Z_re": 3.0, "Z_im": -4.0, "E_dc": 0, "I_dc": 0}
        payload |= {"E_ac": 0.01, "I_ac": 2e-3, "current_range": 1, "n_cycles": 3}
        return encode_message(
            MsgType.EIS_POINT, index, {**payload, "t": 1.0 + index, "flags": 0, **change}
        )

    transport = Scripted(lambda msg_type, seq: encode_message(MsgType.ACK, seq, {"method_id": 1}))
    done = encode_message(MsgType.DONE, 0, {"reason": "completed", "n_points": 5})
    with denstat.Device(transport) as dev:
        handle = dev.start(EIS(0, 0.01, 1e3, 1))
        transport.rx.put(point(0) + point(1, Z_re="x") + point(2) + point(4) + done)
        result = handle.result(timeout=2)
    assert result.data["t"].tolist() == [1, 3, 5]
    assert result.data["Z_abs"].tolist() == [5, 5, 5]
    gaps = [(e.data["first_block"], e.data["n_blocks"]) for e in result.events]
    assert gaps == [(1, 1), (3, 1)]


# --- Serialisation and generic techniques -------------------------------------------


@pytest.mark.parametrize(
    "method",
    [
        DPV(0, 1, 0.01, 0.05, 0.05, 0.1),
        SWV(0, 1, 0.01, 0.05, 10, equilibration_t=1),
        NPV(0, 0, 1, 0.1, 0.05, 1),
        CCD(**GOOD_CCD),
        PAD([(0, 1, True), (1, 1)], n_repeats=4),
        EIS("ocp", 0.01, 1e3, 1, current_range=1),
    ],
)
def test_round_trip_through_json(info: DeviceInfo, method: Method) -> None:
    restored = Method.from_dict(json.loads(json.dumps(method.to_dict())))
    assert type(restored) is type(method)
    assert restored.to_dict() == method.to_dict()
    assert restored.to_payload(info) == method.to_payload(info)


def test_save_and_load_a_spectrum(tmp_path: Path) -> None:
    result = run(EIS(0, 0.01, 1e3, 1), Randles(100, 1e3, 1e-6), noise_rel=1e-3)
    result.save(tmp_path / "eis")
    header = (tmp_path / "eis.csv").read_text(encoding="utf-8").splitlines()[0]
    assert header.startswith("f [Hz],Z_re [Ω],Z_im [Ω],Z_abs [Ω],phase_deg [°],E_dc [V]")
    loaded = Result.load(tmp_path / "eis")
    assert loaded.method == result.method
    for name, values in result.data.items():
        np.testing.assert_array_equal(loaded.data[name], values)


SCHEMA = {
    "params": {
        "depth": {"type": "int", "min": 1, "max": 5},
        "gain": {"type": "float", "default": 2.0},
    }
}


def test_technique_unknown_to_the_driver() -> None:
    config = SimConfig(cell=Resistor(1000), extra_techniques={"NEWTECH": SCHEMA})
    with denstat.connect(simulate=config) as dev:
        method = Method("NEWTECH", {"depth": 3}, cell_off_at_end=False)
        assert method.to_payload(dev.info)["params"] == {"depth": 3, "gain": 2.0}
        assert method.estimate(dev.info) == (None, None)
        result = dev.run_blocking(method)
        assert (result.reason, list(result.data)) == ("completed", ["t", "E", "I"])
        assert len(result.data["t"]) == 10
        assert dev.status().cell_on
        with pytest.raises(ParameterError, match="depth = 9 is above 5"):
            dev.run_blocking(Method("NEWTECH", {"depth": 9}))


def test_extra_technique_with_other_output() -> None:
    config = SimConfig(extra_techniques={"GEIS": {**SCHEMA, "output": "eis_point"}})
    with (
        denstat.connect(simulate=config) as dev,
        pytest.raises(denstat.DeviceError, match="only output 'data'"),
    ):
        dev.run_blocking(Method("GEIS", {"depth": 1}))
