"""Simulated device speaking the real protocol (SPEC §7)."""

from denstat.sim.calibration import TEST_KEY_ID, make_calibration
from denstat.sim.device import SimConfig, SimDevice, SimTransport
from denstat.sim.models import RC, CellModel, Randles, Resistor
from denstat.sim.redox import RedoxCouple

__all__ = [
    "RC",
    "TEST_KEY_ID",
    "CellModel",
    "Randles",
    "RedoxCouple",
    "Resistor",
    "SimConfig",
    "SimDevice",
    "SimTransport",
    "make_calibration",
]
