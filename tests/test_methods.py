"""Validation, estimates and serialisation of methods, without running them."""

import json
import math
from typing import Any

import pytest

import denstat
from denstat import Method, ParameterError, Sequence
from denstat.info import DeviceInfo
from denstat.methods import check_params
from denstat.sequence import hold, loop, ocp, ramp, ramp_levels, sample, set_range, stop

PER_STEP = sample(per_step="end")


@pytest.fixture(scope="module")
def info() -> DeviceInfo:
    with denstat.connect(simulate=True) as dev:
        return dev.info


# --- Schema checker -----------------------------------------------------------------

SCHEMA: dict[str, Any] = {
    "E": {"type": "float|str", "unit": "V", "min": -5, "max": 5, "enum": ["ocp"]},
    "n": {"type": "int", "min": 1, "default": 3},
    "kind": {"type": "str", "enum": ["a", "b"], "required": False},
    "flag": {"type": "bool", "default": False},
    "points": {"type": "list", "required": False},
    "new": {"type": "tensor", "required": False},
}


def test_schema_accepts_and_completes() -> None:
    assert check_params({"E": 1}, SCHEMA) == {"E": 1, "n": 3, "flag": False}
    full = {"E": "ocp", "n": 1, "kind": "b", "flag": True, "points": [1], "new": object()}
    assert check_params(full, SCHEMA) == full


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({}, "'E' is missing"),
        ({"E": 0, "x": 1}, "unknown parameter 'x'"),
        ({"E": 5.1}, "E = 5.1 V is above 5 V"),
        ({"E": -6}, "below"),
        ({"E": math.nan}, "not finite"),
        ({"E": "max"}, "not one of"),
        ({"E": True}, "not of type float or str"),
        ({"E": 0, "n": 1.5}, "not of type int"),
        ({"E": 0, "n": 0}, "below"),
        ({"E": 0, "kind": "c"}, "not one of"),
        ({"E": 0, "flag": 1}, "not of type bool"),
    ],
)
def test_schema_rejects(params: dict[str, Any], message: str) -> None:
    with pytest.raises(ParameterError, match=message):
        check_params(params, SCHEMA)


def test_generic_method(info: DeviceInfo) -> None:
    eis = Method("EIS", {"E_dc": 0.1, "f_start": 1e4, "f_end": 1.0})
    assert eis.to_payload(info)["params"]["points_per_decade"] == 10
    with pytest.raises(ParameterError, match="amplitude"):
        Method("EIS", {**eis.params, "amplitude": 0.05}).validate(info)
    with pytest.raises(ParameterError, match="not supported by this device"):
        Method("GEIS").validate(info)


def test_technique_with_unknown_builtin_schema(info: DeviceInfo) -> None:
    raw = {**info.raw, "techniques": {"NEW": {"schema": "builtin/new/1"}}}
    with pytest.raises(ParameterError, match="newer driver"):
        Method("NEW").validate(DeviceInfo.from_dict(raw))


@pytest.mark.parametrize(
    "common",
    [
        {"current_range": 4},
        {"current_range": True},
        {"auto_range_min": -1},
        {"bandwidth": 4},
        {"cell_off_at_end": 1},
        {"trigger": {"other": True}},
        {"trigger": {"wait_in": 1}},
        {"mux_channel": 0},  # no multiplexer attached
    ],
)
def test_invalid_common_options(info: DeviceInfo, common: dict[str, Any]) -> None:
    with pytest.raises(ParameterError, match=next(iter(common)).split("_")[0]):
        Sequence([hold(0, 1)], **common).validate(info)


def test_mux_channel_is_checked_against_info(info: DeviceInfo) -> None:
    raw = {**info.raw, "io": {**info.raw["io"], "mux_channels": 8}}
    with_mux = DeviceInfo.from_dict(raw)
    Sequence([hold(0, 1)], mux_channel=7).validate(with_mux)
    with pytest.raises(ParameterError, match="mux_channel"):
        Sequence([hold(0, 1)], mux_channel=8).validate(with_mux)


# --- Builder ------------------------------------------------------------------------


def test_builder_produces_the_wire_format() -> None:
    seq = Sequence(
        mode="gal",
        columns=["t", "I", 12],
        items=[
            hold(1e-3, t=5, record=False, label="condition"),
            loop(0, [ramp(None, 0.8, rate=0.1, step=0.001, sample=PER_STEP)], label="cycles"),
            ocp(1, stop=[stop("E", ">", 0.5, "end")]),
            set_range(2),
        ],
    )
    assert seq.technique == "SEQUENCE"
    assert seq.params == {
        "mode": "gal",
        "columns": [0, 2, 12],
        "items": [
            {"seg": "hold", "value": 1e-3, "t": 5, "record": False, "label": "condition"},
            {
                "loop": 0,
                "label": "cycles",
                "items": [
                    {
                        "seg": "ramp",
                        "from": None,
                        "to": 0.8,
                        "rate": 0.1,
                        "step": 0.001,
                        "sample": {"per_step": "end"},
                    }
                ],
            },
            {
                "seg": "ocp",
                "t": 1,
                "stop": [{"if": "E", "op": ">", "value": 0.5, "action": "end"}],
            },
            {"seg": "set_range", "current_range": 2, "bandwidth": None},
        ],
    }


def test_builder_rejects_typos() -> None:
    with pytest.raises(TypeError, match="recrod"):
        hold(0, 1, recrod=False)
    with pytest.raises(ParameterError, match="unknown column"):
        Sequence([hold(0, 1)], columns=["U"])


def test_ramp_levels() -> None:
    assert ramp_levels(0, 1, 0.25, True) == [0, 0.25, 0.5, 0.75, 1]
    assert ramp_levels(1, 0, 0.4, False) == pytest.approx([0.6, 0.2, 0])
    assert len(ramp_levels(0, 0.3, 0.1, True)) == 4  # 0.3 / 0.1 is not exactly 3
    assert ramp_levels(0.5, 0.5, 0.1, False) == []


# --- Sequence validation ------------------------------------------------------------


def nested(depth: int) -> dict[str, Any]:
    return hold(0, 1) if depth == 0 else loop(1, [nested(depth - 1)])


RAMP = {"rate": 0.1, "step": 0.001}


@pytest.mark.parametrize(
    ("items", "message"),
    [
        ([], "at least one item"),
        ([{}], "neither a segment nor a loop"),
        ([{"seg": "hodl"}], "unknown segment kind"),
        ([{"seg": "set_io", "dout": [True]}], "not a list of 4 bools"),
        ([{"seg": "hold", "value": 0, "t": 1, "x": 1}], "unknown field 'x'"),
        ([{"seg": "hold", "t": 1}], "value is missing"),
        ([hold(5.1, 1)], r"items\[0\] \(hold\): value = 5.1 V is outside"),
        ([hold("1", 1)], "not a finite number"),  # type: ignore[arg-type]
        ([hold(0, 0)], "t = 0 must be positive"),
        ([hold(0, None)], "t = None"),
        ([hold(0, math.inf)], "not a finite number"),
        ([hold(0, 1, mode="x")], "mode"),
        ([hold(0, 1, record=1)], "record"),
        ([hold(0, 1, label=1)], "label"),
        ([hold(0, 1, mode="gal")], "fixed current_range"),
        ([set_range(1), hold(2e-3, 1, mode="gal")], "outside"),
        ([set_range(4)], "current_range"),
        ([set_range(bandwidth=4)], "bandwidth"),
        ([ramp(0, 6, **RAMP)], "to = 6.0 V"),
        ([ramp(-6, 0, **RAMP)], "from = -6.0 V"),
        ([ramp(0, 1, rate=0, step=0.1)], "rate"),
        ([ramp(0, 1, rate=1, step=-0.1)], "step"),
        ([ramp(0, 1, rate=11, step=0.001)], "11000 steps/s exceeds 10000"),
        ([hold(0, 1, sample={})], "either interval or per_step"),
        ([hold(0, 1, sample=sample(interval=5e-5))], "shorter than"),
        ([hold(0, 1, sample=sample(interval=1, avg=0.5))], "combined"),
        ([hold(0, 1, sample=PER_STEP)], "only possible for ramps"),
        ([ramp(0, 1, **RAMP, sample=sample(per_step="mid"))], "invalid sample"),
        ([ramp(0, 1, **RAMP, sample=sample(per_step="end", avg=1.1))], "above 1"),
        ([hold(0, 1, stop={})], "not a list"),
        ([hold(0, 1, stop=[{}])], "invalid stop condition"),
        ([hold(0, 1, stop=[stop("I", ">", 0)] * 5)], "more than 4"),
        ([hold(0, 1, stop=[stop("P", ">", 0)])], "invalid if"),
        ([hold(0, 1, stop=[stop("I", "=", 0)])], "invalid op"),
        ([hold(0, 1, stop=[stop("I", ">", 0, "halt")])], "invalid action"),
        ([hold(0, 1, stop=[stop("I", ">", math.nan)])], "finite"),
        ([hold(0, 1, stop=[stop("I", ">", 0, "end_loop")])], "outside a loop"),
        ([nested(5)], "deeper than 4"),
        ([loop(-1, [hold(0, 1)])], "not a count"),
        ([loop(1, [])], "at least one item"),
        ([{**loop(1, [hold(0, 1)]), "x": 1}], "unknown field in loop"),
        ([loop(0, [hold(0, 1, stop=[stop("I", ">", 0)])])], "endless loop"),
        # end_loop in an inner loop does not end the outer one
        (
            [loop(0, [loop(1, [hold(0, 1, stop=[stop("I", ">", 0, "end_loop")])])])],
            "endless loop",
        ),
        ([hold(0, 1)] * 65, "65 segments"),
        # the range only changes after the first iteration
        ([set_range(0), loop(2, [hold(0, 1, mode="gal"), set_range("auto")])], "fixed"),
    ],
)
def test_invalid_sequences(info: DeviceInfo, items: list[Any], message: str) -> None:
    with pytest.raises(ParameterError, match=message):
        Sequence(items).validate(info)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"mode": "x"}, "mode"),
        ({"columns": []}, "columns"),
        ({"columns": [1, 1]}, "columns"),
        ({"columns": [8]}, "column 8"),
        ({"columns": [99]}, "column 99"),
        ({"extra": 1}, "unknown parameter"),
    ],
)
def test_invalid_sequence_params(info: DeviceInfo, change: dict[str, Any], message: str) -> None:
    seq = Sequence([hold(0, 1)])
    seq.params.update(change)
    with pytest.raises(ParameterError, match=message):
        seq.validate(info)


def test_limits(info: DeviceInfo) -> None:
    Sequence([nested(4)]).validate(info)
    Sequence([hold(0.0, 1.0)] * 64).validate(info)
    long = [ramp(0.0, 1.0, **RAMP, label="x" * 40, sample=PER_STEP)] * 64
    with pytest.raises(ParameterError, match="accepts at most 4000"):
        Sequence(long).validate(info)


# --- Estimates ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("items", "duration", "points"),
    [
        ([hold(0, 2)], 2, 200),
        ([hold(0, 2, record=False), ocp(1, sample=sample(interval=0.1))], 3, 10),
        ([ramp(0, 1, rate=0.1, step=0.01, sample=PER_STEP)], 10.1, 101),
        ([ramp(0, 1, rate=0.1, step=0.01, sample=sample(interval=0.5))], 10.1, 20),
        ([ramp(0, 0.1, rate=1, step=0.01, sample=sample(per_step="all"))], 0.11, 1100),
        # first iteration: 0 -> 1 -> 0; from = null skips the repeated turning point
        (
            [
                hold(0, 1, record=False),
                loop(
                    3,
                    [
                        ramp(None, 1, rate=1, step=0.1, sample=PER_STEP),
                        ramp(None, 0, rate=1, step=0.1),
                    ],
                ),
            ],
            7,
            60,
        ),
        # the second iteration has to ramp, the first does not
        (
            [
                hold(1, 1, record=False),
                loop(
                    3, [ramp(None, 1, rate=1, step=0.1, sample=PER_STEP), hold(0, 1, record=False)]
                ),
            ],
            6,
            20,
        ),
        ([ramp(None, 1, rate=1, step=0.1)], None, None),  # start not known in advance
        ([hold(0, None, stop=[stop("I", ">", 0)])], None, None),
        ([loop(0, [hold(0, 1, stop=[stop("I", ">", 0, "end")])])], None, None),
        ([hold(0, 1, stop=[stop("I", ">", 0)])], 1, 100),  # upper bound
    ],
)
def test_estimate(
    info: DeviceInfo, items: list[Any], duration: float | None, points: int | None
) -> None:
    assert Sequence(items).estimate(info) == (
        None if duration is None else pytest.approx(duration),
        points,
    )


# --- Serialisation ------------------------------------------------------------------


def test_round_trip_through_json() -> None:
    seq = Sequence([hold(0.1, 1)], mode="gal", current_range=2, trigger={"pulse_out": True})
    restored = Method.from_dict(json.loads(json.dumps(seq.to_dict())))
    assert isinstance(restored, Sequence)
    assert restored.to_dict() == seq.to_dict()
    generic = Method("NEWTECH", {"a": 1}, bandwidth=2, auto_range_min=1)
    assert Method.from_dict(generic.to_dict()).to_dict() == generic.to_dict()


@pytest.mark.parametrize("data", [{}, {"technique": "X", "params": {}, "common": {"x": 1}}])
def test_invalid_description(data: dict[str, Any]) -> None:
    with pytest.raises(ParameterError, match="invalid method description"):
        Method.from_dict(data)
