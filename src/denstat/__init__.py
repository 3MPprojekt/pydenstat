"""Python driver for the DenStat isolated potentiostat/galvanostat."""

from denstat import sim
from denstat.calibration import CalibrationBlob
from denstat.device import Device, connect
from denstat.discovery import DeviceDescriptor, list_devices
from denstat.eis import EIS
from denstat.errors import (
    BusyError,
    ConnectionError,
    DenstatConnectionError,
    DenstatError,
    DenstatTimeoutError,
    DeviceError,
    InLoaderError,
    ParameterError,
    ProtocolError,
    TimeoutError,
)
from denstat.firmware import FirmwareImage
from denstat.info import Calibration, Control, DeviceInfo, Reading, Status, TempSensor
from denstat.io import IO, IOState
from denstat.loader import Loader, LoaderInfo, connect_loader
from denstat.methods import Method
from denstat.protocol import ErrorCode, PointFlag
from denstat.recipes import (
    CA,
    CCD,
    CP,
    CV,
    DPV,
    LSV,
    NPV,
    OCP,
    PAD,
    SWV,
    Recipe,
    recipes,
    register_recipe,
)
from denstat.results import Chunk, Event, Result
from denstat.run import RunHandle
from denstat.sequence import Sequence
from denstat.sim import SimConfig

__version__ = "0.2.0"

__all__ = [
    "CA",
    "CCD",
    "CP",
    "CV",
    "DPV",
    "EIS",
    "IO",
    "LSV",
    "NPV",
    "OCP",
    "PAD",
    "SWV",
    "BusyError",
    "Calibration",
    "CalibrationBlob",
    "Chunk",
    "ConnectionError",
    "Control",
    "DenstatConnectionError",
    "DenstatError",
    "DenstatTimeoutError",
    "Device",
    "DeviceDescriptor",
    "DeviceError",
    "DeviceInfo",
    "ErrorCode",
    "Event",
    "FirmwareImage",
    "IOState",
    "InLoaderError",
    "Loader",
    "LoaderInfo",
    "Method",
    "ParameterError",
    "PointFlag",
    "ProtocolError",
    "Reading",
    "Recipe",
    "Result",
    "RunHandle",
    "Sequence",
    "SimConfig",
    "Status",
    "TempSensor",
    "TimeoutError",
    "__version__",
    "connect",
    "connect_loader",
    "list_devices",
    "recipes",
    "register_recipe",
    "sim",
]
