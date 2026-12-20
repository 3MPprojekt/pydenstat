"""Basic checks with a real device. Connect nothing but a dummy cell.

Only small potentials of up to 0.1 V are applied.
"""

import os
from collections.abc import Iterator

import pytest

import denstat

PORT = os.environ.get("DENSTAT_PORT")

pytestmark = [
    pytest.mark.hardware,
    pytest.mark.skipif(not PORT, reason="DENSTAT_PORT is not set"),
]


@pytest.fixture(scope="module")
def dev() -> Iterator[denstat.Device]:
    with denstat.connect(PORT) as device:
        yield device


def test_identity_and_status(dev: denstat.Device) -> None:
    assert dev.info.model == "DenStat"
    assert dev.ping() < 0.5
    assert dev.status().cell_on is False
    assert all(0 < t < 70 for t in dev.temperatures())


def test_manual_control(dev: denstat.Device) -> None:
    dev.set_potential(0.1)
    dev.cell(True)
    assert pytest.approx(0.1, abs=0.01) == dev.read(n_avg=10).E
    dev.cell(False)
    assert not dev.status().cell_on


@pytest.mark.parametrize(
    "method",
    [
        denstat.OCP(1),
        denstat.CA([(0.1, 1)]),
        denstat.LSV(0, 0.1, 0.1),
        denstat.EIS(0, 0.01, 1e3, 10),
    ],
    ids=["OCP", "CA", "LSV", "EIS"],
)
def test_run(dev: denstat.Device, method: denstat.Method) -> None:
    result = dev.run_blocking(method)
    assert result.reason == "completed"
    assert len(next(iter(result.data.values()))) == method.estimate(dev.info)[1]
    assert not [e for e in result.events if e.kind == "data_gap"]
    assert not dev.status().cell_on


def test_abort(dev: denstat.Device) -> None:
    handle = dev.start(denstat.CA([(0.1, 60)]))
    handle.abort()
    assert handle.result(timeout=5).reason == "aborted"
    assert not dev.status().cell_on
