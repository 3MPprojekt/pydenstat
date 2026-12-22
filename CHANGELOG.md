# Changelog

## Unreleased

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
