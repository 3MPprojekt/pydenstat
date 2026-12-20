"""Chronopotentiometry."""

from dataclasses import dataclass
from typing import Any

import numpy as np
import numpy.typing as npt

from denstat.errors import ParameterError
from denstat.info import DeviceInfo
from denstat.methods import check_index
from denstat.recipes.base import (
    GAL_COLUMNS,
    Recipe,
    check_interval,
    check_steps,
    register_recipe,
)
from denstat.sequence import Sequence, hold, sample, stop


@register_recipe("CP", version=1)
@dataclass
class CP(Recipe):
    """Apply current steps and record the potential.

    The column ``cycle`` contains the index of the step.

    Parameters
    ----------
    steps : list of (float, float)
        Current in A (anodic positive) and duration in s of each step.
    t_interval : float
        Time between points in s.
    E_limits : (float, float), optional
        The run ends when the potential in V leaves this window; ``None`` disables it.
    **common
        Common options; see `Recipe`. `current_range` must be an index, not ``"auto"``.
    """

    steps: list[tuple[float, float]]
    t_interval: float = 0.01
    E_limits: tuple[float, float] | None = (-5.0, 5.0)

    def compile(self, info: DeviceInfo) -> Sequence:
        """Return the equivalent sequence; see `Recipe.compile`."""
        steps = check_steps(self.steps)
        check_interval(info, self.t_interval)
        if self.current_range == "auto":
            raise ParameterError("CP needs a fixed current_range, not 'auto'")
        current_range = check_index("current_range", self.current_range, len(info.current_ranges))
        full_scale = info.current_ranges[current_range]
        for i, (I, _) in enumerate(steps):
            if isinstance(I, bool) or not isinstance(I, (int, float)) or not abs(I) <= full_scale:
                raise ParameterError(
                    f"steps[{i}] current = {I!r} A exceeds the full scale of range "
                    f"{current_range} ({full_scale} A)"
                )
        limits = self._limits()
        items = [hold(I, t, stop=limits) for I, t in steps]
        items[0]["sample"] = sample(interval=self.t_interval)  # inherited by the others
        return self.build_sequence(
            items, mode="gal", columns=GAL_COLUMNS, initial=steps[0][0], stop=limits
        )

    def _limits(self) -> list[dict[str, Any]] | None:
        if self.E_limits is None:
            return None
        try:
            low, high = (float(E) for E in self.E_limits)
        except (TypeError, ValueError):
            low = high = 0.0
        if not low < high:
            raise ParameterError(f"E_limits = {self.E_limits!r} is not (lowest, highest)")
        return [stop("E", "<", low, "end"), stop("E", ">", high, "end")]

    def derive_columns(self, columns: dict[str, npt.NDArray[Any]]) -> dict[str, npt.NDArray[Any]]:
        """Add the step index as ``cycle``."""
        cycle = columns["segment"].astype(np.int64) - self.n_leading
        return {**columns, "cycle": cycle.astype(np.uint16)}
