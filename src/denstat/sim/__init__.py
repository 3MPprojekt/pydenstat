"""Simulated device speaking the real protocol (SPEC §7)."""

from denstat.sim.calibration import TEST_KEY_ID, make_calibration
from denstat.sim.device import SimConfig, SimDevice, SimTransport
from denstat.sim.firmware import TEST_FW_KEY_ID, make_firmware
from denstat.sim.loader import SimLoader
from denstat.sim.models import RC, CellModel, Randles, Resistor
from denstat.sim.redox import RedoxCouple
from denstat.sim.unit import SimUnit

__all__ = [
    "RC",
    "TEST_FW_KEY_ID",
    "TEST_KEY_ID",
    "CellModel",
    "Randles",
    "RedoxCouple",
    "Resistor",
    "SimConfig",
    "SimDevice",
    "SimLoader",
    "SimTransport",
    "SimUnit",
    "make_calibration",
    "make_firmware",
]
