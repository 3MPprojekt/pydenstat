"""Linear sweep voltammetry."""

from dataclasses import dataclass

from denstat.errors import ParameterError
from denstat.info import DeviceInfo
from denstat.recipes.base import Recipe, check_potential, check_scan, register_recipe
from denstat.sequence import Sequence, ramp, sample


@register_recipe("LSV", version=1)
@dataclass
class LSV(Recipe):
    """Sweep the potential once, recording one point per step.

    Parameters
    ----------
    E_begin, E_end : float
        First and last potential in V.
    scan_rate : float
        Positive scan rate in V/s.
    E_step : float
        Positive step height in V.
    **common
        Common options; see `Recipe`.
    """

    E_begin: float
    E_end: float
    scan_rate: float
    E_step: float = 0.001

    def compile(self, info: DeviceInfo) -> Sequence:
        """Return the equivalent sequence; see `Recipe.compile`."""
        check_potential(info, E_begin=self.E_begin, E_end=self.E_end)
        check_scan(info, self.scan_rate, self.E_step)
        if self.E_begin == self.E_end:
            raise ParameterError("E_begin and E_end are equal")
        item = ramp(
            self.E_begin,
            self.E_end,
            rate=self.scan_rate,
            step=self.E_step,
            sample=sample(per_step="end"),
        )
        return self.build_sequence([item], initial=self.E_begin)
