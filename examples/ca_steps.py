"""Chronoamperometry with several steps, showing the data while it arrives."""

import os

import denstat

# Set DENSTAT_PORT, e.g. to COM3 or /dev/ttyACM0, to use a real device.
port = os.environ.get("DENSTAT_PORT")
simulate = denstat.SimConfig(cell=denstat.sim.RedoxCouple(E0=0.2))

method = denstat.CA([(0.0, 2), (0.5, 5), (0.0, 5)], t_interval=0.05)

with denstat.connect(port) if port else denstat.connect(simulate=simulate) as dev:
    # Leaving this loop early, also with Ctrl+C, aborts the run and switches the cell off.
    for chunk in dev.run(method):
        for event in chunk.events:
            print(f"{event.t:6.2f} s  {event.kind}")
        if chunk.columns:
            t, I = chunk.columns["t"][-1], chunk.columns["I"][-1]
            print(f"{t:6.2f} s  {I * 1e6:8.2f} µA")

result = dev.last_result
assert result is not None
for step, (E, _) in enumerate(method.steps):
    I = result.data["I"][result.data["cycle"] == step]
    print(f"Step {step} at {E} V ended with {I[-1] * 1e6:.2f} µA")
