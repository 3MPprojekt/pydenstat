"""Auxiliary I/O, trigger, multiplexer and device discovery."""

import logging
import time
from types import SimpleNamespace
from typing import Any

import pytest

import denstat
from denstat import EIS, ParameterError, PointFlag, Sequence
from denstat.device import Device
from denstat.protocol import MsgType, encode_message
from denstat.sequence import hold, loop, ocp, ramp, sample, set_io, stop, wait_trigger
from denstat.sim import RC, Resistor, SimConfig, SimTransport
from test_device import Scripted, sim_info

COLUMNS = ["t", "E", "I", "flags", "segment"]
COARSE = sample(interval=0.1)


def connect(**config: Any) -> tuple[Device, Any]:
    """Return a device and its simulated I/O."""
    settings: dict[str, Any] = {"cell": Resistor(1000), "noise_rel": 0, "noise_abs": 0, **config}
    transport = SimTransport(SimConfig(**settings))
    return Device(transport), transport.device.io


def seq(*items: Any, **options: Any) -> Sequence:
    return Sequence(list(items), columns=COLUMNS, **options)


# --- Manual I/O ---------------------------------------------------------------------


def test_digital_and_analog_io() -> None:
    dev, _ = connect(io_loopback=True)
    with dev:
        assert dev.io.state() == denstat.IOState((False,) * 4, (False,) * 4, 0.0, False)
        dev.io.dout = [True, False, None, True]
        dev.io.dout = [None, True, None, False]
        dev.io.aout = 2.5
        assert dev.io.dout == dev.io.din == (True, True, False, False)
        assert (dev.io.aout, dev.io.trigger_in) == (2.5, False)
    dev, _ = connect()
    with dev:
        dev.io.dout = (True,) * 4
        assert dev.io.din == (False,) * 4


def test_io_without_hardware_support() -> None:
    info = sim_info()
    info["io"] = {**info["io"], "trigger": False}
    with Device(Scripted(info=info)) as dev:
        with pytest.raises(ParameterError, match="has no trigger"):
            dev.io.trigger_cfg(in_start=True)
        for method in (
            Sequence([wait_trigger()]),
            Sequence([set_io(trigger_pulse_s=0.1)]),
            EIS(0, 0.01, 10, 1, trigger={"wait_in": True}),
        ):
            with pytest.raises(ParameterError, match="has no trigger"):
                method.validate(dev.info)


def test_invalid_io_is_rejected_by_driver_and_device() -> None:
    dev, _ = connect(mux_channels=2)
    with dev:
        for name, value in (
            ("dout", [True]),
            ("dout", [1, 0, 0, 0]),
            ("dout", 5),
            ("aout", 5.1),
            ("aout", float("nan")),
            ("aout", "1"),
            ("aout", None),
        ):
            with pytest.raises(ParameterError, match=name):
                setattr(dev.io, name, value)
        for options in ({"out_pulse_s": 0}, {"in_edge": "up"}, {"in_start": 1}):
            with pytest.raises(ParameterError, match=next(iter(options))):
                dev.io.trigger_cfg(**options)  # type: ignore[arg-type]
        for channel in (2, -1, True, "0"):
            with pytest.raises(ParameterError, match="index from 0 to 1"):
                dev.io.mux_select(channel)  # type: ignore[arg-type]
        good = {"out_on_start": True, "out_pulse_s": 0.1, "in_start": False, "in_edge": "rising"}
        for msg_type, payload in (
            (MsgType.IO_SET, {"dout": [True]}),
            (MsgType.IO_SET, {"aout": 9}),
            (MsgType.TRIGGER_CFG, {**good, "in_start": None}),
            (MsgType.TRIGGER_CFG, {**good, "in_edge": "up"}),
            (MsgType.TRIGGER_CFG, {**good, "out_pulse_s": -1}),
            (MsgType.MUX_SELECT, {}),
            (MsgType.MUX_SELECT, {"channel": 2}),
        ):
            with pytest.raises(denstat.DeviceError) as excinfo:
                dev._request(msg_type, MsgType.ACK, payload)
            assert excinfo.value.code == 3


def test_malformed_io_state() -> None:
    transport = Scripted(lambda _, seq: encode_message(MsgType.IO_STATE, seq, {"dout": 1}))
    with Device(transport) as dev, pytest.raises(denstat.ProtocolError, match="IO_STATE"):
        dev.io.state()


# --- I/O in sequences ---------------------------------------------------------------


def test_set_io_segment() -> None:
    dev, io = connect()
    with dev:
        dev.io.aout = 1
        method = seq(
            set_io(dout=[True, None, None, None]),
            hold(0, 0.5, sample=COARSE),
            set_io(aout=3.0, trigger_pulse_s=0.02),
            hold(0, 0.5),
        )
        assert method.estimate(dev.info) == pytest.approx((1.0, 10))
        result = dev.run_blocking(method)
        assert result.data["segment"].tolist() == [1] * 5 + [3] * 5
        assert io.pulses == [(pytest.approx(0.5), 0.02)]
        assert dev.io.dout == (True, False, False, False)  # kept after the run
        assert dev.io.aout == 3.0


def test_digital_input_as_stop_condition() -> None:
    dev, _ = connect(io_loopback=True)
    high = [stop("din2", ">", 0.5, "end_loop")]
    with dev:
        result = dev.run_blocking(
            seq(
                loop(
                    0,
                    [
                        hold(0.1, 0.5, sample=COARSE, stop=high),
                        set_io(dout=[None, None, True, None]),
                    ],
                ),
                hold(0.2, 0.1),
            )
        )
    assert result.reason == "completed"
    assert result.data["t"][-1] == pytest.approx(0.6, abs=0.02)
    (event,) = [e for e in result.events if e.kind == "stop_condition"]
    assert event.data == {"segment": 0, "condition": 0, "action": "end_loop"}


def test_host_can_change_outputs_during_a_run() -> None:
    dev, _ = connect(io_loopback=True, speed=1)
    with dev:
        handle = dev.start(seq(hold(0, None, stop=[stop("din0", ">", 0.5, "end")])))
        with pytest.raises(denstat.BusyError):
            dev.io.trigger_cfg()
        dev.io.dout = [True, None, None, None]
        assert handle.result(timeout=2).reason == "completed"


# --- Trigger ------------------------------------------------------------------------


def triggers(result: denstat.Result) -> list[float]:
    return [round(e.t, 6) for e in result.events if e.kind == "trigger_in"]


def test_wait_trigger() -> None:
    dev, _ = connect(trigger_period=1.0)
    with dev:
        result = dev.run_blocking(
            seq(
                hold(0.3, 0.45, sample=COARSE),
                wait_trigger(),
                hold(0.5, 0.3),
                wait_trigger("falling"),
            )
        )
    data = result.data
    assert triggers(result) == [1.0, 2.001]
    waiting = data["segment"] == 1
    assert data["E"][waiting] == pytest.approx(0.3)  # holds the last value
    assert data["t"][waiting] == pytest.approx([0.55, 0.65, 0.75, 0.85, 0.95])
    # Flag bit 4 marks the first point after each rising edge.
    flagged = data["t"][(data["flags"] & PointFlag.TRIGGER_IN) != 0]
    assert flagged == pytest.approx([1.1, 2.0])


def test_wait_trigger_timeout_and_stop_condition() -> None:
    dev, _ = connect()
    with dev:
        method = seq(wait_trigger(timeout=0.3, sample=COARSE), hold(0.1, 0.1))
        assert method.estimate(dev.info) == pytest.approx((0.4, 4))
        result = dev.run_blocking(method)
        assert (triggers(result), len(result.data["t"])) == ([], 4)
        method = seq(wait_trigger(record=False, stop=[stop("t_seg", ">=", 0.2)]), hold(0, 0.1))
        assert method.estimate(dev.info) == (None, 10)
        result = dev.run_blocking(method)
        assert triggers(result) == []
        assert result.data["segment"].tolist() == [1] * 10


def test_wait_trigger_keeps_the_measured_value_after_ocp() -> None:
    dev, _ = connect(cell=RC(100, 1e-3), trigger_period=2)
    with dev:
        result = dev.run_blocking(
            seq(
                hold(0.5, 1, sample=COARSE),
                ocp(0.5),
                wait_trigger(),
                ramp(None, 0.6, rate=1, step=0.1),
            )
        )
    assert result.data["E"][-3] == pytest.approx(0.5, abs=1e-3)
    assert result.data["E"][-1] == pytest.approx(0.6)


def test_start_trigger_and_pulse() -> None:
    dev, io = connect(trigger_period=5)
    both = {"wait_in": True, "pulse_out": True}
    with dev:
        result = dev.run_blocking(seq(hold(0, 0.1), trigger=both))
        assert [e.kind for e in result.events][:2] == ["trigger_in", "cell_on"]
        assert triggers(result) == [0]
        assert result.data["t"][0] == pytest.approx(0.01)
        assert io.pulses == [(0, 1e-3)]
        # The same for every run
        dev.io.trigger_cfg(out_on_start=True, out_pulse_s=0.2, in_start=True, in_edge="falling")
        assert triggers(dev.run_blocking(EIS(0, 0.01, 10, 10))) == [0]
        assert io.pulses == [(0, 1e-3), (0, 0.2)]
        dev.io.trigger_cfg()
        assert triggers(dev.run_blocking(seq(hold(0, 0.1)))) == []


def test_abort_while_waiting_for_the_start_trigger() -> None:
    dev, _ = connect()  # no trigger will come
    with dev:
        handle = dev.start(seq(hold(0, 1), trigger={"wait_in": True}))
        time.sleep(0.1)
        status = dev.status()
        assert (status.state, status.t, status.cell_on) == ("running", 0, False)
        handle.abort()
        result = handle.result(timeout=2)
        assert (result.reason, result.data) == ("aborted", {})


def test_trigger_level() -> None:
    dev, io = connect(trigger_period=0.1)
    dev.close()
    levels = {0.0: False, 0.0995: False, 0.1: True, 0.1005: True, 0.1015: False, 0.2005: True}
    assert {t: io.level(t) for t in levels} == levels


@pytest.mark.parametrize(
    ("item", "message"),
    [
        (set_io(aout=6), r"items\[0\] \(set_io\): aout = 6 V is outside"),
        (set_io(trigger_pulse_s=0), "trigger_pulse_s = 0 is not a positive"),
        (wait_trigger("up"), "edge = 'up'"),
        (wait_trigger(timeout=-1), "timeout = -1.0 must not be negative"),
        ({"seg": "wait_trigger", "timeout": None}, "timeout"),
        (wait_trigger(sample=sample(per_step="end")), "only possible for ramps"),
        ({**wait_trigger(), "mode": "gal"}, "needs a fixed current_range"),
    ],
)
def test_invalid_io_segments(item: Any, message: str) -> None:
    dev, _ = connect()
    with dev, pytest.raises(ParameterError, match=message):
        Sequence([item]).validate(dev.info)


# --- Multiplexer --------------------------------------------------------------------


def test_multiplexer_channels_are_separate_cells() -> None:
    dev, _ = connect(mux_channels=3, cell=RC(100, 1e-3))
    with dev:
        assert dev.info.io.mux_channels == 3
        dev.run_blocking(seq(hold(1, 2), mux_channel=1))
        assert pytest.approx(1) == dev.read().E  # charged and still selected
        dev.io.mux_select(0)
        assert pytest.approx(0) == dev.read().E
        dev.io.mux_select(1)
        assert pytest.approx(1) == dev.read().E
        dev.io.mux_select(None)
        data = dev.run_blocking(seq(hold(1, 0.1))).data
        assert data["I"] == pytest.approx(0, abs=1e-11)
        with pytest.raises(ParameterError, match="index from 0 to 2"):
            dev.run_blocking(seq(hold(1, 2), mux_channel=3))


def test_no_multiplexer() -> None:
    dev, _ = connect()
    with dev:
        with pytest.raises(ParameterError, match="no multiplexer"):
            dev.io.mux_select(0)
        with pytest.raises(denstat.DeviceError) as excinfo:
            dev._request(MsgType.MUX_SELECT, MsgType.ACK, {"channel": 0})
        assert excinfo.value.code == 7


@pytest.mark.parametrize(
    "config", [{"mux_channels": -1}, {"trigger_period": 1e-3}, {"trigger_period": float("nan")}]
)
def test_invalid_sim_config(config: dict[str, Any]) -> None:
    with pytest.raises(ParameterError, match=next(iter(config))):
        SimConfig(**config)


# --- Discovery ----------------------------------------------------------------------


@pytest.fixture
def ports(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Replace the serial ports: name -> transport or exception, all with a matching id."""
    ports: dict[str, Any] = {}

    def comports() -> list[Any]:
        other = [
            SimpleNamespace(device="COM1", vid=None, pid=None, product=None),
            SimpleNamespace(device="COM2", vid=0x16C0, pid=0x05E1, product="Other product"),
            SimpleNamespace(device="COM3", vid=0x16C0, pid=0x05E1, product="DenStat V1 Loader"),
            SimpleNamespace(device="COM9", vid=0x0483, pid=0x5740, product="DenStat V1"),
        ]
        products = ("DenStat V1", None)
        return other + [
            SimpleNamespace(device=name, vid=0x16C0, pid=0x05E1, product=products[i % 2])
            for i, name in enumerate(ports)
        ]

    def open_port(name: str) -> Any:
        transport = ports[name]()
        if isinstance(transport, Exception):
            raise transport
        return transport

    monkeypatch.setattr("denstat.discovery.list_ports.comports", comports)
    monkeypatch.setattr("denstat.device.SerialTransport", open_port)
    return ports


def busy() -> Exception:
    return denstat.DenstatConnectionError("cannot open: access denied")


def test_list_devices(ports: dict[str, Any], caplog: pytest.LogCaptureFixture) -> None:
    assert denstat.list_devices() == []
    ports["COM7"] = lambda: SimTransport(SimConfig(variant="LR"))
    ports["COM4"] = lambda: SimTransport(SimConfig())
    ports["COM5"] = busy
    ports["COM6"] = lambda: Scripted(mute=True)
    with caplog.at_level(logging.WARNING, "denstat"):
        found = denstat.list_devices(timeout=0.05)
    assert found == [
        denstat.DeviceDescriptor("COM4", "SIM-0001", "HR"),
        denstat.DeviceDescriptor("COM7", "SIM-0001", "LR"),
    ]
    assert "skipped COM5: cannot open: access denied" in caplog.text
    assert "skipped COM6: no reply" in caplog.text


def test_connect_to_the_first_device(ports: dict[str, Any]) -> None:
    with pytest.raises(denstat.DenstatConnectionError, match=r"no DenStat found; pass port="):
        denstat.connect()
    ports["COM4"] = busy
    with pytest.raises(denstat.DenstatConnectionError, match="COM4: cannot open: access denied"):
        denstat.connect()
    ports["COM5"] = lambda: SimTransport(SimConfig(variant="WR"))
    with denstat.connect() as dev:
        assert dev.info.variant == "WR"
