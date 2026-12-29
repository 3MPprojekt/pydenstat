"""Backup and restore of the signed calibration (SPEC §4.10)."""

import hashlib
from collections.abc import Iterator
from typing import Any

import msgpack
import pytest

import denstat
from denstat import CalibrationBlob, DeviceError, ErrorCode, ParameterError, ProtocolError
from denstat.protocol import MsgType
from denstat.sim import SimConfig, ed25519, make_calibration
from denstat.sim.calibration import TEST_KEY, TEST_PUBLIC_KEY
from test_sim_device import Bench


@pytest.fixture
def dev() -> Iterator[denstat.Device]:
    with denstat.connect(simulate=True) as device:
        yield device


# --- Ed25519 -------------------------------------------------------------------------


def test_ed25519_matches_rfc_8032_test_vector_1() -> None:
    secret = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
    public = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
    signature = bytes.fromhex(
        "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e3970"
        "1cf9b46bd25bf5f0595bbe24655141438e7a100b"
    )
    assert ed25519.public_key(secret) == public
    assert ed25519.sign(secret, b"") == signature
    assert ed25519.verify(public, b"", signature)


def test_ed25519_rejects_changes() -> None:
    signature = ed25519.sign(TEST_KEY, b"message")
    assert ed25519.verify(TEST_PUBLIC_KEY, b"message", signature)
    assert not ed25519.verify(TEST_PUBLIC_KEY, b"massage", signature)
    assert not ed25519.verify(TEST_PUBLIC_KEY, b"message", signature[:-1] + b"\x00")
    assert not ed25519.verify(TEST_PUBLIC_KEY, b"message", signature[:63])
    assert not ed25519.verify(b"\xff" * 32, b"message", signature)  # not a point
    big_s = signature[:32] + (2**255 - 1).to_bytes(32, "little")
    assert not ed25519.verify(TEST_PUBLIC_KEY, b"message", big_s)


# --- The blob ------------------------------------------------------------------------


def test_blob_fields() -> None:
    blob = make_calibration(date="2027-03-01", due=None, temp_c=None, counter=7)
    cal = CalibrationBlob.from_bytes(blob)
    assert (cal.serial, cal.hw_rev, cal.variant, cal.format) == ("SIM-0001", "A", "HR", 1)
    assert (cal.date, cal.due, cal.temp_c, cal.counter, cal.key_id) == (
        "2027-03-01",
        None,
        None,
        7,
        0x51,
    )
    assert cal.sha256 == hashlib.sha256(blob).hexdigest()
    assert cal.blob == blob


def _body(**changes: Any) -> dict[str, Any]:
    outer = msgpack.unpackb(make_calibration())
    body = msgpack.unpackb(outer["body"])
    body.update(changes)
    return {key: value for key, value in body.items() if value is not ...}


@pytest.mark.parametrize(
    "blob",
    [
        b"",
        b"\xc1",
        msgpack.packb([1, 2]),
        msgpack.packb({"body": b"x", "sig": bytes(64)}),
        msgpack.packb({"body": msgpack.packb(_body()), "sig": bytes(63)}),
        msgpack.packb({"body": msgpack.packb(_body(serial=...)), "sig": bytes(64)}),
        msgpack.packb({"body": msgpack.packb(_body(counter="1")), "sig": bytes(64)}),
        msgpack.packb({"body": msgpack.packb(_body(counter=True)), "sig": bytes(64)}),
        msgpack.packb({"body": msgpack.packb(_body(due=5)), "sig": bytes(64)}),
        msgpack.packb({"body": msgpack.packb(_body(temp_c="warm")), "sig": bytes(64)}),
        msgpack.packb({"body": msgpack.packb(_body(data=...)), "sig": bytes(64)}),
    ],
)
def test_invalid_blobs_are_refused(blob: bytes) -> None:
    with pytest.raises(ParameterError, match="not a calibration"):
        CalibrationBlob.from_bytes(blob)


# --- Driver and simulator ------------------------------------------------------------


def test_info_reports_backup_and_hash(dev: denstat.Device) -> None:
    assert "cal_backup" in dev.info.features
    assert dev.info.cal.sha256 == hashlib.sha256(make_calibration()).hexdigest()


def test_backup_and_restore(dev: denstat.Device) -> None:
    backup = dev.read_calibration()
    assert backup.blob == make_calibration()
    assert backup.sha256 == dev.info.cal.sha256

    cal = dev.write_calibration(make_calibration(date="2027-06-01", due="2028-06-01", counter=2))
    assert (cal.valid, cal.date, cal.due) == (True, "2027-06-01", "2028-06-01")
    assert dev.info.cal == cal
    assert dev.info.raw["cal"]["date"] == "2027-06-01"
    assert dev.read_calibration().counter == 2

    assert dev.write_calibration(backup) == dev.write_calibration(backup.blob)
    assert dev.info.cal.sha256 == backup.sha256


def test_backup_in_several_pieces(dev: denstat.Device, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("denstat.device.CHUNK_SIZE", 100)
    blob = make_calibration(data=bytes(range(256)) * 4)
    dev.write_calibration(blob)
    assert dev.read_calibration().blob == blob


@pytest.mark.parametrize(
    ("blob", "code", "msg"),
    [
        (make_calibration(serial="DS-000999"), ErrorCode.WRONG_DEVICE, "serial"),
        (make_calibration(hw_rev="B"), ErrorCode.WRONG_DEVICE, "hw_rev"),
        (make_calibration(variant="LR"), ErrorCode.WRONG_DEVICE, "variant"),
        (make_calibration(key=bytes(32)), ErrorCode.BAD_SIGNATURE, "not valid"),
        (make_calibration(key_id=1), ErrorCode.BAD_SIGNATURE, "unknown key"),
        (make_calibration(format=2), ErrorCode.UNSUPPORTED, "format"),
        (make_calibration(counter=2), ErrorCode.CAL_WITHDRAWN, "withdrawn"),
    ],
)
def test_refused_restore_keeps_the_calibration(blob: bytes, code: int, msg: str) -> None:
    with denstat.connect(simulate=SimConfig(cal_min_counter=3)) as dev:
        before = dev.info.cal
        with pytest.raises(DeviceError, match=msg) as info:
            dev.write_calibration(blob)
        assert info.value.code == code
        assert dev.info.cal == before
        assert dev.read_calibration().blob == make_calibration()


def test_garbage_is_refused_before_sending(dev: denstat.Device) -> None:
    with pytest.raises(ParameterError):
        dev.write_calibration(b"not a calibration")


def test_busy_while_the_cell_is_on_or_a_run_is_active() -> None:
    with denstat.connect(simulate=SimConfig(speed=1)) as dev:  # the run must not end early
        dev.cell(True)
        with pytest.raises(denstat.BusyError, match="cell is on"):
            dev.read_calibration()
        with pytest.raises(denstat.BusyError):
            dev.write_calibration(make_calibration())
        dev.cell(False)
        run = dev.start(denstat.OCP(t_run=60.0))
        with pytest.raises(denstat.BusyError, match="method"):
            dev.read_calibration()
        run.abort()


def test_device_without_calibration() -> None:
    with denstat.connect(simulate=SimConfig(calibration=False)) as dev:
        assert not dev.info.cal.valid
        assert dev.info.cal.sha256 is None
        with pytest.raises(DeviceError) as info:
            dev.read_calibration()
        assert info.value.code == ErrorCode.CAL_INVALID
        cal = dev.write_calibration(make_calibration())
        assert cal.valid
        assert dev.read_calibration().blob == make_calibration()


def test_unreadable_stored_calibration() -> None:
    with denstat.connect(simulate=SimConfig(calibration=b"garbage")) as dev:
        assert not dev.info.cal.valid
        with pytest.raises(ProtocolError, match="invalid calibration"):
            dev.read_calibration()


def test_config_checks_the_calibration_size() -> None:
    with pytest.raises(ParameterError, match="calibration"):
        SimConfig(calibration=bytes(3000))
    with pytest.raises(ParameterError, match="calibration"):
        SimConfig(calibration=b"")


# --- Byte level ----------------------------------------------------------------------


def _code(reply: Any) -> int:
    assert reply.type == MsgType.NACK
    return int(reply.payload["code"])


def test_read_in_pieces() -> None:
    bench, blob = Bench(), make_calibration()
    reply = bench.ask(MsgType.CAL_READ, {"offset": 100, "length": 50})
    assert reply.type == MsgType.CAL_DATA
    assert reply.payload == {
        "total": len(blob),
        "offset": 100,
        "data": blob[100:150],
        "sha256": hashlib.sha256(blob).digest(),
    }
    end = bench.ask(MsgType.CAL_READ, {"offset": len(blob), "length": 50})
    assert end.payload["data"] == b""
    large = bench.ask(MsgType.CAL_READ, {"offset": 0, "length": 100_000})
    assert large.payload["data"] == blob


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({"offset": 0}, ErrorCode.BAD_PARAM),
        ({"offset": -1, "length": 10}, ErrorCode.BAD_PARAM),
        ({"offset": True, "length": 10}, ErrorCode.BAD_PARAM),
        ({"offset": 0, "length": 0}, ErrorCode.BAD_PARAM),
        ({"offset": 10_000, "length": 10}, ErrorCode.OUT_OF_RANGE),
    ],
)
def test_read_parameters(payload: dict[str, Any], code: int) -> None:
    assert _code(Bench().ask(MsgType.CAL_READ, payload)) == code


def _begin(bench: Bench, blob: bytes) -> None:
    payload = {"size": len(blob), "sha256": hashlib.sha256(blob).digest()}
    assert bench.ask(MsgType.CAL_WRITE_BEGIN, payload).type == MsgType.ACK


def test_write_in_pieces() -> None:
    bench, blob = Bench(), make_calibration(counter=5)
    _begin(bench, blob)
    for offset in range(0, len(blob), 100):
        chunk = {"offset": offset, "data": blob[offset : offset + 100]}
        assert bench.ask(MsgType.CAL_WRITE_CHUNK, chunk).type == MsgType.ACK
    reply = bench.ask(MsgType.CAL_WRITE_END)
    assert reply.type == MsgType.ACK
    assert reply.payload["cal"]["sha256"] == hashlib.sha256(blob).hexdigest()
    assert bench.ask(MsgType.GET_INFO).payload["cal"] == reply.payload["cal"]
    assert _code(bench.ask(MsgType.CAL_WRITE_END)) == ErrorCode.BAD_STATE  # nothing open


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({"sha256": bytes(32)}, ErrorCode.BAD_PARAM),
        ({"size": 0, "sha256": bytes(32)}, ErrorCode.BAD_PARAM),
        ({"size": True, "sha256": bytes(32)}, ErrorCode.BAD_PARAM),
        ({"size": 10, "sha256": bytes(31)}, ErrorCode.BAD_PARAM),
        ({"size": 10, "sha256": "00" * 32}, ErrorCode.BAD_PARAM),
        ({"size": 2033, "sha256": bytes(32)}, ErrorCode.OUT_OF_RANGE),
    ],
)
def test_begin_parameters(payload: dict[str, Any], code: int) -> None:
    assert _code(Bench().ask(MsgType.CAL_WRITE_BEGIN, payload)) == code


def test_chunks_out_of_order_discard_the_write() -> None:
    bench, blob = Bench(), make_calibration()
    chunk = {"offset": 0, "data": blob}
    assert _code(bench.ask(MsgType.CAL_WRITE_CHUNK, chunk)) == ErrorCode.BAD_STATE  # no BEGIN

    _begin(bench, blob)
    assert _code(bench.ask(MsgType.CAL_WRITE_CHUNK, {"offset": 0})) == ErrorCode.BAD_PARAM
    big = {"offset": 0, "data": bytes(2049)}
    assert _code(bench.ask(MsgType.CAL_WRITE_CHUNK, big)) == ErrorCode.BAD_PARAM
    skip = {"offset": 10, "data": blob[10:20]}
    assert _code(bench.ask(MsgType.CAL_WRITE_CHUNK, skip)) == ErrorCode.BAD_STATE
    assert _code(bench.ask(MsgType.CAL_WRITE_CHUNK, chunk)) == ErrorCode.BAD_STATE  # discarded

    _begin(bench, blob[:10])
    assert _code(bench.ask(MsgType.CAL_WRITE_CHUNK, chunk)) == ErrorCode.OUT_OF_RANGE
    assert _code(bench.ask(MsgType.CAL_WRITE_END)) == ErrorCode.BAD_STATE


def test_end_checks_completeness_hash_and_format() -> None:
    bench, blob = Bench(), make_calibration()
    _begin(bench, blob)
    bench.ask(MsgType.CAL_WRITE_CHUNK, {"offset": 0, "data": blob[:10]})
    assert _code(bench.ask(MsgType.CAL_WRITE_END)) == ErrorCode.BAD_STATE

    wrong = {"size": len(blob), "sha256": bytes(32)}
    bench.ask(MsgType.CAL_WRITE_BEGIN, wrong)
    bench.ask(MsgType.CAL_WRITE_CHUNK, {"offset": 0, "data": blob})
    reply = bench.ask(MsgType.CAL_WRITE_END)
    assert _code(reply) == ErrorCode.BAD_PARAM
    assert "sha256" in reply.payload["msg"]

    for junk in (
        b"junk",
        msgpack.packb({"body": "text", "sig": b""}),
        msgpack.packb({"body": msgpack.packb([1]), "sig": b""}),
    ):
        _begin(bench, junk)
        bench.ask(MsgType.CAL_WRITE_CHUNK, {"offset": 0, "data": junk})
        reply = bench.ask(MsgType.CAL_WRITE_END)
        assert _code(reply) == ErrorCode.BAD_PARAM
        assert "not a calibration" in reply.payload["msg"]


def test_a_new_begin_discards_the_open_write() -> None:
    bench, blob = Bench(), make_calibration(counter=4)
    _begin(bench, make_calibration())
    bench.ask(MsgType.CAL_WRITE_CHUNK, {"offset": 0, "data": b"x" * 10})
    _begin(bench, blob)
    bench.ask(MsgType.CAL_WRITE_CHUNK, {"offset": 0, "data": blob})
    assert bench.ask(MsgType.CAL_WRITE_END).type == MsgType.ACK


def test_silence_and_disconnect_discard_the_write() -> None:
    bench, blob = Bench(), make_calibration()
    _begin(bench, blob)
    bench.now += 3.5  # longer than heartbeat_s
    chunk = {"offset": 0, "data": blob}
    assert _code(bench.ask(MsgType.CAL_WRITE_CHUNK, chunk)) == ErrorCode.BAD_STATE

    _begin(bench, blob)
    bench.device.disconnect()
    assert _code(bench.ask(MsgType.CAL_WRITE_CHUNK, chunk)) == ErrorCode.BAD_STATE
