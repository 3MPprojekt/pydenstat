"""Pulse voltammetry: DPV, SWV and NPV."""

import math
from dataclasses import dataclass

from denstat.errors import ParameterError
from denstat.info import DeviceInfo
from denstat.recipes.base import (
    POT_COLUMNS,
    Recipe,
    check_positive,
    check_potential,
    register_recipe,
)
from denstat.sequence import Sequence, pulse_train, square_train

_COLUMNS = (*POT_COLUMNS, "I_fwd", "I_rev")


def _direction(E_begin: float, E_end: float) -> float:
    """Return the sign of the scan."""
    if E_begin == E_end:
        raise ParameterError("E_begin and E_end are equal")
    return math.copysign(1.0, E_end - E_begin)


def _check_pulse_time(info: DeviceInfo, t_pulse: float, t_period: float, period: str) -> None:
    if t_pulse * info.max_sample_rate < 1 - 1e-9:
        raise ParameterError(f"t_pulse = {t_pulse} s is shorter than {1 / info.max_sample_rate} s")
    if t_pulse >= t_period:
        raise ParameterError(
            f"t_pulse = {t_pulse} s must be shorter than {period} = {t_period:g} s"
        )


@register_recipe("DPV", version=1)
@dataclass
class DPV(Recipe):
    """Differential pulse voltammetry.

    One point per step: `E` is the base potential and ``I = I_fwd - I_rev``, where
    ``I_rev`` is sampled just before the pulse and ``I_fwd`` at its end.

    Parameters
    ----------
    E_begin, E_end : float
        First and last base potential in V.
    E_step : float
        Positive step height in V.
    E_pulse : float
        Positive pulse height in V, applied in the direction of the scan.
    t_pulse : float
        Pulse duration in s.
    scan_rate : float
        Positive scan rate in V/s; each period lasts ``E_step / scan_rate``.
    **common
        Common options; see `Recipe`.
    """

    E_begin: float
    E_end: float
    E_step: float
    E_pulse: float
    t_pulse: float
    scan_rate: float

    def compile(self, info: DeviceInfo) -> Sequence:
        """Return the equivalent sequence; see `Recipe.compile`."""
        check_potential(info, E_begin=self.E_begin, E_end=self.E_end)
        check_positive(
            E_step=self.E_step,
            E_pulse=self.E_pulse,
            t_pulse=self.t_pulse,
            scan_rate=self.scan_rate,
        )
        direction = _direction(self.E_begin, self.E_end)
        t_period = self.E_step / self.scan_rate
        _check_pulse_time(info, self.t_pulse, t_period, "E_step / scan_rate")
        pulse = direction * self.E_pulse
        check_potential(info, **{"E_end with pulse": self.E_end + pulse})
        item = pulse_train(
            self.E_begin,
            self.E_end,
            self.E_step,
            pulse=pulse,
            t_pulse=self.t_pulse,
            t_period=t_period,
        )
        return self.build_sequence([item], columns=_COLUMNS, initial=self.E_begin)


@register_recipe("SWV", version=1)
@dataclass
class SWV(Recipe):
    """Square-wave voltammetry (Osteryoung).

    One point per step: `E` is the base potential and ``I = I_fwd - I_rev``. The forward
    half-cycle comes first, in the direction of the scan.

    Parameters
    ----------
    E_begin, E_end : float
        First and last base potential in V.
    E_step : float
        Positive step height in V.
    amplitude : float
        Positive amplitude in V, i.e. half the peak-to-peak height.
    frequency : float
        Square-wave frequency in Hz; each step lasts one cycle.
    **common
        Common options; see `Recipe`.
    """

    E_begin: float
    E_end: float
    E_step: float
    amplitude: float
    frequency: float

    def compile(self, info: DeviceInfo) -> Sequence:
        """Return the equivalent sequence; see `Recipe.compile`."""
        check_potential(info, E_begin=self.E_begin, E_end=self.E_end)
        check_positive(E_step=self.E_step, amplitude=self.amplitude, frequency=self.frequency)
        if self.frequency > info.max_sample_rate / 2:
            raise ParameterError(
                f"frequency = {self.frequency} Hz is above {info.max_sample_rate / 2} Hz"
            )
        amplitude = _direction(self.E_begin, self.E_end) * self.amplitude
        check_potential(
            info,
            **{
                "E_begin with amplitude": self.E_begin - amplitude,
                "E_end with amplitude": self.E_end + amplitude,
            },
        )
        item = square_train(
            self.E_begin,
            self.E_end,
            self.E_step,
            amplitude=amplitude,
            frequency=self.frequency,
        )
        return self.build_sequence([item], columns=_COLUMNS, initial=self.E_begin)


@register_recipe("NPV", version=1)
@dataclass
class NPV(Recipe):
    """Normal pulse voltammetry.

    Pulses of growing height start from a constant base potential. One point per pulse:
    `E` is the pulse potential and ``I = I_fwd - I_rev``.

    Parameters
    ----------
    E_base : float
        Base potential in V.
    E_begin, E_end : float
        Potential of the first and last pulse in V.
    E_step : float
        Positive increment from pulse to pulse in V.
    t_pulse : float
        Pulse duration in s.
    t_period : float
        Time between pulses in s, including the pulse.
    **common
        Common options; see `Recipe`.
    """

    E_base: float
    E_begin: float
    E_end: float
    E_step: float
    t_pulse: float
    t_period: float

    def compile(self, info: DeviceInfo) -> Sequence:
        """Return the equivalent sequence; see `Recipe.compile`."""
        check_potential(info, E_base=self.E_base, E_begin=self.E_begin, E_end=self.E_end)
        check_positive(E_step=self.E_step, t_pulse=self.t_pulse, t_period=self.t_period)
        direction = _direction(self.E_begin, self.E_end)
        _check_pulse_time(info, self.t_pulse, self.t_period, "t_period")
        item = pulse_train(
            self.E_base,
            self.E_base,
            0.0,
            pulse=self.E_begin - self.E_base,
            t_pulse=self.t_pulse,
            t_period=self.t_period,
            pulse_step=direction * self.E_step,
            n_pulses=math.floor(abs(self.E_end - self.E_begin) / self.E_step + 1e-6) + 1,
        )
        return self.build_sequence([item], columns=_COLUMNS, initial=self.E_base)
