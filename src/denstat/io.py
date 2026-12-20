"""Auxiliary inputs and outputs, trigger and multiplexer (SPEC §6.2)."""

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from denstat.errors import ParameterError, ProtocolError
from denstat.info import IOInfo
from denstat.protocol import MsgType

EDGES = ("rising", "falling")
DEFAULT_PULSE = 1e-3
"""Default length of trigger pulses in s."""


def check_outputs(dout: object, aout: object, info: IOInfo) -> None:
    """Raise `ParameterError` unless both are valid settings; ``None`` means unchanged."""
    if dout is not None and (
        not isinstance(dout, (list, tuple))
        or len(dout) != info.dout
        or not all(value is None or isinstance(value, bool) for value in dout)
    ):
        raise ParameterError(f"dout = {dout!r} is not a list of {info.dout} bools or None")
    if aout is not None:
        low, high = info.aout
        if isinstance(aout, bool) or not isinstance(aout, (int, float)):
            raise ParameterError(f"aout = {aout!r} is not a number")
        if not low <= aout <= high:  # also catches NaN
            raise ParameterError(f"aout = {aout} V is outside {low} to {high} V")


def check_pulse(name: str, value: object, info: IOInfo) -> None:
    """Raise `ParameterError` unless `value` is a possible trigger pulse length in s."""
    if not info.trigger:
        raise ParameterError(f"{name} is set, but the device has no trigger")
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not (math.isfinite(value) and value > 0)
    ):
        raise ParameterError(f"{name} = {value!r} is not a positive number")


def check_mux_channel(channel: object, info: IOInfo) -> None:
    """Raise `ParameterError` unless `channel` is a channel index or ``None``."""
    if info.mux_channels == 0:
        raise ParameterError("mux_channel is set, but no multiplexer is attached")
    if channel is not None and (
        isinstance(channel, bool)
        or not isinstance(channel, int)
        or not 0 <= channel < info.mux_channels
    ):
        raise ParameterError(
            f"mux_channel = {channel!r} is not an index from 0 to {info.mux_channels - 1}"
        )


@dataclass(frozen=True)
class IOState:
    """State of the auxiliary I/O.

    Attributes
    ----------
    dout, din : tuple of bool
        Levels of the digital outputs and inputs.
    aout : float
        Analog output in V.
    trig_in : bool
        Level of the trigger input.
    """

    dout: tuple[bool, ...]
    din: tuple[bool, ...]
    aout: float
    trig_in: bool

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "IOState":
        """Parse an ``IO_STATE`` payload; raises `ProtocolError` if it is invalid."""
        try:
            return cls(
                tuple(bool(level) for level in data["dout"]),
                tuple(bool(level) for level in data["din"]),
                float(data["aout"]),
                bool(data["trig_in"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ProtocolError(f"invalid IO_STATE: {exc!r}") from exc


class IO:
    """Auxiliary I/O of a `Device`, available as `Device.io`.

    Inputs and outputs can also be used while a method is running. The outputs keep
    their state when a run or the connection ends.
    """

    def __init__(self, info: IOInfo, request: Callable[..., dict[str, Any]]) -> None:
        self._info = info
        self._request = request

    def state(self) -> IOState:
        """Return the state of all inputs and outputs, read at the same time."""
        return IOState.from_dict(self._request(MsgType.IO_GET, MsgType.IO_STATE))

    @property
    def din(self) -> tuple[bool, ...]:
        """Levels of the digital inputs."""
        return self.state().din

    @property
    def dout(self) -> tuple[bool, ...]:
        """Levels of the digital outputs. Assign a list to change them.

        ``None`` in the list leaves an output unchanged.
        """
        return self.state().dout

    @dout.setter
    def dout(self, levels: Sequence[bool | None]) -> None:
        check_outputs(levels, None, self._info)
        self._request(MsgType.IO_SET, MsgType.ACK, {"dout": list(levels)})

    @property
    def aout(self) -> float:
        """Analog output in V. Assign a value to change it."""
        return self.state().aout

    @aout.setter
    def aout(self, value: float) -> None:
        if value is None:
            raise ParameterError("aout = None is not a number")
        check_outputs(None, value, self._info)
        self._request(MsgType.IO_SET, MsgType.ACK, {"aout": float(value)})

    @property
    def trigger_in(self) -> bool:
        """Level of the trigger input."""
        return self.state().trig_in

    def trigger_cfg(
        self,
        *,
        out_on_start: bool = False,
        out_pulse_s: float = DEFAULT_PULSE,
        in_start: bool = False,
        in_edge: Literal["rising", "falling"] = "rising",
    ) -> None:
        """Configure the trigger for all following runs, until the device restarts.

        Every call sets all options; without arguments it restores the defaults. To use
        the trigger for a single method, set its `trigger` option instead.

        Parameters
        ----------
        out_on_start : bool, optional
            Send a pulse at the start of every run.
        out_pulse_s : float, optional
            Length of the start pulse in s.
        in_start : bool, optional
            Start every run only when a trigger arrives.
        in_edge : str, optional
            Edge of the trigger input that counts: ``"rising"`` or ``"falling"``.

        Raises
        ------
        ParameterError
            If a value is invalid or the device has no trigger.
        BusyError
            If a method is running.
        """
        check_pulse("out_pulse_s", out_pulse_s, self._info)
        for name, value in (("out_on_start", out_on_start), ("in_start", in_start)):
            if not isinstance(value, bool):
                raise ParameterError(f"{name} = {value!r} is not a bool")
        if in_edge not in EDGES:
            raise ParameterError(f"in_edge = {in_edge!r} is not 'rising' or 'falling'")
        payload = {
            "out_on_start": out_on_start,
            "out_pulse_s": float(out_pulse_s),
            "in_start": in_start,
            "in_edge": in_edge,
        }
        self._request(MsgType.TRIGGER_CFG, MsgType.ACK, payload)

    def mux_select(self, channel: int | None) -> None:
        """Connect the cell of a multiplexer channel; ``None`` disconnects all.

        Raises
        ------
        ParameterError
            If there is no such channel or no multiplexer.
        BusyError
            If a method is running.
        """
        check_mux_channel(channel, self._info)
        self._request(MsgType.MUX_SELECT, MsgType.ACK, {"channel": channel})
