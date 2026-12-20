"""Simulated firmware tested at byte level, and the cell models."""

import json
import math
import re
from pathlib import Path
from typing import Any

import pytest

from denstat.errors import ParameterError
from denstat.framing import FrameDecoder, Header, cobs_encode, crc16, pack_header
from denstat.protocol import ErrorCode, Message, MsgType, decode_message, encode_message
from denstat.sim import RC, CellModel, Randles, Resistor, SimConfig, SimDevice


def raw_frame(msg_type: int, seq: int, payload: bytes = b"") -> bytes:
    body = pack_header(Header(msg_type, seq)) + payload
    return cobs_encode(body + crc16(body).to_bytes(2, "little")) + b"\x00"


class Bench:
    """Talks to a SimDevice in raw frames, with a manual clock."""

    def __init__(self, **config: Any) -> None:
        config = {"noise_rel": 0.0, "noise_abs": 0.0, **config}
        self.now = 0.0
        self.sent: list[bytes] = []
        self.device = SimDevice(SimConfig(**config), self.sent.append, lambda: self.now)

    def raw(self, data: bytes) -> list[Message]:
        self.sent.clear()
        self.device.receive(data)
        messages = [decode_message(f) for f in FrameDecoder().feed(b"".join(self.sent))]
        return [m for m in messages if m is not None]

    def ask(self, msg_type: MsgType, payload: dict[str, Any] | None = None) -> Any:
        (reply,) = self.raw(encode_message(msg_type, 77, payload))
        assert reply.seq == 77
        return reply

    def cell(self, on: bool) -> None:
        assert self.ask(MsgType.CELL, {"on": on}).type == MsgType.ACK

    def manual(self, mode: str, value: float, current_range: Any = "auto") -> None:
        payload = {"mode": mode, "value": value, "current_range": current_range}
        reply = self.ask(MsgType.MANUAL_SET, {**payload, "bandwidth": "auto"})
        assert reply.type == MsgType.ACK

    def read(self) -> dict[str, Any]:
        reply = self.ask(MsgType.READ, {"n_avg": 1})
        assert reply.type == MsgType.READING
        return dict(reply.payload)


def test_info_matches_the_spec_example() -> None:
    spec = (Path(__file__).parents[1] / "SPEC.md").read_text(encoding="utf-8")
    match = re.search(r"### 4\.4 INFO\s+```json\n(.*?)```", spec, re.S)
    assert match is not None
    expected = json.loads(match[1])
    expected["serial"] = "SIM-0001"
    reply = Bench().ask(MsgType.GET_INFO)
    assert reply.type == MsgType.INFO
    assert reply.payload == expected


def test_ping_golden_bytes() -> None:
    bench = Bench()
    bench.device.receive(bytes.fromhex("04 01 03 01 01 03 b1 17 00"))
    assert bench.sent == [raw_frame(0x81, 1)]


def test_unknown_and_unimplemented_types() -> None:
    bench = Bench()
    for msg_type in (0x7F, 0x81, 0xE0):
        (reply,) = bench.raw(raw_frame(msg_type, 5))
        assert isinstance(reply.payload, dict)
        assert reply.payload["code"] == ErrorCode.UNKNOWN_TYPE
    assert bench.ask(MsgType.IO_GET).payload["code"] == ErrorCode.UNSUPPORTED


def test_corrupt_frame_is_dropped_and_bad_payload_rejected() -> None:
    bench = Bench()
    assert bench.raw(bytes.fromhex("04 01 03 01 01 03 b1 18 00")) == []
    (reply,) = bench.raw(raw_frame(0x10, 5, b"\xc1"))
    assert isinstance(reply.payload, dict)
    assert reply.payload["code"] == ErrorCode.BAD_FRAME


GOOD_SET = {"mode": "pot", "value": 0.1, "current_range": "auto", "bandwidth": "auto"}
BAD, OUT = ErrorCode.BAD_PARAM, ErrorCode.OUT_OF_RANGE


@pytest.mark.parametrize(
    ("msg_type", "payload", "code", "param"),
    [
        (MsgType.CELL, {}, BAD, "on"),
        (MsgType.CELL, {"on": 1}, BAD, "on"),
        (MsgType.READ, {"n_avg": 0}, BAD, "n_avg"),
        (MsgType.MANUAL_SET, {**GOOD_SET, "mode": "x"}, BAD, "mode"),
        (MsgType.MANUAL_SET, {**GOOD_SET, "value": math.nan}, BAD, "value"),
        (MsgType.MANUAL_SET, {**GOOD_SET, "value": "1"}, BAD, "value"),
        (MsgType.MANUAL_SET, {**GOOD_SET, "value": 5.1}, OUT, "value"),
        (MsgType.MANUAL_SET, {**GOOD_SET, "value": -math.inf}, OUT, "value"),
        (MsgType.MANUAL_SET, {**GOOD_SET, "current_range": 4}, OUT, "current_range"),
        (MsgType.MANUAL_SET, {**GOOD_SET, "bandwidth": 4}, OUT, "bandwidth"),
        (MsgType.MANUAL_SET, {**GOOD_SET, "mode": "gal"}, BAD, "current_range"),
        (MsgType.MANUAL_SET, {**GOOD_SET, "mode": "gal", "current_range": 1}, OUT, "value"),
    ],
)
def test_invalid_parameters(
    msg_type: MsgType, payload: dict[str, Any], code: ErrorCode, param: str
) -> None:
    reply = Bench().ask(msg_type, payload)
    assert reply.type == MsgType.NACK
    assert reply.payload == {"code": code, "msg": param}


def test_cell_off_reads_open_circuit() -> None:
    bench = Bench(cell=Resistor(1000))
    bench.manual("pot", 1.0)
    assert bench.read() == {"E": 0.0, "I": 0.0, "E_ce": 0.0, "current_range": 3, "flags": 0}
    bench.cell(True)
    assert bench.read()["I"] == pytest.approx(1e-3)
    bench.cell(False)
    assert bench.read()["I"] == 0.0


@pytest.mark.parametrize(
    ("variant", "E", "active", "I", "flags"),
    [
        ("HR", 1.0, 1, 1e-3, 0),
        ("HR", -0.1, 2, -1e-4, 0),  # cathodic current is negative
        ("HR", 0.01, 3, 1e-5, 0),
        ("LR", 5.0, 0, 1.25e-3, 1),  # 5 mA overloads the largest LR range
        ("WR", 0.1, 1, 1e-4, 0),
    ],
)
def test_auto_range(variant: str, E: float, active: int, I: float, flags: int) -> None:
    bench = Bench(variant=variant, cell=Resistor(1000))
    bench.manual("pot", E)
    bench.cell(True)
    reading = bench.read()
    assert (reading["current_range"], reading["flags"]) == (active, flags)
    assert reading["I"] == pytest.approx(I)


def test_fixed_range_overload() -> None:
    bench = Bench(cell=Resistor(1000))
    bench.manual("pot", -1.0, current_range=3)
    bench.cell(True)
    reading = bench.read()
    assert (reading["I"], reading["flags"]) == (-12.5e-6, 1)


def test_galvanostat_limits() -> None:
    bench = Bench(cell=Resistor(1000))
    bench.cell(True)
    bench.manual("gal", 2e-3, current_range=0)
    assert bench.read()["E"] == pytest.approx(2.0)
    bench.manual("gal", 6e-3, current_range=0)
    assert bench.read()["flags"] == 0b010  # outside ±5 V
    bench.manual("gal", -12.5e-3, current_range=0)
    reading = bench.read()
    assert reading["flags"] == 0b110  # compliance limit
    assert (reading["E"], reading["E_ce"]) == (-12.0, 12.0)
    assert reading["I"] == pytest.approx(-12e-3)


def test_cell_relaxes_with_the_clock() -> None:
    bench = Bench(cell=Randles(Rs=100, Rct=1e3, Cdl=1e-3))
    bench.manual("pot", 0.11)
    bench.cell(True)
    assert bench.read()["I"] == pytest.approx(0.11 / 100)
    for _ in range(5):  # the heartbeat must not expire
        bench.now += 2.0
        current = bench.read()["I"]
    assert current == pytest.approx(0.11 / 1100)


def test_noise_is_reproducible_and_averaged() -> None:
    def spread(n_avg: int) -> float:
        bench = Bench(cell=Resistor(1000), noise_abs=1e-6)
        values = [bench.ask(MsgType.READ, {"n_avg": n_avg}).payload["I"] for _ in range(400)]
        return math.sqrt(sum(v * v for v in values) / len(values))

    assert spread(1) == spread(1)
    assert spread(1) == pytest.approx(1e-6, rel=0.15)
    assert spread(100) == pytest.approx(1e-7, rel=0.15)


# --- Models -------------------------------------------------------------------------


def test_rc_matches_the_analytic_solution() -> None:
    e = math.exp(-1)
    assert RC(100, 1e-3).apply_potential(1.0, 0.1) == pytest.approx((0.01 * e, 1e-3 * (1 - e)))
    assert RC(100, 1e-3).apply_current(1e-3, 0.5) == pytest.approx((0.1 + 0.5, 0.5e-3))


def test_randles_matches_the_analytic_solution() -> None:
    E, charge = Randles(100, 1e3, 1e-3).apply_current(1e-3, 1.0)  # dt = Rct * Cdl
    assert charge == pytest.approx(1e-3)
    assert pytest.approx(0.1 + 1.0 * (1 - math.exp(-1))) == E


@pytest.mark.parametrize("make", [lambda: RC(100, 1e-3), lambda: Randles(100, 1e3, 1e-3)])
@pytest.mark.parametrize("method", ["apply_potential", "apply_current"])
def test_step_size_does_not_matter(make: Any, method: str) -> None:
    coarse: CellModel = make()
    fine: CellModel = make()
    charge = 0.0
    for _ in range(100):
        value, step_charge = getattr(fine, method)(1e-3, 0.001)
        charge += step_charge
    assert (value, charge) == pytest.approx(getattr(coarse, method)(1e-3, 0.1))


@pytest.mark.parametrize(
    "make",
    [
        lambda: Resistor(0),
        lambda: RC(1, -1),
        lambda: Randles(1, math.inf, 1),
        lambda: SimConfig(variant="XX"),
        lambda: SimConfig(noise_rel=-1),
        lambda: SimConfig(heartbeat_s=0),
    ],
)
def test_invalid_models_and_configs(make: Any) -> None:
    with pytest.raises(ParameterError):
        make()
