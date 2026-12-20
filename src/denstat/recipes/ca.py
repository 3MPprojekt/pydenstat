"""Chronoamperometry."""

from dataclasses import dataclass
from typing import Any

import numpy as np
import numpy.typing as npt

from denstat.info import DeviceInfo
from denstat.recipes.base import (
    Recipe,
    check_interval,
    check_potential,
    check_steps,
    register_recipe,
)
from denstat.sequence import Sequence, hold, sample


@register_recipe("CA", version=1)
@dataclass
class CA(Recipe):
    """Apply potential steps and record the current.

    The column ``cycle`` contains the index of the step.

    Parameters
    ----------
    steps : list of (float, float)
        Potential in V and duration in s of each step.
    t_interval : float
        Time between points in s.
    **common
        Common options; see `Recipe`.
    """

    steps: list[tuple[float, float]]
    t_interval: float = 0.01

    def compile(self, info: DeviceInfo) -> Sequence:
        """Return the equivalent sequence; see `Recipe.compile`."""
        steps = check_steps(self.steps)
        check_interval(info, self.t_interval)
        check_potential(info, **{f"steps[{i}] potential": E for i, (E, _) in enumerate(steps)})
        items = [hold(E, t) for E, t in steps]
        items[0]["sample"] = sample(interval=self.t_interval)  # inherited by the others
        return self.build_sequence(items, initial=steps[0][0])

    def derive_columns(self, columns: dict[str, npt.NDArray[Any]]) -> dict[str, npt.NDArray[Any]]:
        """Add the step index as ``cycle``."""
        cycle = columns["segment"].astype(np.int64) - self.n_leading
        return {**columns, "cycle": cycle.astype(np.uint16)}
