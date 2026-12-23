"""Firmware images, the bootloader and the firmware update (SPEC §4.11)."""

import hashlib
import logging
from datetime import datetime, timezone
from typing import Any

import pytest

import denstat
from denstat import DeviceError, ErrorCode, FirmwareImage, InLoaderError, ParameterError
from denstat.firmware import HEADER_SIZE, FirmwareHeader, hw_rev_bit, version_key
from denstat.loader import Loader, LoaderInfo
from denstat.protocol import MsgType
from denstat.sim import SimConfig, SimUnit, make_calibration, make_firmware
from denstat.sim.loader import CHUNK_SIZE, SimLoader
from test_sim_device import raw_frame


def config(**changes: Any) -> SimConfig:
    return SimConfig(unit=SimUnit(**changes))


def to_loader(cfg: SimConfig) -> Loader:
    with denstat.connect(simulate=cfg) as device:
        device.enter_loader()
    return denstat.connect_loader(simulate=cfg)


# --- Image ---------------------------------------------------------------------------


def test_image_header() -> None:
    data = make_firmware("1.12.3", security_counter=7, build=42, payload=b"abc", variant_mask=2)
    image = FirmwareImage.from_bytes(data)
    header = image.header
    assert (image.version, header.build, header.security_counter) == ("1.12.3", 42, 7)
    assert (header.model, header.hw_rev_mask, header.variant_mask) == (1, 1, 2)
    assert (header.min_cal_format, header.max_cal_format, header.payload_size) == (1, 1, 3)
    assert header.payload_sha256 == hashlib.sha256(b"abc").digest()
    assert header.build_time == datetime(2027, 1, 1, tzinfo=timezone.utc)
    assert header.key_id == 0x52 and len(header.signature) == 64
    assert image.payload == b"abc" and len(header.raw) == HEADER_SIZE
    assert header.raw[144:] == bytes(HEADER_SIZE - 144)
    assert header.signed.startswith(b"DENSTAT-FW-v1") and len(header.signed) == 13 + 80


def test_where_an_image_runs() -> None:
    header = FirmwareImage.from_bytes(make_firmware(variant_mask=0b101)).header
    assert header.mismatch("DenStat", "A", "HR") == ""
    assert header.mismatch("DenStat", "A", "WR") == ""
    assert "variant LR" in header.mismatch("DenStat", "A", "LR")
    assert "revision B" in header.mismatch("DenStat", "B", "HR")
    assert "revision AA" in header.mismatch("DenStat", "AA", "HR")
    assert "another model" in header.mismatch("Other", "A", "HR")
    assert "variant XX" in header.mismatch("DenStat", "A", "XX")
    assert (hw_rev_bit("A"), hw_rev_bit("C"), hw_rev_bit("a")) == (0, 2, -1)


def test_version_order() -> None:
    assert version_key("1.10.0") > version_key("1.9.2")
    assert version_key("0.2.0+5") == (0, 2, 0)
    assert version_key("1.x") == (1, 0)


@pytest.mark.parametrize(
    ("data", "match"),
    [
        (b"short", "header is 5 bytes"),
        (b"XXXX" + make_firmware()[4:], "not a firmware image"),
        (make_firmware()[:4] + b"\x02" + make_firmware()[5:], "header version 2"),
        (make_firmware()[:-1], "its header says"),
        (make_firmware()[:-1] + b"\x01", "damaged"),
        (make_firmware()[:68] + b"\xff" * 8 + make_firmware()[76:], "build time"),
    ],
)
def test_invalid_images(data: bytes, match: str) -> None:
    with pytest.raises(ParameterError, match=match):
        FirmwareImage.from_bytes(data)


# --- Update --------------------------------------------------------------------------


def test_update_and_anti_rollback() -> None:
    cfg = config()
    with denstat.connect(simulate=cfg) as device:
        assert "fw_update" in device.info.features
        assert device.info.fw_version == "0.1.0"
    with to_loader(cfg) as loader:
        info = loader.info
        assert (info.reason, info.app_valid, info.app_version, info.pending) == (
            "requested",
            True,
            "0.1.0",
            False,
        )
        assert (info.serial, info.chunk_size, info.min_version) == ("SIM-0001", CHUNK_SIZE, "0.1.0")
        steps: list[tuple[int, int]] = []
        image = make_firmware("0.2.0", security_counter=2, payload=bytes(5000))
        assert loader.install(image, lambda done, total: steps.append((done, total))) == "0.2.0"
        assert steps == [(0, 5000), (2048, 5000), (4096, 5000), (5000, 5000)]
        assert loader.info.pending and loader.info.app_version == "0.2.0"
        loader.boot()
        with pytest.raises(denstat.DenstatConnectionError):
            loader.refresh()
    assert cfg.unit is not None
    with denstat.connect(simulate=cfg) as device:
        assert device.info.fw_version == "0.2.0"
    assert (cfg.unit.security_counter, cfg.unit.min_version) == (2, "0.2.0")

    with to_loader(cfg) as loader:
        assert not loader.info.pending and loader.info.min_version == "0.2.0"
        with pytest.raises(DeviceError, match=r"at least 0\.2\.0") as refused:
            loader.install(make_firmware("0.1.9", security_counter=1))
        assert refused.value.code == ErrorCode.DOWNGRADE
        assert loader.refresh().app_valid  # refused before anything was erased
        assert loader.install(make_firmware("0.2.1", security_counter=2)) == "0.2.1"  # same counter
        loader.boot()


def test_the_calibration_survives_an_update() -> None:
    cfg = config()
    blob = make_calibration(date="2026-05-05", counter=4)
    with denstat.connect(simulate=cfg) as device:
        device.write_calibration(blob)
    with to_loader(cfg) as loader:
        loader.install(make_firmware())
        loader.boot()
    with denstat.connect(simulate=cfg) as device:
        assert device.read_calibration().blob == blob


def test_interrupted_update_is_recovered() -> None:
    cfg = config()
    image = FirmwareImage.from_bytes(make_firmware("0.3.0", payload=bytes(9000)))

    def unplug(done: int, total: int) -> None:
        if done > 4000:
            raise KeyboardInterrupt

    with to_loader(cfg) as loader, pytest.raises(KeyboardInterrupt):
        loader.install(image, unplug)
    with pytest.raises(InLoaderError, match="SIM-0001 waits in its bootloader") as stuck:
        denstat.connect(simulate=cfg)
    assert stuck.value.info["reason"] == "invalid"
    assert cfg.unit is not None
    cfg.unit.power_cycle()  # the bootloader does not start an invalid firmware
    with denstat.connect_loader(simulate=cfg) as loader:
        assert not loader.info.app_valid and loader.info.reason == "invalid"
        with pytest.raises(DeviceError) as nothing:
            loader.boot()
        assert nothing.value.code == ErrorCode.BAD_STATE
        loader.install(image)
        loader.boot()
    with denstat.connect(simulate=cfg) as device:
        assert device.info.fw_version == "0.3.0"


@pytest.mark.parametrize(
    ("image", "code", "msg"),
    [
        (make_firmware(key=bytes(32)), ErrorCode.BAD_SIGNATURE, "not valid"),
        (make_firmware(key_id=1), ErrorCode.BAD_SIGNATURE, "unknown key"),
        (make_firmware(min_cal_format=2, max_cal_format=3), ErrorCode.WRONG_DEVICE, "format 1"),
        (make_firmware(payload=bytes(88_000)), ErrorCode.OUT_OF_RANGE, "88064"),
    ],
)
def test_refused_images(image: bytes, code: int, msg: str) -> None:
    with to_loader(config()) as loader:
        loader.info = LoaderInfo.from_dict({**loader.info.raw, "max_image_size": 10**6})
        with pytest.raises(DeviceError, match=msg) as refused:
            loader.install(image)
        assert refused.value.code == code
        assert loader.refresh().app_valid


def test_host_checks_before_sending() -> None:
    with to_loader(config()) as loader:
        with pytest.raises(ParameterError, match="variant HR"):
            loader.install(make_firmware(variant_mask=0b110))
        with pytest.raises(ParameterError, match="at most 88064"):
            loader.install(make_firmware(payload=bytes(88_000)))
        with pytest.raises(ParameterError, match="not a firmware image"):
            loader.install(b"x" * 600)
        assert loader.check(FirmwareImage.from_bytes(make_firmware())) == ""


def test_enter_loader_needs_an_idle_device() -> None:
    with denstat.connect(simulate=config()) as device:
        device.cell(True)
        with pytest.raises(denstat.BusyError):
            device.enter_loader()
        device.cell(False)
        assert device.ping() > 0  # still connected


def test_loader_refuses_a_running_device() -> None:
    cfg = config()
    with denstat.connect(simulate=cfg) as _, pytest.raises(denstat.ProtocolError, match="runs its"):
        denstat.connect_loader(simulate=cfg)


def test_connect_loader_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ParameterError):
        denstat.connect_loader(timeout=0)
    with pytest.raises(ParameterError):
        denstat.connect_loader("COM9", simulate=True)
    monkeypatch.setattr("denstat.discovery.find_ports", lambda loaders=False: [])
    with pytest.raises(denstat.DenstatConnectionError, match="no DenStat bootloader"):
        denstat.connect_loader()


def test_no_restart_warning(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, "denstat")
    with denstat.connect(simulate=config()) as device:
        device.enter_loader()
    assert caplog.records == []


# --- Byte level ----------------------------------------------------------------------


class LoaderBench:
    def __init__(self) -> None:
        self.unit = SimUnit(in_loader=True)
        self.sent: list[bytes] = []
        self.resets = 0
        identity = {"model": "DenStat", "hw_rev": "A", "variant": "HR", "serial": "SIM-0001"}
        self.loader = SimLoader(self.unit, identity, self.sent.append, self._reset)

    def _reset(self) -> None:
        self.resets += 1

    def ask(self, msg_type: int, payload: dict[str, Any] | None = None) -> Any:
        from denstat.framing import FrameDecoder
        from denstat.protocol import decode_message, encode_message

        self.sent.clear()
        self.loader.receive(encode_message(MsgType(msg_type), 9, payload))
        (frame,) = FrameDecoder().feed(b"".join(self.sent))
        return decode_message(frame)


def code(reply: Any) -> int:
    assert reply.type == MsgType.NACK
    return int(reply.payload["code"])


def test_loader_bytes() -> None:
    bench = LoaderBench()
    assert bench.ask(MsgType.PING).type == MsgType.ACK
    assert code(bench.ask(MsgType.CELL, {"on": True})) == ErrorCode.UNKNOWN_TYPE
    bench.sent.clear()
    bench.loader.receive(raw_frame(MsgType.LDR_BEGIN, 3, b"\xc1"))
    assert b"".join(bench.sent)  # answered with BAD_FRAME
    assert code(bench.ask(MsgType.LDR_BEGIN, {"header": b"x"})) == ErrorCode.BAD_PARAM
    assert code(bench.ask(MsgType.LDR_BEGIN, {"header": bytes(512)})) == ErrorCode.BAD_PARAM
    assert code(bench.ask(MsgType.LDR_CHUNK, {"offset": 0, "data": b"x"})) == ErrorCode.BAD_STATE
    assert code(bench.ask(MsgType.LDR_END)) == ErrorCode.BAD_STATE

    image = FirmwareImage.from_bytes(make_firmware(payload=bytes(3000)))
    assert bench.ask(MsgType.LDR_BEGIN, {"header": image.header.raw}).type == MsgType.ACK
    assert not bench.unit.app_valid  # erased
    big = {"offset": 0, "data": bytes(CHUNK_SIZE + 1)}
    assert code(bench.ask(MsgType.LDR_CHUNK, big)) == ErrorCode.BAD_PARAM
    skip = {"offset": 5, "data": b"x"}
    assert code(bench.ask(MsgType.LDR_CHUNK, skip)) == ErrorCode.BAD_STATE  # install discarded
    assert code(bench.ask(MsgType.LDR_END)) == ErrorCode.BAD_STATE

    bench.ask(MsgType.LDR_BEGIN, {"header": image.header.raw})
    beyond = {"offset": 0, "data": bytes(3001)[:2048]}
    assert bench.ask(MsgType.LDR_CHUNK, beyond).type == MsgType.ACK
    over = {"offset": 2048, "data": bytes(1000)}
    assert code(bench.ask(MsgType.LDR_CHUNK, over)) == ErrorCode.OUT_OF_RANGE

    wrong = FirmwareHeader.from_bytes(image.header.raw)
    bench.ask(MsgType.LDR_BEGIN, {"header": wrong.raw})
    bench.ask(MsgType.LDR_CHUNK, {"offset": 0, "data": b"\x01" * 2048})
    bench.ask(MsgType.LDR_CHUNK, {"offset": 2048, "data": b"\x01" * 952})
    assert code(bench.ask(MsgType.LDR_END)) == ErrorCode.BAD_PARAM  # payload does not match

    assert code(bench.ask(MsgType.LDR_BOOT)) == ErrorCode.BAD_STATE
    bench.loader.disconnect()
    bench.ask(MsgType.LDR_BEGIN, {"header": image.header.raw})
    for offset in range(0, 3000, 2048):
        bench.ask(
            MsgType.LDR_CHUNK, {"offset": offset, "data": image.payload[offset : offset + 2048]}
        )
    assert bench.ask(MsgType.LDR_END).payload == {"version": "0.2.0"}
    assert bench.ask(MsgType.LDR_BOOT).type == MsgType.ACK
    assert bench.resets == 1 and not bench.unit.in_loader


@pytest.mark.parametrize(
    "change",
    [{"serial": 5}, {"app_valid": 1}, {"chunk_size": 0}, {"chunk_size": True}, {"reason": None}],
)
def test_invalid_loader_info(change: dict[str, Any]) -> None:
    raw = LoaderBench().loader.info()
    with pytest.raises(denstat.ProtocolError, match="LDR_INFO"):
        LoaderInfo.from_dict({**raw, **change})


def test_unit_power_cycle() -> None:
    unit = SimUnit()
    unit.power_cycle()
    assert not unit.in_loader
    unit.app_valid = False
    unit.power_cycle()
    assert unit.in_loader and unit.reason == "invalid"
