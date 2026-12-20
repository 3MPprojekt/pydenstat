# Changelog

## 0.1.0 (unreleased)

First version. Tested with the built-in simulator only, not with real hardware.

- Connection, device discovery and manual control
- Techniques OCP, CA, CP, LSV, CV, DPV, SWV, NPV, CCD, PAD and EIS
- Sequence builder with loops, stop conditions, pulse trains and I/O segments
- Registry for custom techniques; generic `Method` for techniques unknown to the driver
- Digital and analog I/O, trigger and multiplexer
- Results as NumPy arrays or pandas DataFrames, saved as CSV and JSON
- Simulator with resistor, RC, Randles and redox-couple cells
