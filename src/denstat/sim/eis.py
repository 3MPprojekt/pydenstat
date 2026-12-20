"""Execution of the native ``EIS`` technique in the simulated firmware (SPEC §5.3)."""

import math
from typing import Any

from denstat.eis import eis_cycles, eis_frequencies
from denstat.protocol import MsgType, PointFlag
from denstat.sim.base import SimRun

_MAX_STEP = 1.0  # s, longest time between checks for an abort


class EisRun(SimRun):
    """One impedance measurement; for the parameters see `SimRun`.

    The response is computed from the analytic impedance of the cell model in its state
    at the time of the measurement.
    """

    def __init__(self, *, params: dict[str, Any], **options: Any) -> None:
        super().__init__(**options)
        self._params = params

    def _execute(self) -> str:
        params, analog = self._params, self._analog
        E_dc = self._state.E if params["E_dc"] == "ocp" else float(params["E_dc"])
        analog.mode, analog.setpoint = "pot", E_dc
        self._dwell(params["t_equilibrate"])
        frequencies = eis_frequencies(
            params["f_start"], params["f_end"], params["points_per_decade"]
        )
        for index, f in enumerate(frequencies):
            self._event("eis_freq_start", {"index": index, "f": f})
            n_cycles = eis_cycles(f, params["min_cycles"], params["min_t_per_point"])
            self._dwell(n_cycles / f)
            self._measure(index, f, n_cycles)
        return "completed"

    def _dwell(self, duration: float) -> None:
        """Hold the DC potential for `duration`."""
        n = max(1, math.ceil(duration / _MAX_STEP))
        start = self.t
        for i in range(n):
            self._check()
            self._state = self._analog.advance(duration / n)
            self.t = start + duration * (i + 1) / n
            self._pace()

    def _measure(self, index: int, f: float, n_cycles: int) -> None:
        analog, amplitude = self._analog, self._params["amplitude"]
        Z = analog.impedance(f)
        I_ac = amplitude / abs(Z)
        I_peak = abs(self._state.I) + I_ac
        before = analog.active_range
        analog.select_range(I_peak)
        flags = self._state.flags | self._trigger_flag()
        if index > 0 and analog.active_range != before:
            flags |= PointFlag.RANGE_CHANGED
            self._event("range_change", {"from": before, "to": analog.active_range})
        E_dc, I_dc, _ = analog.measure(self._state.E, self._state.I, n_cycles)
        if I_peak > analog.full_scale:
            flags |= PointFlag.CURRENT_OVERLOAD
        Z *= analog.gain_noise(I_ac, n_cycles)
        point = {
            "index": index,
            "f": f,
            "Z_re": Z.real,
            "Z_im": Z.imag,
            "E_dc": E_dc,
            "I_dc": I_dc,
            "E_ac": amplitude,
            "I_ac": amplitude / abs(Z),
            "current_range": analog.active_range,
            "n_cycles": n_cycles,
            "t": self.t,
            "flags": int(flags),
        }
        self._n_points += 1
        self._send(MsgType.EIS_POINT, point)
