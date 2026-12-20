"""Measure the same voltammogram on every channel of a multiplexer."""

import os

import denstat

# Set DENSTAT_PORT, e.g. to COM3 or /dev/ttyACM0, to use a real device.
port = os.environ.get("DENSTAT_PORT")
simulate = denstat.SimConfig(cell=denstat.sim.RedoxCouple(E0=0.2), mux_channels=4)

with denstat.connect(port) if port else denstat.connect(simulate=simulate) as dev:
    if dev.info.io.mux_channels == 0:
        raise SystemExit("No multiplexer is attached")
    for channel in range(dev.info.io.mux_channels):
        method = denstat.CV(-0.2, 0.6, -0.2, scan_rate=0.1, mux_channel=channel)
        result = dev.run_blocking(method)
        print(f"Channel {channel}: peak current {result.data['I'].max() * 1e6:.1f} µA")
        result.save(f"cv_channel{channel}")
    dev.io.mux_select(None)  # disconnect all cells
