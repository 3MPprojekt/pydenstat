"""Base class, registry and helpers for recipes (SPEC §5.2, §6.3)."""

import copy
import logging
import math
from abc import abstractmethod
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, fields
from typing import Any, ClassVar, TypeVar

import numpy as np

from denstat.errors import ParameterError
from denstat.info import DeviceInfo
from denstat.methods import Method
from denstat.sequence import Item, Sequence, hold

_log = logging.getLogger("denstat")

MAX_COUNT = 65535  # the loop and cycle columns are uint16

POT_COLUMNS = ("t", "E", "I", "E_set", "Q", "current_range", "flags", "segment")
GAL_COLUMNS = ("t", "E", "I", "I_set", "Q", "current_range", "flags", "segment")


def _plain(value: Any) -> Any:
    """Convert tuples and NumPy values to what JSON can represent."""
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, (np.generic, np.ndarray)):
        return value.tolist()
    return value


@dataclass
class Recipe(Method):
    """Base class of techniques that compile to a `Sequence`.

    Subclasses are dataclasses, decorated with `register_recipe`, that implement
    `compile`. Besides its own parameters, every recipe accepts the options of `Method`
    and the following.

    Parameters
    ----------
    pretreatment : list of (float, float), optional
        Potentials in V and durations in s to apply first, without recording.
    equilibration_t : float
        Time in s to hold the first value before recording starts.
    """

    recipe_name: ClassVar[str] = ""
    recipe_version: ClassVar[int] = 0

    technique: str = field(default="SEQUENCE", init=False, repr=False)
    params: dict[str, Any] = field(default_factory=dict, init=False, repr=False)
    pretreatment: list[tuple[float, float]] | None = field(default=None, kw_only=True)
    equilibration_t: float = field(default=0.0, kw_only=True)

    @abstractmethod
    def compile(self, info: DeviceInfo) -> Sequence:
        """Validate the parameters and return the equivalent sequence.

        Implementations should return the result of `build_sequence`, which takes care
        of the common options.

        Parameters
        ----------
        info : DeviceInfo
            The device to compile for.

        Raises
        ------
        ParameterError
            If a parameter is invalid.
        """
        raise NotImplementedError

    def build_sequence(
        self,
        items: Iterable[Item],
        *,
        mode: str = "pot",
        columns: Iterable[str | int] = POT_COLUMNS,
        initial: float | None = None,
        stop: list[dict[str, Any]] | None = None,
    ) -> Sequence:
        """Combine the items of a recipe with the common options.

        Parameters
        ----------
        items : iterable
            Segments and loops.
        mode : str, optional
            Control mode of `items`.
        columns : iterable of str or int, optional
            Columns to record.
        initial : float, optional
            First setpoint, held for `equilibration_t`.
        stop : list, optional
            Stop conditions during equilibration.
        """
        items = copy.deepcopy(list(items))
        leading: list[Item] = []
        for i, step in enumerate(self.pretreatment or []):
            E, t = _pair(step, f"pretreatment[{i}]")
            check_positive(**{f"pretreatment[{i}] time": t})
            leading.append(hold(E, t, mode="pot", record=False))
        if self.equilibration_t:
            check_positive(equilibration_t=self.equilibration_t)
            if initial is None:
                raise ParameterError(f"{self.recipe_name} does not support equilibration_t")
            leading.append(hold(initial, self.equilibration_t, mode=mode, record=False, stop=stop))
        elif leading:
            first = items[0]
            while "loop" in first:
                first = first["items"][0]
            first.setdefault("mode", mode)
        return Sequence(leading + items, mode=mode, columns=columns, **self._common())

    @property
    def n_leading(self) -> int:
        """Number of unrecorded segments placed before those of the recipe."""
        return len(self.pretreatment or []) + (1 if self.equilibration_t else 0)

    def recipe_params(self) -> dict[str, Any]:
        """Return the recipe's own parameters, without the common options."""
        common = {f.name for f in fields(Recipe)}
        return {
            f.name: _plain(getattr(self, f.name))
            for f in fields(self)
            if f.init and f.name not in common
        }

    def _leading_options(self) -> dict[str, Any]:
        options: dict[str, Any] = {}
        if self.pretreatment:
            options["pretreatment"] = _plain(self.pretreatment)
        if self.equilibration_t:
            options["equilibration_t"] = self.equilibration_t
        return options

    def _payload(self, info: DeviceInfo) -> dict[str, Any]:
        payload = self.compile(info)._payload(info)
        payload["meta"] = {
            "recipe": self.recipe_name,
            "recipe_version": self.recipe_version,
            "recipe_params": {**self.recipe_params(), **self._leading_options()},
        }
        return payload

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible representation; see `Method.from_dict`."""
        return {
            "recipe": self.recipe_name,
            "recipe_version": self.recipe_version,
            "params": self.recipe_params(),
            "common": {**self._options(), **self._leading_options()},
        }


# --- Registry -----------------------------------------------------------------------

_registry: dict[str, type[Recipe]] = {}
_R = TypeVar("_R", bound=type[Recipe])


def register_recipe(name: str, version: int = 1) -> Callable[[_R], _R]:
    """Return a class decorator that registers a recipe.

    Parameters
    ----------
    name : str
        Unique recipe name, stored in results and saved methods.
    version : int, optional
        Increase it when the meaning of the parameters changes.
    """

    def register(cls: _R) -> _R:
        if not issubclass(cls, Recipe) or "__dataclass_fields__" not in vars(cls):
            raise TypeError(f"{cls.__name__} is not a dataclass derived from Recipe")
        known = _registry.get(name)
        # Running a notebook cell or reloading a module defines the same class again.
        if known is not None and (known.__module__, known.__qualname__) != (
            cls.__module__,
            cls.__qualname__,
        ):
            raise ValueError(f"recipe {name!r} is already registered by {known.__qualname__}")
        cls.recipe_name = name
        cls.recipe_version = version
        _registry[name] = cls
        return cls

    return register


def recipes() -> dict[str, type[Recipe]]:
    """Return all registered recipes by name."""
    return dict(_registry)


def recipe_from_dict(data: dict[str, Any]) -> Recipe:
    """Recreate a recipe from `Recipe.to_dict` output."""
    name, version = data["recipe"], data["recipe_version"]
    cls = _registry.get(name)
    if cls is None:
        raise ParameterError(f"recipe {name!r} is not registered")
    if version > cls.recipe_version:
        raise ParameterError(
            f"recipe {name} was saved with version {version}, "
            f"only version {cls.recipe_version} is available"
        )
    if version < cls.recipe_version:
        _log.warning(
            "recipe %s was saved with version %s, now at %s", name, version, cls.recipe_version
        )
    return cls(**data["params"], **data["common"])


# --- Parameter checks ---------------------------------------------------------------


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _pair(step: Any, name: str) -> tuple[Any, Any]:
    if not isinstance(step, (list, tuple)) or len(step) != 2:
        raise ParameterError(f"{name} = {step!r} is not a pair of value and time")
    return step[0], step[1]


def check_positive(**values: Any) -> None:
    """Raise `ParameterError` unless all values are positive finite numbers."""
    for name, value in values.items():
        if not _is_number(value) or value <= 0:
            raise ParameterError(f"{name} = {value!r} is not a positive number")


def check_potential(info: DeviceInfo, **values: Any) -> None:
    """Raise `ParameterError` unless all values are potentials the device can apply."""
    low, high = info.potential_range
    for name, value in values.items():
        if not _is_number(value):
            raise ParameterError(f"{name} = {value!r} is not a finite number")
        if not low <= value <= high:
            raise ParameterError(f"{name} = {value} V is outside {low} to {high} V")


def check_interval(info: DeviceInfo, t_interval: Any) -> None:
    """Raise `ParameterError` if the device cannot sample at `t_interval`."""
    check_positive(t_interval=t_interval)
    if t_interval * info.max_sample_rate < 1 - 1e-9:
        raise ParameterError(
            f"t_interval = {t_interval} s is shorter than {1 / info.max_sample_rate} s"
        )


def check_scan(info: DeviceInfo, scan_rate: Any, E_step: Any) -> None:
    """Raise `ParameterError` if the scan is invalid or too fast for the device."""
    check_positive(scan_rate=scan_rate, E_step=E_step)
    if scan_rate / E_step > info.max_sample_rate * (1 + 1e-9):
        raise ParameterError(
            f"scan_rate = {scan_rate} V/s with E_step = {E_step} V needs "
            f"{scan_rate / E_step:g} steps/s, the device supports {info.max_sample_rate:g}; "
            "increase E_step"
        )


def check_steps(steps: Any, name: str = "steps") -> list[tuple[Any, Any]]:
    """Return `steps` as (value, time) pairs; raises `ParameterError` if invalid."""
    if not isinstance(steps, (list, tuple)) or not steps:
        raise ParameterError(f"{name} must be a list with at least one pair of value and time")
    pairs = [_pair(step, f"{name}[{i}]") for i, step in enumerate(steps)]
    for i, (_, t) in enumerate(pairs):
        check_positive(**{f"{name}[{i}] time": t})
    return pairs


def check_count(**values: Any) -> None:
    """Raise `ParameterError` unless all values are counts that fit the loop column."""
    for name, value in values.items():
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_COUNT:
            raise ParameterError(f"{name} = {value!r} is not from 1 to {MAX_COUNT}")
