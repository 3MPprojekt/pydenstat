"""Cyclic voltammetry of a dissolved redox couple."""

import os

import denstat

# Set DENSTAT_PORT, e.g. to COM3 or /dev/ttyACM0, to use a real device.
port = os.environ.get("DENSTAT_PORT")
simulate = denstat.SimConfig(cell=denstat.sim.RedoxCouple(E0=0.2))

with denstat.connect(port) if port else denstat.connect(simulate=simulate) as dev:
    print(f"Connected to {dev.info.model} {dev.info.variant}, serial {dev.info.serial}")
    method = denstat.CV(-0.2, 0.6, -0.2, scan_rate=0.1, n_cycles=3, equilibration_t=2)
    duration, n_points = method.estimate(dev.info)
    print(f"This takes {duration:.0f} s and gives {n_points} points")
    result = dev.run_blocking(method)

last = result.data["cycle"] == 2
E, I = result.data["E"][last], result.data["I"][last]
print(f"Anodic peak:   {I.max() * 1e6:6.1f} µA at {E[I.argmax()]:.3f} V")
print(f"Cathodic peak: {I.min() * 1e6:6.1f} µA at {E[I.argmin()]:.3f} V")

result.save("cv")  # writes cv.csv and cv.json
