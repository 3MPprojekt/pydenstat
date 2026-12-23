"""Finding connected devices (SPEC §3, §6.1)."""

import logging
from dataclasses import dataclass

from serial.tools import list_ports

from denstat.errors import DenstatError

_log = logging.getLogger("denstat")

# Shared VID/PID pair for CDC-ACM devices (pid.codes / V-USB), so other products may have
# it too; a device only counts as DenStat if it answers GET_INFO (SPEC §3).
USB_VID = 0x16C0
USB_PID = 0x05E1
# Product strings start with this, e.g. "DenStat V1". The bootloader reports
# "DenStat V1 Loader"; it is skipped when looking for devices (SPEC §3, §4.11).
USB_PRODUCT_PREFIX = "DenStat"
USB_LOADER_SUFFIX = " Loader"


def _product_matches(product: str | None, loaders: bool) -> bool:
    # Windows does not report the product string.
    if product is None:
        return True
    return product.startswith(USB_PRODUCT_PREFIX) and product.endswith(USB_LOADER_SUFFIX) is loaders


@dataclass(frozen=True)
class DeviceDescriptor:
    """A device found by `list_devices`.

    Attributes
    ----------
    port : str
        Port to pass to `connect`.
    serial : str
        Serial number of the device.
    variant : str
        Hardware variant, e.g. ``"HR"``.
    """

    port: str
    serial: str
    variant: str


def find_ports(*, loaders: bool = False) -> list[str]:
    """Return the serial ports whose USB identity matches, without opening them.

    Parameters
    ----------
    loaders : bool, optional
        Find bootloaders instead of devices. Ports without a product string, as on
        Windows, are found either way.
    """
    return sorted(
        port.device
        for port in list_ports.comports()
        if (port.vid, port.pid) == (USB_VID, USB_PID) and _product_matches(port.product, loaders)
    )


def list_devices(*, timeout: float = 1.0) -> list[DeviceDescriptor]:
    """Find all connected devices that are not in use.

    Every matching port is opened briefly to identify the device. Ports that cannot be
    opened or do not answer are skipped with a logged warning.

    Parameters
    ----------
    timeout : float, optional
        Time in s to wait for the answer of each device.

    Returns
    -------
    list of DeviceDescriptor
        The devices, ordered by port.
    """
    from denstat.device import connect

    devices = []
    for port in find_ports():
        try:
            with connect(port, timeout=timeout) as dev:
                devices.append(DeviceDescriptor(port, dev.info.serial, dev.info.variant))
        except DenstatError as exc:
            _log.warning("skipped %s: %s", port, exc)
    return devices
