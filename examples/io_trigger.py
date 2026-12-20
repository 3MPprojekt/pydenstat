"""Synchronise a measurement with other instruments through digital I/O and trigger.

Waits for a trigger, opens a valve connected to digital output 0, measures, closes the
valve and sends a trigger pulse.
"""

import os

import denstat
from denstat.sequence import Sequence, hold, sample, set_io, wait_trigger

# Set DENSTAT_PORT, e.g. to COM3 or /dev/ttyACM0, to use a real device.
port = os.environ.get("DENSTAT_PORT")
simulate = denstat.SimConfig(trigger_period=2.0)  # a trigger arrives every 2 s

OPEN = [True, None, None, None]  # None leaves the other outputs as they are
CLOSED = [False, None, None, None]

method = Sequence(
    [
        hold(0.1, 1, sample=sample(interval=0.1), label="baseline"),
        wait_trigger(timeout=60, record=False),
        set_io(dout=OPEN),
        hold(0.1, 3, label="valve open"),
        set_io(dout=CLOSED, trigger_pulse_s=0.01),
    ]
)

with denstat.connect(port) if port else denstat.connect(simulate=simulate) as dev:
    try:
        result = dev.run_blocking(method)
    finally:
        dev.io.dout = CLOSED  # outputs keep their state when a run is aborted

triggers = [event.t for event in result.events if event.kind == "trigger_in"]
print(f"Trigger at {triggers[0]:.2f} s" if triggers else "No trigger within 60 s")
print(f"{len(result.data['t'])} points, run {result.reason}")
