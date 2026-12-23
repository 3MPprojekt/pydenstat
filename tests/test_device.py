"""Driver tests: against the simulator, and against scripted misbehaving devices."""

import logging
import queue
import threading
from collections.abc import Callable
from typing import Any

import pytest

import denstat
from denstat.framing import FrameDecoder, Header, cobs_encode, crc16, encode_frame, pack_header
from denstat.info import DeviceInfo
from denstat.protocol import MsgType, encode_message
from denstat.sequence import hold, set_range
from denstat.sim import Resistor, SimConfig, SimTransport
from denstat.transport import SerialTransport

QUIET = SimConfig(cell=Resistor(1000), noise_rel=0, noise_abs=0)


def sim_info() -> dict[str, Any]:
    with denstat.connect(simulate=True) as dev:
        return dict(dev.info.raw)


def ack(msg_type: int, seq: int) -> bytes:
    return encode_message(MsgType.ACK, seq)


class Scripted:
    """Transport that answers GET_INFO normally and everything else via `script`."""

    def __init__(
        self,
        script: Callable[[int, int], bytes] = ack,
        info: dict[str, Any] | None = None,
        mute: bool = False,
    ) -> None:
        self.script = script
        self.info = info or sim_info()
        self.mute = mute
        self.rx: queue.Queue[bytes | Exception] = queue.Queue()
        self.sent: list[int] = []
        self.closed = False
        self._decoder = FrameDecoder()

    def read(self) -> bytes:
        try:
            item = self.rx.get(timeout=0.01)
        except queue.Empty:
            return b""
        if isinstance(item, Exception):
            raise item
        return item

    def write(self, data: bytes) -> None:
        for frame in self._decoder.feed(data):
            self.sent.append(frame.header.type)
            if self.mute:
                continue
            if frame.header.type == MsgType.GET_INFO:
                self.rx.put(encode_message(MsgType.INFO, frame.header.seq, self.info))
            else:
                self.rx.put(self.script(frame.header.type, frame.header.seq))

    def close(self) -> None:
        self.closed = True


# --- Simulator ----------------------------------------------------------------------


IDLE = denstat.Control("pot", 0.0, "auto", "auto")


def test_control_after_a_run() -> None:
    sequence = denstat.Sequence([set_range(2, bandwidth=1), hold(0.25, 0.1)])
    with denstat.connect(simulate=QUIET) as dev:
        dev.run_blocking(sequence)
        status = dev.status()
        assert not status.cell_on
        assert status.control == denstat.Control("pot", 0.25, 2, 1)
        dev.run_blocking(denstat.OCP(0.1))
        assert dev.status().control == denstat.Control("pot", 0.25, "auto", "auto")


@pytest.mark.parametrize(
    "change",
    [{"mode": "ocp"}, {"value": None}, {"current_range": "x"}, {"bandwidth": True}],
)
def test_invalid_control(change: dict[str, Any]) -> None:
    control = {"mode": "pot", "value": 0.0, "current_range": "auto", "bandwidth": 0}
    status = {"state": "idle", "cell_on": False, "method_id": None, "t": 0.0}
    assert denstat.Status.from_dict({**status, "control": control}).control.bandwidth == 0
    with pytest.raises(denstat.ProtocolError, match="invalid STATUS"):
        denstat.Status.from_dict({**status, "control": {**control, **change}})
    with pytest.raises(denstat.ProtocolError, match="invalid STATUS"):
        denstat.Status.from_dict(status)


def test_end_to_end() -> None:
    with denstat.connect(simulate=QUIET) as dev:
        assert (dev.info.serial, dev.info.variant) == ("SIM-0001", "HR")
        assert dev.info.current_ranges == (12.5e-3, 1.25e-3, 125e-6, 12.5e-6)
        assert dev.info.sequence.max_method_bytes == 4000
        assert set(dev.info.techniques) == {"SEQUENCE", "EIS"}
        assert dev.status() == denstat.Status("idle", False, None, 0.0, IDLE)
        assert 0 < dev.ping() < 2
        dev.set_potential(0.5)
        dev.cell(True)
        assert dev.status().cell_on
        assert dev.status().control == denstat.Control("pot", 0.5, "auto", "auto")
        reading = dev.read(n_avg=4)
        assert pytest.approx((0.5, 0.5e-3)) == (reading.E, reading.I)
        assert (reading.current_range, reading.flags) == (1, denstat.PointFlag(0))
        dev.set_current(-1e-3, current_range=1, bandwidth=2)
        assert pytest.approx(-1.0) == dev.read().E
        assert dev.status().control == denstat.Control("gal", -1e-3, 1, 2)
        assert dev.temperatures() == pytest.approx([25] * 4, abs=1)
        assert dev.info.temps[0] == denstat.TempSensor("analog", 60.0)
        assert len(dev.info.temps) == 4
        assert (dev.info.cal.date, dev.info.cal.due) == ("2027-01-15", "2028-01-15")


def test_variants_and_extra_techniques() -> None:
    config = SimConfig(variant="LR", heartbeat_s=0.5, extra_techniques={"NEW": {"params": {}}})
    with denstat.connect(simulate=config) as dev:
        assert dev.info.current_ranges[0] == 1.25e-3
        assert dev.info.heartbeat_s == 0.5
        assert "NEW" in dev.info.techniques


def test_close_switches_the_cell_off() -> None:
    transport = SimTransport(QUIET)
    with pytest.raises(RuntimeError), denstat.Device(transport) as dev:
        dev.cell(True)
        assert transport.device.cell_on
        raise RuntimeError
    assert not transport.device.cell_on
    dev.close()  # closing twice is fine
    with pytest.raises(denstat.DenstatConnectionError, match="closed"):
        dev.ping()
    with pytest.raises(denstat.DenstatConnectionError):
        transport.write(b"\x00")
    with pytest.raises(denstat.DenstatConnectionError):
        transport.read()


@pytest.mark.parametrize(
    "call",
    [
        lambda d: d.set_potential(5.1),
        lambda d: d.set_potential(float("nan")),
        lambda d: d.set_potential(0, current_range=4),
        lambda d: d.set_potential(0, bandwidth=-1),
        lambda d: d.set_current(2e-3, current_range=1),
        lambda d: d.set_current(0, current_range="auto"),
        lambda d: d.set_current(0, current_range=True),
        lambda d: d.read(0),
        lambda d: d.read(1.5),
    ],
)
def test_parameters_are_checked_before_sending(call: Callable[[Any], None]) -> None:
    transport = Scripted()
    with denstat.Device(transport) as dev:
        with pytest.raises(denstat.ParameterError):
            call(dev)
        assert transport.sent == [MsgType.GET_INFO]


def test_nack_raises_device_error() -> None:
    with denstat.connect(simulate=True) as dev:
        with pytest.raises(denstat.DeviceError, match="n_avg") as excinfo:
            dev._request(MsgType.READ, MsgType.READING, {"n_avg": 0})
        assert excinfo.value.code == 3


def test_threads_share_a_device() -> None:
    errors: list[Exception] = []

    def work(dev: denstat.Device) -> None:
        try:
            for _ in range(50):
                dev.ping()
                assert dev.read().current_range == 3
                assert dev.status().state == "idle"
        except Exception as exc:
            errors.append(exc)

    with denstat.connect(simulate=QUIET) as dev:
        threads = [threading.Thread(target=work, args=(dev,)) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    assert errors == []


# --- Misbehaving devices ------------------------------------------------------------


def test_timeout_and_stale_reply() -> None:
    late: list[int] = []

    def script(msg_type: int, seq: int) -> bytes:
        if not late:
            late.append(seq)
            return b""
        # The late reply to the first request arrives just before the proper one.
        return encode_message(MsgType.NACK, late[0], {"code": 8}) + ack(msg_type, seq)

    with denstat.Device(Scripted(script), timeout=0.2) as dev:
        with pytest.raises(denstat.DenstatTimeoutError, match="PING"):
            dev.ping()
        dev.ping()


def test_unsolicited_message_with_matching_seq_is_no_reply() -> None:
    def script(msg_type: int, seq: int) -> bytes:
        event = encode_message(MsgType.EVENT, seq, {"t": 0.0, "kind": "cell_on"})
        malformed = encode_frame(MsgType.EVENT, seq, b"\xc1")
        vendor_like = encode_frame(0x7F, seq)
        return event + malformed + vendor_like + ack(msg_type, seq)

    with denstat.Device(Scripted(script)) as dev:
        dev.ping()


def test_busy_wrong_and_malformed_replies() -> None:
    def script(msg_type: int, seq: int) -> bytes:
        if msg_type == MsgType.PING:
            return encode_message(MsgType.NACK, seq, {"code": 5, "msg": ""})
        if msg_type == MsgType.READ:
            return encode_message(MsgType.READING, seq, {"E": 1.0})
        if msg_type == MsgType.GET_TEMPS:
            return encode_frame(MsgType.TEMPS, seq, b"\xc1")
        return ack(msg_type, seq)

    with denstat.Device(Scripted(script)) as dev:
        with pytest.raises(denstat.BusyError):
            dev.ping()
        with pytest.raises(denstat.ProtocolError, match="answered with ACK"):
            dev.status()
        with pytest.raises(denstat.ProtocolError, match="READING"):
            dev.read()
        with pytest.raises(denstat.ProtocolError, match="MessagePack"):
            dev.temperatures()


def test_incomplete_replies() -> None:
    def script(msg_type: int, seq: int) -> bytes:
        replies = {MsgType.GET_STATUS: MsgType.STATUS, MsgType.GET_TEMPS: MsgType.TEMPS}
        return encode_message(replies.get(MsgType(msg_type), MsgType.ACK), seq)

    with denstat.Device(Scripted(script)) as dev:
        with pytest.raises(denstat.ProtocolError, match="STATUS"):
            dev.status()
        with pytest.raises(denstat.ProtocolError, match="TEMPS"):
            dev.temperatures()


def test_connection_loss() -> None:
    transport = Scripted()
    dev = denstat.Device(transport)
    transport.mute = True
    timer = threading.Timer(0.05, transport.rx.put, [denstat.DenstatConnectionError("unplugged")])
    timer.start()
    for _ in range(2):  # the waiting request, and later ones
        with pytest.raises(denstat.DenstatConnectionError, match="unplugged"):
            dev.ping()
    dev.close()
    assert transport.closed


def test_foreign_protocol_version() -> None:
    transport = Scripted(mute=True)
    body = pack_header(Header(0x83, 1, ver=2))
    transport.rx.put(cobs_encode(body + crc16(body).to_bytes(2, "little")) + b"\x00")
    with pytest.raises(denstat.ProtocolError, match=r"version 2.*version 1"):
        denstat.Device(transport, timeout=0.2)
    assert transport.closed


def test_silent_device_is_closed() -> None:
    transport = Scripted(mute=True)
    with pytest.raises(denstat.DenstatTimeoutError, match="GET_INFO"):
        denstat.Device(transport, timeout=0.05)
    assert transport.closed


def test_device_log_and_calibration_warning(caplog: pytest.LogCaptureFixture) -> None:
    info = {**sim_info(), "cal": {"valid": False, "date": None, "temp_c": None}}
    log = encode_message(MsgType.LOG, 0, {"level": "warn", "msg": "fan failure"})
    with denstat.Device(Scripted(lambda t, s: log + ack(t, s), info)) as dev:
        dev.ping()
    assert "no valid calibration" in caplog.text
    record = next(r for r in caplog.records if "fan failure" in r.getMessage())
    assert (record.name, record.levelno) == ("denstat", logging.WARNING)


@pytest.mark.parametrize(
    "change",
    [
        {"serial": 5},
        {"cal": None},
        {"potential_range": [1.0]},
        {"heartbeat_s": True},
        {"columns": 3},
        {"temps": 4},
        {"temps": [{"name": "analog", "limit_c": None}]},
        {"features": "cal_backup"},
    ],
)
def test_invalid_info(change: dict[str, Any]) -> None:
    with pytest.raises(denstat.ProtocolError, match="invalid INFO"):
        DeviceInfo.from_dict({**sim_info(), **change})


@pytest.mark.parametrize(
    ("cal", "match"),
    [
        ({"valid": True, "sha256": "AB" * 32}, "invalid calibration"),
        ({"valid": True, "sha256": bytes(32)}, "invalid calibration"),
        ({"date": "2027-01-15"}, "lacks field 'valid'"),
    ],
)
def test_invalid_calibration_info(cal: dict[str, Any], match: str) -> None:
    with pytest.raises(denstat.ProtocolError, match=match):
        DeviceInfo.from_dict({**sim_info(), "cal": cal})


def test_features() -> None:
    assert DeviceInfo.from_dict({**sim_info(), "features": ["cal_backup", 3, "new"]}).features == (
        "cal_backup",
        "new",
    )
    info = sim_info()
    del info["features"]
    assert DeviceInfo.from_dict(info).features == ()


def test_info_fields() -> None:
    raw = sim_info()
    raw["columns"] = {"128": {"name": "P", "dtype": "float32", "unit": "Pa"}}
    raw["future_field"] = 1
    assert DeviceInfo.from_dict(raw).columns[128].name == "P"
    del raw["serial"]
    with pytest.raises(denstat.ProtocolError, match="lacks field 'serial'"):
        DeviceInfo.from_dict(raw)


# --- connect and serial transport ---------------------------------------------------


def test_connect_arguments() -> None:
    with pytest.raises(denstat.ParameterError):
        denstat.connect("COM1", simulate=True)
    with pytest.raises(denstat.ParameterError):
        denstat.connect(simulate=True, timeout=0)
    with pytest.raises(denstat.DenstatConnectionError, match="cannot open"):
        denstat.connect("no-such-port")


def test_serial_transport_loopback() -> None:
    transport = SerialTransport("loop://")
    transport.write(b"\x01\x02")
    assert transport.read() + transport.read() == b"\x01\x02"
    transport.close()
    with pytest.raises(denstat.DenstatConnectionError):
        transport.read()
    with pytest.raises(denstat.DenstatConnectionError):
        transport.write(b"\x01")
