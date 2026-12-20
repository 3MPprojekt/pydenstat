"""Open-circuit potential."""

from dataclasses import dataclass

from denstat.info import DeviceInfo
from denstat.recipes.base import Recipe, check_interval, check_positive, register_recipe
from denstat.sequence import Sequence, ocp, sample


@register_recipe("OCP", version=1)
@dataclass
class OCP(Recipe):
    """Record the open-circuit potential over time.

    Parameters
    ----------
    t_run : float
        Duration in s.
    t_interval : float
        Time between points in s.
    **common
        Common options; see `Recipe`. `equilibration_t` is not supported.
    """

    t_run: float
    t_interval: float = 0.1

    def compile(self, info: DeviceInfo) -> Sequence:
        """Return the equivalent sequence; see `Recipe.compile`."""
        check_positive(t_run=self.t_run)
        check_interval(info, self.t_interval)
        item = ocp(self.t_run, sample=sample(interval=self.t_interval))
        return self.build_sequence([item], columns=("t", "E", "flags"))
