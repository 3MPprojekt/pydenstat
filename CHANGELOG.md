# Changelog

## 0.3.0 (2026-12-29)

- The license is now MITNC-1.1, see `LICENSE`. Versions up to 0.2.0 stay under the MIT License.
- The project has moved to GitHub, and its documentation is at
  https://3mpprojekt.github.io/pydenstat/.
- Simulator: with `speed=0`, a run could end as "disconnected" on a slow computer, because it
  kept the host's heartbeat from being sent.

## 0.2.0 (2026-12-23)

- Firmware update: `Device.enter_loader()`, `connect_loader()` and `Loader` with `check()`,
  `install()` and `boot()`, `FirmwareImage`; `InLoaderError` when a device waits in its
  bootloader (SPEC v0.10). The simulator has a bootloader and keeps a device between
  connections with `SimConfig(unit=SimUnit())`; `denstat.sim.make_firmware()` makes images.
- Backup and restore of the calibration signed by the factory: `Device.read_calibration()`,
  `Device.write_calibration()`, `CalibrationBlob`; `DeviceInfo.features` and
  `Calibration.sha256` (SPEC v0.9). The simulator signs its calibration with a public test
  key; `denstat.sim.make_calibration()` makes more for tests.
- Discovery matches the DenStat V1 USB identity: VID 0x16C0, PID 0x05E1, product string
  starting with `DenStat`; the bootloader's port is skipped (SPEC v0.8.1).

## 0.1.0 (2026-12-20)

First version. Tested with the built-in simulator only, not with real hardware.

- Connection, device discovery and manual control
- Status reports the control state; INFO reports the calibration due date and named
  temperature sensors
- Techniques OCP, CA, CP, LSV, CV, DPV, SWV, NPV, CCD, PAD and EIS
- Sequence builder with loops, stop conditions, pulse trains and I/O segments
- Registry for custom techniques; generic `Method` for techniques unknown to the driver
- Digital and analog I/O, trigger and multiplexer
- Results as NumPy arrays or pandas DataFrames, saved as CSV and JSON
- Simulator with resistor, RC, Randles and redox-couple cells
