"""Runs against the simulator, results and safety behaviour."""

import contextlib
import math
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest

import denstat
from denstat import Chunk, Device, Event, Result, Sequence
from denstat.framing import encode_frame
from denstat.protocol import MsgType, encode_data_block, encode_message
from denstat.sequence import hold, loop, ocp, ramp, sample, set_range, stop
from denstat.sim import RC, Randles, Resistor, SimConfig, SimDevice, SimTransport
from test_device import Scripted

ALL_COLUMNS = ["t", "E", "I", "E_set", "I_set", "E_ce", "current_range", "flags", "Q"]
ALL_COLUMNS += ["segment", "loop", "tag", "I_fwd", "I_rev"]
PER_STEP = sample(per_step="end")


def quiet(cell: Any = None, **options: Any) -> SimConfig:
    return SimConfig(cell=cell or Resistor(1000), noise_rel=0, noise_abs=0, **options)


def run(items: list[Any], config: SimConfig | None = None, **options: Any) -> Result:
    options.setdefault("columns", ALL_COLUMNS)
    with denstat.connect(simulate=config or quiet()) as dev:
        return dev.run_blocking(Sequence(items, **options))


def kinds(result: Result) -> list[str]:
    return [event.kind for event in result.events]


ENDLESS = Sequence([loop(0, [hold(0.5, 10, stop=[stop("I", ">", 1, "end")])])])


# --- Waveforms and sampling ---------------------------------------------------------


def test_hold() -> None:
    result = run([hold(0.5, 1.0, sample=sample(interval=0.1))])
    data = result.data
    assert result.reason == "completed"
    assert list(data) == ALL_COLUMNS
    assert data["t"] == pytest.approx(np.arange(1, 11) * 0.1)
    assert data["E"] == pytest.approx(0.5)
    assert data["I"] == pytest.approx(0.5e-3)
    assert data["E_set"] == pytest.approx(0.5)
    assert data["E_ce"] == pytest.approx(-0.5)
    assert np.isnan(data["I_set"]).all()
    assert data["Q"] == pytest.approx(data["t"] * 0.5e-3)
    assert kinds(result) == ["cell_on", "segment_start", "cell_off"]


def test_staircase_ramps() -> None:
    up = ramp(0, 0.5, rate=1, step=0.1, sample=PER_STEP)
    down = ramp(None, -0.25, rate=1, step=0.1)
    data = run([up, down]).data
    expected = [0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.4, 0.3, 0.2, 0.1, 0, -0.1, -0.2, -0.25]
    assert data["E_set"] == pytest.approx(expected, abs=1e-7)
    assert data["t"] == pytest.approx(np.arange(1, 15) * 0.1)
    assert data["segment"].tolist() == [0] * 6 + [1] * 8


def test_number_of_points_matches_the_estimate() -> None:
    seq = Sequence(
        [
            hold(0.1, 0.35, sample=sample(interval=0.1)),
            loop(3, [ramp(None, 0.5, rate=2, step=0.03, sample=PER_STEP), hold(0.2, 0.1)]),
            ramp(0, 0.1, rate=1, step=0.01, sample=sample(per_step="all")),
            ramp(0, 0.1, rate=1, step=0.01, sample=sample(interval=0.007)),
            ramp(0, 0.1, rate=1, step=0.01, sample=sample(per_step="start")),
        ]
    )
    with denstat.connect(simulate=quiet()) as dev:
        duration, points = seq.estimate(dev.info)
        result = dev.run_blocking(seq)
    assert len(result.data["t"]) == points
    assert result.data["t"][-1] <= duration
    assert (np.diff(result.data["t"]) > 0).all()


def test_averaging_window() -> None:
    cell = RC(100, 1e-3)  # tau = 0.1 s
    for per_step, t0 in (("start", 0.0), ("end", 0.05)):
        step = ramp(0.1, 0.1, rate=1, step=0.1, sample=sample(per_step=per_step, avg=0.5))
        data = run([step], quiet(cell)).data
        mean = 1e-3 * 0.1 / 0.05 * (math.exp(-t0 / 0.1) - math.exp(-(t0 + 0.05) / 0.1))
        assert data["I"] == pytest.approx([mean])


def test_result_does_not_depend_on_stop_conditions() -> None:
    cell = Randles(100, 1e3, 1e-4)
    never = [stop("I", ">", 1)]
    with_stop = run([ramp(0, 1, rate=1, step=0.05, sample=PER_STEP, stop=never)], quiet(cell))
    without = run([ramp(0, 1, rate=1, step=0.05, sample=PER_STEP)], quiet(cell))
    assert with_stop.data["I"] == pytest.approx(without.data["I"])
    assert with_stop.data["Q"] == pytest.approx(without.data["Q"])


def test_ocp_and_bumpless_continuation() -> None:
    cell = RC(100, 1e-3)
    charge = hold(1e-3, 0.5, mode="gal", record=False)  # charges to 0.5 V
    items = [
        charge,
        ocp(0.1, sample=sample(interval=0.05)),
        ramp(None, 0.8, rate=1, step=0.1, mode="pot"),
    ]
    data = run(items, quiet(cell), current_range=0).data
    first_ramp_point = int(np.argmax(data["segment"] == 2))
    assert data["E"][:2] == pytest.approx(0.5)
    assert data["I"][:2] == pytest.approx(0)
    assert np.isnan(data["E_set"][:2]).all()
    assert data["E_set"][first_ramp_point] == pytest.approx(0.6)


def test_galvanostatic_mode_and_set_range() -> None:
    data = run([set_range(1), hold(1e-3, 0.1, mode="gal"), set_range(2), hold(1e-4, 0.1)]).data
    assert data["I_set"][[0, -1]] == pytest.approx([1e-3, 1e-4])
    assert data["E"][[0, -1]] == pytest.approx([1.0, 0.1])
    assert data["current_range"][[0, -1]].tolist() == [1, 2]
    assert np.isnan(data["E_set"]).all()


def test_loops_and_labels() -> None:
    inner = loop(2, [hold(0.1, 0.01, label="pulse"), hold(0, 0.01)])
    result = run([loop(2, [inner, hold(0, 0.01)]), hold(0, 0.01)])
    assert result.data["segment"].tolist() == [0, 1, 0, 1, 2] * 2 + [3]
    assert result.data["loop"].tolist() == [0, 0, 1, 1, 0, 0, 0, 1, 1, 1, 0]
    iterations = [(e.data["loop"], e.data["iter"]) for e in result.events if e.kind == "loop_iter"]
    assert iterations == [(0, 0), (1, 0), (1, 1), (0, 1), (1, 0), (1, 1)]
    labels = [e.data.get("label") for e in result.events if e.kind == "segment_start"]
    assert labels[:2] == ["pulse", None]


# --- Stop conditions ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("condition", "t_expected"),
    [
        (stop("t_seg", ">=", 0.5), 0.5),
        (stop("E", ">", 0.3), 0.2),  # E = 0.1 + t
        (stop("E_ce", "<", -0.3), 0.2),
        (stop("Q", ">=", 0.4e-3), 0.4),
        (stop("Q_seg", ">=", 0.4e-3), 0.4),
        (stop("dEdt", ">", 0.5), 0.02),
        (stop("I", "<=", 1e-3), 0.01),
        (stop("dIdt", "<", 1), 0.02),
        (stop("din0", "<", 1), 0.01),
    ],
)
def test_stop_variables(condition: dict[str, Any], t_expected: float) -> None:
    item = hold(1e-3, None, mode="gal", stop=[condition], sample=sample(interval=0.1))
    result = run([item, hold(0, 0.1)], quiet(RC(100, 1e-3)), current_range=0)
    (event,) = (e for e in result.events if e.kind == "stop_condition")
    assert event.t == pytest.approx(t_expected, abs=0.0101)
    assert event.data == {"segment": 0, "condition": 0, "action": "next"}
    assert result.data["segment"][-1] == 1


@pytest.mark.parametrize(
    ("action", "segments", "reason"),
    [
        ("next", [1, 2] * 3 + [3], "completed"),
        ("end_loop", [3], "completed"),
        ("end", [], "completed"),
        ("abort", [], "error"),
    ],
)
def test_stop_actions(action: str, segments: list[int], reason: str) -> None:
    trigger = hold(0.5, 1, record=False, stop=[stop("I", ">", 0, action)])
    short = sample(interval=0.01)
    items = [loop(3, [trigger, hold(0, 0.01, sample=short), hold(0, 0.01)]), hold(0, 0.01)]
    result = run(items, cell_off_at_end=False)
    assert result.reason == reason
    assert result.data.get("segment", np.array([])).tolist() == segments
    assert ("cell_off" in kinds(result)) == (reason == "error")


def test_stopping_an_ocp_segment() -> None:
    result = run([ocp(None, stop=[stop("t_seg", ">", 0.1)]), hold(1, 0.01)])
    assert result.data["I"][-1] == pytest.approx(1e-3)


# --- Ranges and limits --------------------------------------------------------------


def test_auto_range_events_and_flags() -> None:
    result = run([ramp(0, 2, rate=1, step=0.1, sample=PER_STEP)])
    changes = [(e.data["from"], e.data["to"]) for e in result.events if e.kind == "range_change"]
    assert changes == [(3, 2), (2, 1), (1, 0)]
    flagged = np.flatnonzero(result.data["flags"] & denstat.PointFlag.RANGE_CHANGED)
    changed = np.flatnonzero(np.diff(result.data["current_range"].astype(int))) + 1
    assert flagged.tolist() == changed.tolist()


def test_auto_range_min() -> None:
    data = run([hold(0.001, 0.1)], auto_range_min=1).data
    assert set(data["current_range"].tolist()) == {1}


def test_overload_and_compliance_events() -> None:
    result = run([hold(1, 0.1)], current_range=3)
    assert kinds(result).count("overload") == 1
    assert (result.data["flags"] == denstat.PointFlag.CURRENT_OVERLOAD).all()
    assert result.data["I"] == pytest.approx(12.5e-6)
    result = run([hold(12.5e-3, 0.1)], mode="gal", current_range=0)
    assert kinds(result).count("compliance") == 1
    assert result.data["E"] == pytest.approx(12.0)


# --- Driver behaviour ---------------------------------------------------------------


def test_run_yields_everything_in_order() -> None:
    with denstat.connect(simulate=True) as dev:
        chunks = list(dev.run(Sequence([hold(0, 10)])))
        result = dev.last_result
    assert result is not None
    t = np.concatenate([c.columns["t"] for c in chunks if c.columns])
    assert t.tolist() == result.data["t"].tolist()
    assert len(t) == 1000
    assert [e for c in chunks for e in c.events] == result.events
    assert result.started_at <= result.finished_at


def test_invalid_method_is_not_sent() -> None:
    with denstat.connect(simulate=True) as dev:
        with pytest.raises(denstat.ParameterError):
            dev.run_blocking(Sequence([hold(9, 1)]))
        assert dev.status().state == "idle"


def test_status_busy_and_abort() -> None:
    with denstat.connect(simulate=quiet(speed=1)) as dev:
        handle = dev.start(ENDLESS)
        time.sleep(0.2)
        status = dev.status()
        assert (status.state, status.cell_on, status.method_id) == ("running", True, 1)
        assert 0.1 < status.t < 2
        for call in (
            lambda: dev.read(),
            lambda: dev.set_potential(0),
            lambda: dev.cell(True),
            lambda: dev.start(ENDLESS),
            lambda: dev._request(MsgType.METHOD_LOAD, MsgType.ACK, ENDLESS.to_payload(dev.info)),
            lambda: dev._request(MsgType.RUN, MsgType.ACK, {"method_id": 1}),
        ):
            with pytest.raises(denstat.BusyError):
                call()
        with pytest.raises(denstat.DenstatTimeoutError):
            handle.result(timeout=0.1)
        handle.abort()
        result = handle.result(timeout=2)
        assert (result.reason, handle.done) == ("aborted", True)
        assert len(result.data["t"]) > 5
        assert not dev.status().cell_on
        assert dev.run_blocking(Sequence([hold(0, 0.01)])).reason == "completed"
        dev.abort()  # without a run


def test_cell_off_aborts() -> None:
    with denstat.connect(simulate=quiet(speed=1)) as dev:
        handle = dev.start(ENDLESS)
        dev.cell(False)
        assert handle.result(timeout=2).reason == "aborted"


@pytest.mark.parametrize("speed", [0, 1])
def test_leaving_the_loop_aborts(speed: float) -> None:
    with denstat.connect(simulate=quiet(speed=speed)) as dev:
        for chunk in dev.run(ENDLESS):
            if chunk.columns:
                break
        assert dev.last_result is not None
        assert dev.last_result.reason == "aborted"
        assert not dev.status().cell_on


@pytest.mark.parametrize("exception", [KeyboardInterrupt, ValueError])
def test_exception_aborts_and_switches_off(exception: type[BaseException]) -> None:
    def progress(chunk: Chunk) -> None:
        if chunk.columns:
            raise exception

    with denstat.connect(simulate=quiet(speed=1)) as dev:
        with pytest.raises(exception):
            dev.run_blocking(ENDLESS, progress=progress)
        status = dev.status()
        assert (status.state, status.cell_on) == ("loaded", False)


def test_close_during_a_run() -> None:
    transport = SimTransport(quiet(speed=1))
    dev = Device(transport)
    handle = dev.start(ENDLESS)
    dev.close()
    assert handle.result(timeout=1).reason == "aborted"
    assert not transport.device.cell_on


def test_cell_stays_on_if_requested() -> None:
    with denstat.connect(simulate=quiet()) as dev:
        dev.run_blocking(Sequence([hold(0.5, 0.1)], cell_off_at_end=False))
        assert dev.status().cell_on
        assert pytest.approx(0.5e-3) == dev.read().I


def test_real_time_speed() -> None:
    with denstat.connect(simulate=quiet(speed=2)) as dev:
        start = time.monotonic()
        arrivals = [time.monotonic() - start for c in dev.run(Sequence([hold(0, 2)])) if c.columns]
    assert arrivals[-1] == pytest.approx(1.0, abs=0.3)
    assert len(arrivals) >= 3  # data arrives during the run, not only at the end


def test_simulator_validates_like_firmware() -> None:
    with denstat.connect(simulate=True) as dev:
        for payload, code in (
            ({"technique": "X", "params": {}}, 7),
            ({"technique": "SEQUENCE"}, 3),
            ({"technique": "SEQUENCE", "params": {"mode": "x"}}, 3),
        ):
            with pytest.raises(denstat.DeviceError) as excinfo:
                dev._request(MsgType.METHOD_LOAD, MsgType.ACK, payload)
            assert excinfo.value.code == code
        with pytest.raises(denstat.DeviceError) as excinfo:
            dev._request(MsgType.RUN, MsgType.ACK, {"method_id": 1})
        assert excinfo.value.code == 6


# --- Heartbeat and lost connections -------------------------------------------------


class MutedTransport(SimTransport):
    """Drops everything the host sends once `muted` is set, like a hung host."""

    muted = False

    def write(self, data: bytes) -> None:
        if not self.muted:
            super().write(data)


def wait_for(condition: Any, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.01)
    return bool(condition())


def test_heartbeat_keeps_run_and_manual_cell_alive() -> None:
    # A generous timeout: only the heartbeat thread must keep the link alive, and a
    # busy CI machine may pause it for a few tenths of a second.
    with denstat.connect(simulate=quiet(speed=1, heartbeat_s=0.6)) as dev:
        handle = dev.start(ENDLESS)
        time.sleep(1.5)  # the main thread sends nothing
        assert not handle.done
        handle.abort()
        handle.result(timeout=2)
        dev.cell(True)
        time.sleep(1.5)
        assert dev.status().cell_on


def test_silent_host_ends_the_run() -> None:
    transport = MutedTransport(quiet(speed=1, heartbeat_s=0.3))
    dev = Device(transport, timeout=0.5)
    handle = dev.start(ENDLESS)
    transport.muted = True
    assert handle.result(timeout=10).reason == "disconnected"
    assert not transport.device.cell_on
    transport.muted = False
    dev.close()


def test_silent_host_opens_a_manual_cell() -> None:
    transport = MutedTransport(quiet(heartbeat_s=0.3))
    dev = Device(transport, timeout=0.5)
    dev.cell(True)
    transport.muted = True
    assert transport.device.cell_on
    assert wait_for(lambda: not transport.device.cell_on)
    transport.muted = False
    dev.close()


def test_simulator_waits_for_a_slow_host() -> None:
    pending = [10**6]
    sent: list[bytes] = []
    sim = SimDevice(quiet(), sent.append, backlog=lambda: pending[0])
    seq = Sequence([hold(0, 100)])
    with denstat.connect(simulate=True) as dev:
        payload = seq.to_payload(dev.info)
    sim.receive(encode_message(MsgType.METHOD_LOAD, 1, payload))
    sim.receive(encode_message(MsgType.RUN, 2, {"method_id": 1}))
    time.sleep(0.1)
    assert len(sent) == 2  # only the two ACKs
    pending[0] = 0
    assert wait_for(lambda: sim._run is None)
    assert len(sent) > 40  # 10000 points in blocks of at most 256


def test_a_stalled_process_does_not_count_as_a_silent_host() -> None:
    now = [0.0]
    sent: list[bytes] = []
    sim = SimDevice(quiet(), sent.append, clock=lambda: now[0], backlog=lambda: 10**6)
    with denstat.connect(simulate=True) as dev:
        payload = Sequence([hold(0, 100)]).to_payload(dev.info)
    sim.receive(encode_message(MsgType.METHOD_LOAD, 1, payload))
    sim.receive(encode_message(MsgType.RUN, 2, {"method_id": 1}))
    time.sleep(0.05)  # the run waits for the host, checking the link
    now[0] += 10.0  # host and simulator were both frozen
    time.sleep(0.05)
    assert sim._run is not None
    for _ in range(4):  # now the host really is silent
        now[0] += 1.0
        time.sleep(0.05)
    assert wait_for(lambda: sim._run is None, timeout=10)
    assert b"disconnected" in sent[-1]


def test_a_crowded_out_host_can_still_answer() -> None:
    """A run that computes without a break must not take the host for silent."""
    now = [0.0]
    sent: list[bytes] = []
    sim = SimDevice(quiet(), sent.append, clock=lambda: now[0], backlog=lambda: 10**6)
    with denstat.connect(simulate=True) as dev:
        payload = Sequence([hold(0, 100)]).to_payload(dev.info)
    sim.receive(encode_message(MsgType.METHOD_LOAD, 1, payload))
    sim.receive(encode_message(MsgType.RUN, 2, {"method_id": 1}))
    for _ in range(4):
        now[0] += 1.0
        time.sleep(0.05)
    sim.receive(encode_message(MsgType.PING, 3))  # late, but the host is there
    time.sleep(1.5)  # longer than the run waits
    assert sim._run is not None
    sim.disconnect()


def test_unplugging_during_a_run_keeps_the_data() -> None:
    transport = SimTransport(quiet(speed=1))
    dev = Device(transport)
    handle = dev.start(ENDLESS)
    assert wait_for(lambda: handle._chunks)
    transport.close()
    # The device reports the abort just before the link goes down, or the link is lost first.
    with contextlib.suppress(denstat.DenstatConnectionError):
        assert handle.result(timeout=2).reason == "disconnected"
    assert dev.last_result is not None
    assert dev.last_result.reason == "disconnected"
    assert len(dev.last_result.data["t"]) > 0
    assert not transport.device.cell_on
    dev.close()


def test_unanswered_heartbeats_count_as_lost_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("denstat.device._MAX_HEARTBEAT_INTERVAL", 0.05)
    transport = Scripted(lambda msg_type, seq: encode_message(MsgType.ACK, seq, {"method_id": 1}))
    dev = Device(transport, timeout=0.1)
    handle = dev.start(Sequence([hold(0, 1)]))
    transport.mute = True
    with pytest.raises(denstat.DenstatConnectionError, match="does not respond"):
        handle.result(timeout=5)
    with pytest.raises(denstat.DenstatConnectionError):
        list(handle)
    dev.close()


# --- Lost and damaged data ----------------------------------------------------------


@pytest.fixture
def scripted() -> Iterator[tuple[Scripted, denstat.RunHandle]]:
    transport = Scripted(lambda msg_type, seq: encode_message(MsgType.ACK, seq, {"method_id": 1}))
    with Device(transport) as dev:
        yield transport, dev.start(Sequence([hold(0, 1)]))


def block(index: int, method_id: int = 1) -> bytes:
    payload = encode_data_block(method_id, index, {"t": [index, index + 0.5], "E": [0, 0]})
    return encode_frame(MsgType.DATA, index, payload)


def done(n_points: int) -> bytes:
    payload = {"method_id": 1, "reason": "completed", "n_points": n_points}
    return encode_message(MsgType.DONE, 0, payload)


def gaps(result: Result) -> list[dict[str, Any]]:
    return [e.data for e in result.events if e.kind == "data_gap"]


def test_complete_data_has_no_gap(scripted: Any) -> None:
    transport, handle = scripted
    transport.rx.put(block(0) + block(0, method_id=9) + block(1) + done(4))
    result = handle.result(timeout=2)
    assert result.data["t"].tolist() == [0, 0.5, 1, 1.5]
    assert gaps(result) == []


def test_lost_blocks_are_reported(scripted: Any) -> None:
    transport, handle = scripted
    transport.rx.put(block(0) + block(3) + done(8))
    assert gaps(handle.result(timeout=2)) == [{"first_block": 1, "n_blocks": 2}]


def test_lost_last_block_is_reported(scripted: Any) -> None:
    transport, handle = scripted
    transport.rx.put(block(0) + done(4))
    assert gaps(handle.result(timeout=2)) == [{"first_block": 1, "n_blocks": None}]


def test_unknown_column_is_one_gap(scripted: Any) -> None:
    transport, handle = scripted
    unknown = bytes.fromhex("01 00  01 00 00 00  01 00  01 c8 00")  # block 1, column 200
    transport.rx.put(block(0) + encode_frame(MsgType.DATA, 1, unknown) + block(2) + done(5))
    result = handle.result(timeout=2)
    assert gaps(result) == [{"first_block": 1, "n_blocks": 1}]
    assert result.events[0].t == 0.5
    assert result.data["t"].tolist() == [0, 0.5, 2, 2.5]


def test_malformed_block_is_one_gap(scripted: Any) -> None:
    transport, handle = scripted
    transport.rx.put(block(0) + encode_frame(MsgType.DATA, 1, b"\x01") + block(2) + done(6))
    assert gaps(handle.result(timeout=2)) == [{"first_block": 1, "n_blocks": 1}]


def test_unknown_and_invalid_events(scripted: Any) -> None:
    transport, handle = scripted
    future = encode_message(MsgType.EVENT, 0, {"t": 1.0, "kind": "future", "x": [1]})
    invalid = encode_message(MsgType.EVENT, 0, {"kind": "no time"})
    other = encode_message(MsgType.EIS_POINT, 0, {"index": 0})  # incomplete
    transport.rx.put(future + invalid + other + done(0))
    assert handle.result(timeout=2).events == [Event(1.0, "future", {"x": [1]})]


def test_rejected_start_is_stopped() -> None:
    def script(msg_type: int, seq: int) -> bytes:
        if msg_type == MsgType.RUN:
            return encode_message(MsgType.NACK, seq, {"code": 8, "msg": "fault"})
        return encode_message(MsgType.ACK, seq, {"method_id": 1})

    transport = Scripted(script)
    with Device(transport) as dev:
        with pytest.raises(denstat.DeviceError, match="fault"):
            dev.start(Sequence([hold(0, 1)]))
        assert transport.sent[-3:] == [MsgType.ABORT, MsgType.CELL, MsgType.GET_STATUS]


@pytest.mark.parametrize("failing", [{MsgType.ABORT}, {MsgType.ABORT, MsgType.CELL}])
def test_cell_off_is_sent_even_if_abort_fails(
    failing: set[MsgType], caplog: pytest.LogCaptureFixture
) -> None:
    def script(msg_type: int, seq: int) -> bytes:
        if msg_type in failing:
            return encode_message(MsgType.NACK, seq, {"code": 8, "msg": "fault"})
        return encode_message(MsgType.ACK, seq, {"method_id": 1}) + (
            block(0) if msg_type == MsgType.RUN else b""
        )

    def interrupt(chunk: Chunk) -> None:
        raise KeyboardInterrupt

    transport = Scripted(script)
    with Device(transport, timeout=0.2) as dev:
        with pytest.raises(KeyboardInterrupt):
            dev.run_blocking(Sequence([hold(0, 1)]), progress=interrupt)
        assert transport.sent[-2:] == [MsgType.ABORT, MsgType.CELL]
    assert "could not abort" in caplog.text
    assert "did not confirm" in caplog.text
    assert ("could not switch the cell off" in caplog.text) == (MsgType.CELL in failing)


def test_load_without_method_id() -> None:
    with Device(Scripted()) as dev, pytest.raises(denstat.ProtocolError, match="method_id"):
        dev.start(Sequence([hold(0, 1)]))


# --- Files --------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["cv", "cv.csv", "cv.json", "scan 0.1V"])
def test_save_and_load(tmp_path: Path, name: str) -> None:
    items = [ocp(0.05), ramp(0, 1, rate=1, step=0.01, sample=PER_STEP, label="µ-scan")]
    result = run(items, SimConfig(seed=1))
    result.save(tmp_path / name)
    base = name.removesuffix(".csv").removesuffix(".json")
    assert sorted(p.name for p in tmp_path.iterdir()) == [f"{base}.csv", f"{base}.json"]
    header = (tmp_path / f"{base}.csv").read_text(encoding="utf-8").splitlines()[0]
    assert header.startswith("t [s],E [V],I [A],")
    assert "current_range,flags" in header

    loaded = Result.load(tmp_path / name)
    assert list(loaded.data) == list(result.data)
    for column, values in result.data.items():
        assert loaded.data[column].dtype == values.dtype
        np.testing.assert_array_equal(loaded.data[column], values)  # exact, including NaN
    assert loaded.method.to_dict() == result.method.to_dict()
    assert (loaded.info, loaded.events, loaded.reason) == (result.info, result.events, "completed")
    assert (loaded.started_at, loaded.finished_at) == (result.started_at, result.finished_at)


def test_save_without_points(tmp_path: Path) -> None:
    result = run([hold(0, 1, record=False)])
    result.save(tmp_path / "empty")
    assert Result.load(tmp_path / "empty").data == {}


def test_load_invalid_files(tmp_path: Path) -> None:
    run([hold(0, 0.1)]).save(tmp_path / "x")
    json_path, csv_path = tmp_path / "x.json", tmp_path / "x.csv"
    good_json = json_path.read_text(encoding="utf-8")
    csv_path.write_text("t [s]\n1\n", encoding="utf-8")
    with pytest.raises(denstat.DenstatError, match="CSV columns"):
        Result.load(tmp_path / "x")
    json_path.write_text(good_json.replace("denstat-result/1", "other/2"), encoding="utf-8")
    with pytest.raises(denstat.DenstatError, match="unsupported file format"):
        Result.load(tmp_path / "x")
    json_path.write_text("{}", encoding="utf-8")
    with pytest.raises(denstat.DenstatError, match="not a valid result"):
        Result.load(tmp_path / "x")
    with pytest.raises(FileNotFoundError):
        Result.load(tmp_path / "missing")


def test_to_dataframe() -> None:
    frame = run([hold(0, 0.1)]).to_dataframe()
    assert list(frame.columns) == ALL_COLUMNS
    assert len(frame) == 10


def test_no_threads_are_left_behind() -> None:
    with denstat.connect(simulate=True) as dev:
        dev.run_blocking(Sequence([hold(0, 1)]))
    assert wait_for(lambda: not [t for t in threading.enumerate() if t.name.startswith("denstat")])
