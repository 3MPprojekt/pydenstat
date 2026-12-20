"""Define a new technique: hold a potential until a given charge has passed.

It works like the built-in techniques, including validation, saving and loading.
"""

import os
from dataclasses import dataclass

import denstat
from denstat.sequence import Sequence, hold, sample, stop


@denstat.register_recipe("CHARGE_LIMIT", version=1)
@dataclass
class ChargeLimit(denstat.Recipe):
    """Hold a potential until a charge has passed, at most for a given time.

    Parameters
    ----------
    E : float
        Potential in V.
    Q : float
        Charge in C; negative for a reduction.
    t_max : float
        Longest duration in s.
    """

    E: float
    Q: float
    t_max: float

    def compile(self, info: denstat.DeviceInfo) -> Sequence:
        """Return the equivalent sequence."""
        if self.Q == 0:
            raise denstat.ParameterError("Q must not be 0")
        limit = stop("Q_seg", ">=" if self.Q > 0 else "<=", self.Q, "end")
        item = hold(self.E, self.t_max, sample=sample(interval=0.1), stop=[limit])
        return self.build_sequence([item], columns=("t", "E", "I", "Q"), initial=self.E)


# Set DENSTAT_PORT, e.g. to COM3 or /dev/ttyACM0, to use a real device.
port = os.environ.get("DENSTAT_PORT")
simulate = denstat.SimConfig(cell=denstat.sim.RedoxCouple(E0=0.2))

with denstat.connect(port) if port else denstat.connect(simulate=simulate) as dev:
    result = dev.run_blocking(ChargeLimit(E=0.5, Q=100e-6, t_max=60))

reached = any(event.kind == "stop_condition" for event in result.events)
print(f"{result.data['Q'][-1] * 1e6:.1f} µC in {result.data['t'][-1]:.1f} s, reached: {reached}")

result.save("charge_limit")
print(denstat.Result.load("charge_limit").method)
