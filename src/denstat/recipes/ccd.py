"""Galvanostatic charge-discharge."""

from dataclasses import dataclass
from typing import Any

import numpy.typing as npt

from denstat.errors import ParameterError
from denstat.info import DeviceInfo
from denstat.methods import check_index
from denstat.recipes.base import (
    GAL_COLUMNS,
    Recipe,
    check_count,
    check_interval,
    check_positive,
    check_potential,
    register_recipe,
)
from denstat.sequence import Sequence, hold, loop, sample, stop


@register_recipe("CCD", version=1)
@dataclass
class CCD(Recipe):
    """Charge and discharge with constant current between two potentials.

    Each cycle charges until `E_max` is reached, then discharges until `E_min`. There is
    no time limit: a cell that never reaches a limit keeps the run going until it is
    aborted. The column ``cycle`` counts the cycles from 0.

    Parameters
    ----------
    I_charge, I_discharge : float
        Positive magnitudes of the currents in A; charging is anodic.
    E_max, E_min : float
        Potentials in V that end charging and discharging.
    n_cycles : int
        Number of cycles.
    t_rest : float
        Rest at zero current after each charge and discharge in s.
    t_interval : float
        Time between points in s.
    **common
        Common options; see `Recipe`. `current_range` must be an index, not ``"auto"``.
    """

    I_charge: float
    I_discharge: float
    E_max: float
    E_min: float
    n_cycles: int = 1
    t_rest: float = 0.0
    t_interval: float = 0.1

    def compile(self, info: DeviceInfo) -> Sequence:
        """Return the equivalent sequence; see `Recipe.compile`."""
        check_positive(I_charge=self.I_charge, I_discharge=self.I_discharge)
        check_potential(info, E_max=self.E_max, E_min=self.E_min)
        check_interval(info, self.t_interval)
        check_count(n_cycles=self.n_cycles)
        if self.E_min >= self.E_max:
            raise ParameterError("E_min must be below E_max")
        if self.current_range == "auto":
            raise ParameterError("CCD needs a fixed current_range, not 'auto'")
        current_range = check_index("current_range", self.current_range, len(info.current_ranges))
        full_scale = info.current_ranges[current_range]
        for name in ("I_charge", "I_discharge"):
            if getattr(self, name) > full_scale:
                raise ParameterError(
                    f"{name} = {getattr(self, name)} A exceeds the full scale of range "
                    f"{current_range} ({full_scale} A)"
                )
        charge = hold(self.I_charge, None, label="charge", stop=[stop("E", ">=", self.E_max)])
        charge["sample"] = sample(interval=self.t_interval)  # inherited by the others
        discharge = hold(
            -self.I_discharge, None, label="discharge", stop=[stop("E", "<=", self.E_min)]
        )
        items = [charge, discharge]
        if self.t_rest:
            check_positive(t_rest=self.t_rest)
            rest = hold(0.0, self.t_rest, label="rest")
            items = [charge, rest, discharge, rest]
        return self.build_sequence(
            [loop(self.n_cycles, items, label="cycles")],
            mode="gal",
            columns=(*GAL_COLUMNS, "loop"),
            initial=0.0,
        )

    def derive_columns(self, columns: dict[str, npt.NDArray[Any]]) -> dict[str, npt.NDArray[Any]]:
        """Add the cycle number as ``cycle``."""
        return {**columns, "cycle": columns["loop"].copy()}
