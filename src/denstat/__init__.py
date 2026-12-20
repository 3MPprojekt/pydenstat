"""Python driver for the DenStat isolated potentiostat/galvanostat."""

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

__version__ = "0.0.1"

__all__ = [
    "BusyError",
    "ConnectionError",
    "DenstatConnectionError",
    "DenstatError",
    "DenstatTimeoutError",
    "DeviceError",
    "ParameterError",
    "ProtocolError",
    "TimeoutError",
    "__version__",
]
