"""Finding connected devices (SPEC §3, §6.1)."""

import logging
from dataclasses import dataclass

from serial.tools import list_ports

from denstat.errors import DenstatError

_log = logging.getLogger("denstat")

# [TBD-HW] Placeholders. This is the generic id of STM32 virtual serial ports, so other
# products may have it too; a device only counts as DenStat if it answers GET_INFO.
USB_VID = 0x0483
USB_PID = 0x5740
USB_PRODUCT = "DenStat"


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


def find_ports() -> list[str]:
    """Return the serial ports whose USB identity matches, without opening them."""
    return sorted(
        port.device
        for port in list_ports.comports()
        if (port.vid, port.pid) == (USB_VID, USB_PID)
        # Windows does not report the product string.
        and (port.product is None or port.product == USB_PRODUCT)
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
