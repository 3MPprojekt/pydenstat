"""Cyclic voltammetry."""

from dataclasses import dataclass
from typing import Any

import numpy.typing as npt

from denstat.errors import ParameterError
from denstat.info import DeviceInfo
from denstat.recipes.base import (
    POT_COLUMNS,
    Recipe,
    check_potential,
    check_scan,
    register_recipe,
)
from denstat.sequence import Item, Sequence, loop, ramp, sample

_MAX_CYCLES = 65535  # the loop and cycle columns are uint16


@register_recipe("CV", version=1)
@dataclass
class CV(Recipe):
    """Cycle the potential, recording one point per step.

    Each cycle goes from `E_begin` to `E_vertex1`, to `E_vertex2` and back to
    `E_begin`. The column ``cycle`` counts the cycles from 0.

    Parameters
    ----------
    E_begin : float
        First potential in V.
    E_vertex1, E_vertex2 : float
        Turning points in V.
    scan_rate : float
        Positive scan rate in V/s.
    E_step : float
        Positive step height in V.
    n_cycles : int
        Number of cycles.
    E_end : float, optional
        Last potential in V, if different from `E_begin`.
    **common
        Common options; see `Recipe`.
    """

    E_begin: float
    E_vertex1: float
    E_vertex2: float
    scan_rate: float
    E_step: float = 0.001
    n_cycles: int = 1
    E_end: float | None = None

    def compile(self, info: DeviceInfo) -> Sequence:
        """Return the equivalent sequence; see `Recipe.compile`."""
        check_potential(
            info, E_begin=self.E_begin, E_vertex1=self.E_vertex1, E_vertex2=self.E_vertex2
        )
        if self.E_end is not None:
            check_potential(info, E_end=self.E_end)
        check_scan(info, self.scan_rate, self.E_step)
        if (
            isinstance(self.n_cycles, bool)
            or not isinstance(self.n_cycles, int)
            or not 1 <= self.n_cycles <= _MAX_CYCLES
        ):
            raise ParameterError(f"n_cycles = {self.n_cycles!r} is not from 1 to {_MAX_CYCLES}")
        if self.E_vertex1 == self.E_vertex2:
            raise ParameterError("E_vertex1 and E_vertex2 are equal")

        # A single point at E_begin. All further ramps continue from the previous value,
        # so that no turning point is recorded twice.
        begin = self._ramp(self.E_begin, start=self.E_begin)
        begin["sample"] = sample(per_step="end")  # inherited by the others
        items = [begin]
        n_loop = self._n_loop()
        if n_loop:
            items.append(loop(n_loop, self._cycle(self.E_begin), label="cycles"))
        if n_loop < self.n_cycles:
            assert self.E_end is not None
            items += self._cycle(self.E_end)
        return self.build_sequence(items, columns=(*POT_COLUMNS, "loop"), initial=self.E_begin)

    def _n_loop(self) -> int:
        """Return the number of cycles in the loop; a special last cycle is separate."""
        return self.n_cycles if self.E_end is None else self.n_cycles - 1

    def _cycle(self, last: float) -> list[Item]:
        return [self._ramp(E) for E in (self.E_vertex1, self.E_vertex2, last)]

    def _ramp(self, to: float, start: float | None = None) -> Item:
        return ramp(start, to, rate=self.scan_rate, step=self.E_step)

    def derive_columns(self, columns: dict[str, npt.NDArray[Any]]) -> dict[str, npt.NDArray[Any]]:
        """Add the cycle number as ``cycle``."""
        cycle = columns["loop"].copy()
        if self._n_loop() < self.n_cycles:
            n_before_last = self.n_leading + 1 + (3 if self._n_loop() else 0)
            cycle[columns["segment"] >= n_before_last] = self.n_cycles - 1
        return {**columns, "cycle": cycle}
