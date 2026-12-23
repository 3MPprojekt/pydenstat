"""Exceptions raised by the driver (SPEC §6.5)."""

import builtins


class DenstatError(Exception):
    """Base class of all driver exceptions."""


class DenstatConnectionError(DenstatError, builtins.ConnectionError):
    """The device cannot be found or opened, or the connection was lost."""


class DenstatTimeoutError(DenstatError, builtins.TimeoutError):
    """The device did not reply in time."""


class ProtocolError(DenstatError):
    """A message violates the protocol."""


class UnknownColumnError(ProtocolError):
    """A DATA block contains a column id with no known dtype.

    Parameters
    ----------
    method_id, block_index : int
        Header fields of the undecodable block, for gap reporting.
    column_id : int
        The first unknown column id.
    """

    def __init__(self, method_id: int, block_index: int, column_id: int) -> None:
        super().__init__(method_id, block_index, column_id)
        self.method_id = method_id
        self.block_index = block_index
        self.column_id = column_id

    def __str__(self) -> str:
        """Return a readable description."""
        return (
            f"DATA block {self.block_index} of method {self.method_id} "
            f"contains unknown column id {self.column_id}"
        )


class DeviceError(DenstatError):
    """The device rejected a request with ``NACK``.

    Parameters
    ----------
    code : int
        Error code (SPEC §4.7).
    msg : str
        Message from the device.
    """

    def __init__(self, code: int, msg: str) -> None:
        super().__init__(code, msg)
        self.code = code
        self.msg = msg

    def __str__(self) -> str:
        """Return a readable description."""
        return f"device error {self.code}: {self.msg}"


class InLoaderError(DenstatError):
    """The device waits in its bootloader, e.g. after an interrupted firmware update.

    Connect with `connect_loader` and install a firmware image.

    Parameters
    ----------
    info : dict
        The ``LDR_INFO`` payload of the bootloader.
    """

    def __init__(self, info: dict[str, object]) -> None:
        super().__init__(info)
        self.info = info

    def __str__(self) -> str:
        """Return a readable description."""
        serial = self.info.get("serial") or "the device"
        return f"{serial} waits in its bootloader; install firmware to start it again"


class ParameterError(DenstatError):
    """A method or request parameter is invalid."""


class BusyError(DenstatError):
    """The operation is not possible while a method is running."""


# Short aliases (SPEC §6.5). They shadow builtins; driver code uses the long names.
ConnectionError = DenstatConnectionError
TimeoutError = DenstatTimeoutError
