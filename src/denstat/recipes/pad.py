"""Pulsed amperometric detection."""

from dataclasses import dataclass
from typing import Any

import numpy.typing as npt

from denstat.errors import ParameterError
from denstat.info import DeviceInfo
from denstat.recipes.base import (
    POT_COLUMNS,
    Recipe,
    check_count,
    check_potential,
    check_steps,
    register_recipe,
)
from denstat.sequence import Item, Sequence, hold, loop, ramp, sample


@register_recipe("PAD", version=1)
@dataclass
class PAD(Recipe):
    """Repeat a pattern of potential steps and sample the current in some of them.

    Each sampled step gives one point per repetition: the average over the last 20 % of
    the step. The column ``cycle`` counts the repetitions from 0.

    Parameters
    ----------
    steps : list of (float, float, bool)
        Potential in V, duration in s and whether to sample; the last may be omitted
        for steps without sampling.
    n_repeats : int
        Number of repetitions.
    **common
        Common options; see `Recipe`.
    """

    steps: list[tuple[float, float, bool] | tuple[float, float]]
    n_repeats: int = 1

    def compile(self, info: DeviceInfo) -> Sequence:
        """Return the equivalent sequence; see `Recipe.compile`."""
        check_count(n_repeats=self.n_repeats)
        if not isinstance(self.steps, (list, tuple)):
            raise ParameterError("steps must be a list")
        flags: list[bool] = []
        pairs: list[Any] = []
        for i, step in enumerate(self.steps):
            flag: Any = False
            if isinstance(step, (list, tuple)) and len(step) == 3:
                *pair, flag = step
                step = tuple(pair)  # type: ignore[assignment]
            if not isinstance(flag, bool):
                raise ParameterError(f"steps[{i}] sample = {flag!r} is not a bool")
            pairs.append(step)
            flags.append(flag)
        items: list[Item] = []
        for i, (E, t) in enumerate(check_steps(pairs)):
            check_potential(info, **{f"steps[{i}] potential": E})
            if flags[i]:
                # A ramp with a single level is a hold that allows averaging.
                single = ramp(E, E, rate=1 / t, step=1.0, sample=sample(per_step="end"))
                items.append(single)
            else:
                items.append(hold(E, t, record=False))
        if not any(flags):
            raise ParameterError("no step is marked for sampling")
        return self.build_sequence(
            [loop(self.n_repeats, items, label="repeats")],
            columns=(*POT_COLUMNS, "loop"),
            initial=pairs[0][0],
        )

    def derive_columns(self, columns: dict[str, npt.NDArray[Any]]) -> dict[str, npt.NDArray[Any]]:
        """Add the repetition number as ``cycle``."""
        return {**columns, "cycle": columns["loop"].copy()}
