"""Electrochemical impedance spectroscopy (SPEC §5.3)."""

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from denstat.errors import ParameterError
from denstat.info import DeviceInfo
from denstat.methods import Estimate, Method


def eis_frequencies(f_start: float, f_end: float, points_per_decade: int) -> list[float]:
    """Return the logarithmically spaced frequencies in Hz, including both ends."""
    decades = math.log10(f_end / f_start)
    n = math.ceil(abs(decades) * points_per_decade - 1e-9)
    if n == 0:
        return [float(f_start)]
    inner = [f_start * 10 ** (decades * i / n) for i in range(1, n)]
    return [float(f_start), *inner, float(f_end)]


def eis_cycles(f: float, min_cycles: int, min_t_per_point: float) -> int:
    """Return the number of whole cycles measured at frequency `f`."""
    return max(min_cycles, math.ceil(min_t_per_point * f - 1e-9))


def estimate_eis(params: Mapping[str, Any]) -> Estimate:
    """Return duration in s and number of points for complete ``EIS`` parameters."""
    frequencies = eis_frequencies(params["f_start"], params["f_end"], params["points_per_decade"])
    duration = params["t_equilibrate"] + sum(
        eis_cycles(f, params["min_cycles"], params["min_t_per_point"]) / f for f in frequencies
    )
    return duration, len(frequencies)


@dataclass
class EIS(Method):
    """Potentiostatic impedance spectroscopy, a native technique of the device.

    Parameters
    ----------
    E_dc : float or "ocp"
        DC potential in V, or the open-circuit potential at the start.
    amplitude : float
        AC amplitude in V (peak).
    f_start, f_end : float
        First and last frequency in Hz; either may be the higher one.
    points_per_decade : int
        Number of frequencies per decade.
    min_cycles : int
        Least number of cycles per frequency.
    min_t_per_point : float
        Least measuring time per frequency in s.
    t_equilibrate : float
        Time in s to hold `E_dc` before the first frequency.
    pretreatment, equilibration_t
        Not supported; use `t_equilibrate`. They only exist to give a clear error.
    **common
        Common options; see `Method`.
    """

    technique: str = field(default="EIS", init=False, repr=False)
    params: dict[str, Any] = field(default_factory=dict, init=False, repr=False)
    E_dc: float | Literal["ocp"]
    amplitude: float
    f_start: float
    f_end: float
    points_per_decade: int = 10
    min_cycles: int = 3
    min_t_per_point: float = 0.0
    t_equilibrate: float = 0.0
    pretreatment: None = field(default=None, kw_only=True)
    equilibration_t: float = field(default=0.0, kw_only=True)

    def __post_init__(self) -> None:
        """Reject options that other techniques have."""
        if self.pretreatment or self.equilibration_t:
            raise ParameterError(
                "EIS does not support pretreatment and equilibration_t; use t_equilibrate"
            )

    def _eis_params(self) -> dict[str, Any]:
        return {
            "E_dc": self.E_dc,
            "amplitude": self.amplitude,
            "f_start": self.f_start,
            "f_end": self.f_end,
            "points_per_decade": self.points_per_decade,
            "min_cycles": self.min_cycles,
            "min_t_per_point": self.min_t_per_point,
            "t_equilibrate": self.t_equilibrate,
        }

    def _payload(self, info: DeviceInfo) -> dict[str, Any]:
        return {**super()._payload(info), "params": self._eis_params()}

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible representation; see `Method.from_dict`."""
        return {**super().to_dict(), "params": self._eis_params()}
