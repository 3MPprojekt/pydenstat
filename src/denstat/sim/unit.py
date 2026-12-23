"""The simulated device itself, which outlives connections (SPEC §7)."""

from dataclasses import dataclass


@dataclass(eq=False)
class SimUnit:
    """What a simulated device keeps in its flash: firmware and calibration.

    Pass the same unit in every `SimConfig` to connect to the same device again, e.g.
    after `Device.enter_loader`. Without one, each connection gets a new device.

    Attributes
    ----------
    fw_version : str
        Version of the installed firmware.
    security_counter : int
        Anti-rollback counter; the bootloader refuses images with a lower one.
    min_version : str or None
        Version that raised `security_counter` last.
    app_valid : bool
        Whether a verified firmware is installed; false from the start of an update until
        its end.
    pending_counter : int or None
        Counter of a firmware installed but not started yet; it becomes
        `security_counter` when the firmware starts.
    in_loader : bool
        Whether the device runs its bootloader.
    reason : str
        Why it does (``LDR_INFO.reason``).
    calibration : bytes or None
        The stored calibration; taken from `SimConfig.calibration` at the first connection.
    """

    fw_version: str = "0.1.0"
    security_counter: int = 1
    min_version: str | None = "0.1.0"
    app_valid: bool = True
    pending_counter: int | None = None
    in_loader: bool = False
    reason: str = "requested"
    calibration: bytes | None = None
    calibrated: bool = False  # whether `calibration` has been set

    def power_cycle(self) -> None:
        """Switch the device off and on: the bootloader starts the firmware if it is valid."""
        self.in_loader = not self.app_valid
        if self.in_loader:
            self.reason = "invalid"

    def start_firmware(self) -> None:
        """Start the firmware, which confirms a new version by raising the counter."""
        if self.pending_counter is not None:
            if self.pending_counter > self.security_counter:
                self.security_counter = self.pending_counter
                self.min_version = self.fw_version
            self.pending_counter = None
