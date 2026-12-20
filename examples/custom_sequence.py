"""A waveform built from segments: conditioning, then cycles with a current limit."""

import os

import denstat
from denstat.sequence import Sequence, hold, loop, ramp, sample, stop

# Set DENSTAT_PORT, e.g. to COM3 or /dev/ttyACM0, to use a real device.
port = os.environ.get("DENSTAT_PORT")
simulate = denstat.SimConfig(cell=denstat.sim.RedoxCouple(E0=0.2))

per_step = sample(per_step="end")  # one averaged point per step
method = Sequence(
    [
        hold(-0.2, 5, record=False, label="condition"),
        loop(
            3,
            [
                # Turn around at 0.6 V, or earlier if the current exceeds 20 µA.
                ramp(
                    None, 0.6, rate=0.1, step=0.001, sample=per_step, stop=[stop("I", ">", 20e-6)]
                ),
                ramp(None, -0.2, rate=0.1, step=0.001),
            ],
            label="cycles",
        ),
    ],
    columns=["t", "E", "I", "Q", "segment", "loop"],
)

with denstat.connect(port) if port else denstat.connect(simulate=simulate) as dev:
    method.validate(dev.info)  # optional; run methods do this, too
    result = dev.run_blocking(method)

for cycle in range(3):
    rows = result.data["loop"] == cycle
    print(f"Cycle {cycle}: turned around at {result.data['E'][rows].max():.3f} V")
