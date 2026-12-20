"""Python driver for the DenStat isolated potentiostat/galvanostat."""

from denstat import sim
from denstat.device import Device, connect
from denstat.errors import (
    BusyError,
    ConnectionError,
    DenstatConnectionError,
    DenstatError,
    DenstatTimeoutError,
    DeviceError,
    ParameterError,
    ProtocolError,
    TimeoutError,
)
from denstat.info import DeviceInfo, Reading, Status
from denstat.protocol import PointFlag
from denstat.sim import SimConfig

__version__ = "0.0.1"

__all__ = [
    "BusyError",
    "ConnectionError",
    "DenstatConnectionError",
    "DenstatError",
    "DenstatTimeoutError",
    "Device",
    "DeviceError",
    "DeviceInfo",
    "ParameterError",
    "PointFlag",
    "ProtocolError",
    "Reading",
    "SimConfig",
    "Status",
    "TimeoutError",
    "__version__",
    "connect",
    "sim",
]
