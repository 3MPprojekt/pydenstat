# pydenstat

Source-available ([MITNC-1.1](LICENSE)) Python driver for the **DenStat** isolated potentiostat/galvanostat.

> **Status: alpha.** The driver has only been tested with its built-in simulator, not with
> real hardware yet. The API may still change.

- Techniques: OCP, CA, CP, LSV, CV, DPV, SWV, NPV, CCD, PAD and EIS
- Your own waveforms from segments, loops and stop conditions
- Live data as NumPy arrays, results saved as CSV and JSON
- Digital and analog I/O, trigger and multiplexer
- Backup and restore of the calibration signed by the factory
- Firmware update with signed images, recoverable if it is interrupted
- A simulator with several cell models, so you can try everything without a device

## Installation

Python 3.10 or newer is required.

```sh
pip install pydenstat            # add [pandas] for Result.to_dataframe()
```

On Linux, your user needs access to the serial port, which usually means membership in the
group `dialout`.

## First measurement

```python
import denstat

cell = denstat.sim.RedoxCouple(E0=0.2)
with denstat.connect(simulate=denstat.SimConfig(cell=cell)) as dev:
    result = dev.run_blocking(denstat.CV(-0.2, 0.6, -0.2, scan_rate=0.1, n_cycles=2))

print(result.reason, result.data["E"], result.data["I"])
result.save("cv")                     # cv.csv and cv.json
result = denstat.Result.load("cv")
```

With a real device, use `denstat.connect()` for the first one found, or
`denstat.connect("COM3")`. `denstat.list_devices()` shows what is connected.

**Conventions:** SI units everywhere (V, A, s, Hz, Ω, C). Anodic current is positive.
Potentials are WE vs RE. AC amplitudes are peak values.

## Techniques

| Class | Technique | Parameters |
|---|---|---|
| `OCP` | Open-circuit potential | `t_run, t_interval=0.1` |
| `CA` | Chronoamperometry | `steps=[(E, t), …], t_interval=0.01` |
| `CP` | Chronopotentiometry | `steps=[(I, t), …], t_interval=0.01, E_limits=(-5, 5)` |
| `LSV` | Linear sweep voltammetry | `E_begin, E_end, scan_rate, E_step=0.001` |
| `CV` | Cyclic voltammetry | `E_begin, E_vertex1, E_vertex2, scan_rate, E_step=0.001, n_cycles=1, E_end=None` |
| `DPV` | Differential pulse voltammetry | `E_begin, E_end, E_step, E_pulse, t_pulse, scan_rate` |
| `SWV` | Square-wave voltammetry | `E_begin, E_end, E_step, amplitude, frequency` |
| `NPV` | Normal pulse voltammetry | `E_base, E_begin, E_end, E_step, t_pulse, t_period` |
| `CCD` | Galvanostatic charge–discharge | `I_charge, I_discharge, E_max, E_min, n_cycles=1, t_rest=0, t_interval=0.1` |
| `PAD` | Pulsed amperometric detection | `steps=[(E, t, sample), …], n_repeats=1` |
| `EIS` | Impedance spectroscopy | `E_dc, amplitude, f_start, f_end, points_per_decade=10, min_cycles=3, min_t_per_point=0, t_equilibrate=0` |

All of them also accept these options:

| Option | Meaning |
|---|---|
| `current_range` | `"auto"` or an index into `dev.info.current_ranges`; 0 is the largest. CP and CCD need a fixed one |
| `auto_range_min` | most sensitive range that `"auto"` may use |
| `bandwidth` | `"auto"` or an index; 0 is the slowest |
| `cell_off_at_end` | `True` by default |
| `trigger` | `{"wait_in": True}` starts on a trigger, `{"pulse_out": True}` sends one at the start |
| `mux_channel` | multiplexer channel to use |
| `pretreatment` | `[(E, t), …]` applied first, without recording (not for EIS) |
| `equilibration_t` | time to hold the first value before recording (not for OCP and EIS) |

`method.estimate(dev.info)` returns the expected duration and number of points.
Parameters outside the limits of the device raise `denstat.ParameterError` before anything is
sent.

`CCD` has no time limit: a cell that never reaches `E_max` or `E_min` keeps the run going until
you abort it.

## Running methods

```python
import denstat

method = denstat.CA([(0.0, 1), (0.5, 2)])
with denstat.connect(simulate=True) as dev:
    # 1. Wait for the result
    result = dev.run_blocking(method)

    # 2. Use the data while it arrives
    for chunk in dev.run(method):
        if chunk.columns:
            print(chunk.columns["t"][-1], chunk.columns["I"][-1])
    result = dev.last_result

    # 3. Run in the background
    handle = dev.start(method)
    print(dev.status())
    result = handle.result(timeout=10)  # or handle.abort()
```

Check `result.reason`: it is `"completed"`, `"aborted"`, `"error"` or `"disconnected"`.
`result.events` lists what happened during the run, such as range changes, overloads and lost
data.

The cell can also be controlled by hand:

```python
import denstat

with denstat.connect(simulate=True) as dev:
    dev.set_potential(0.3)
    dev.cell(True)
    print(dev.read(n_avg=10).I)
    dev.cell(False)
```

## Safety

- Ctrl+C, an exception or leaving a `dev.run()` loop aborts the run and switches the cell off.
- Use `with denstat.connect(...)`, which switches the cell off at the end in any case.
- A run from `dev.start()` continues in the background. An exception in your own code does not
  stop it until the `with` block ends.
- The device is required to switch the cell off by itself if it does not hear from the computer
  for 3 s.
- **Digital and analog outputs are not reset** after a run, an abort or a lost connection. Do
  not rely on them to make equipment such as valves or heaters safe.

## Your own waveforms

```python
import denstat
from denstat.sequence import Sequence, hold, loop, ramp, sample, stop

method = Sequence(
    [
        hold(0.0, 5, record=False),
        loop(10, [
            ramp(None, 0.8, rate=0.1, step=0.001, sample=sample(per_step="end")),
            hold(0.8, 2, stop=[stop("I", ">", 1e-3, "end")]),
            ramp(None, 0.0, rate=0.1, step=0.001),
        ]),
    ],
    columns=["t", "E", "I", "segment", "loop"],
)
with denstat.connect(simulate=True) as dev:
    result = dev.run_blocking(method)
```

Segments: `hold`, `ramp`, `pulse_train`, `square_train`, `ocp`, `set_range`, `set_io` and
`wait_trigger`. To turn a waveform into a reusable technique, see
[examples/custom_recipe.py](https://github.com/3MPprojekt/pydenstat/blob/main/examples/custom_recipe.py).

## Auxiliary I/O

```python
import denstat

with denstat.connect(simulate=denstat.SimConfig(mux_channels=8)) as dev:
    dev.io.dout = [True, None, None, False]  # None leaves an output unchanged
    dev.io.aout = 2.5
    print(dev.io.din)
    dev.io.mux_select(3)                     # None disconnects all channels
```

All channels of a multiplexer are disconnected after power-up.

## Calibration backup

The calibration is made and signed at the factory. You can save it and write it back, for
instance after a fault, but not change it: the device checks the signature and that the
calibration is its own.

```python
from pathlib import Path

import denstat

with denstat.connect(simulate=True) as dev:
    if "cal_backup" in dev.info.features:
        backup = dev.read_calibration()
        print(backup.serial, backup.date, backup.due)
        Path(f"{backup.serial}.cal").write_bytes(backup.blob)

        dev.write_calibration(Path(f"{backup.serial}.cal").read_bytes())
        assert dev.info.cal.sha256 == backup.sha256
```

The cell must be off. A refused calibration raises `DeviceError`, whose `code` says why, e.g.
`ErrorCode.WRONG_DEVICE`. The simulator accepts calibrations made with
`denstat.sim.make_calibration()`.

## Firmware update

Firmware images (`.dsfw`) are signed. The device restarts in its bootloader, which checks the
signature, that the image is made for this device and that it is not older than the security
level of the installed firmware, before it erases anything.

```python
import denstat
from denstat.sim import SimConfig, SimUnit, make_firmware

cfg = SimConfig(unit=SimUnit())  # the simulated device that is updated
image = denstat.FirmwareImage.from_bytes(make_firmware("0.2.0"))  # or a .dsfw file

with denstat.connect(simulate=cfg) as dev:
    if "fw_update" in dev.info.features:
        dev.enter_loader()  # ends the connection

with denstat.connect_loader(simulate=cfg) as loader:
    if problem := loader.check(image):
        raise SystemExit(problem)
    print(loader.install(image, lambda done, total: print(f"{done}/{total}")))
    loader.boot()

with denstat.connect(simulate=cfg) as dev:
    print(dev.info.fw_version)
```

If the update is interrupted, the device stays in its bootloader: `connect()` raises
`InLoaderError`, and installing the image again starts it. A real bootloader shows up as a new
port a few seconds after `enter_loader()`; retry `connect_loader()` until it is found. Images for
the simulator are made with `denstat.sim.make_firmware()`.

## Examples

| File | Content |
|---|---|
| [cv.py](https://github.com/3MPprojekt/pydenstat/blob/main/examples/cv.py) | cyclic voltammetry, saving |
| [eis.py](https://github.com/3MPprojekt/pydenstat/blob/main/examples/eis.py) | impedance spectrum with live output |
| [ca_steps.py](https://github.com/3MPprojekt/pydenstat/blob/main/examples/ca_steps.py) | potential steps with live output |
| [io_trigger.py](https://github.com/3MPprojekt/pydenstat/blob/main/examples/io_trigger.py) | trigger and digital output |
| [mux_loop.py](https://github.com/3MPprojekt/pydenstat/blob/main/examples/mux_loop.py) | all channels of a multiplexer |
| [custom_sequence.py](https://github.com/3MPprojekt/pydenstat/blob/main/examples/custom_sequence.py) | own waveform with a current limit |
| [custom_recipe.py](https://github.com/3MPprojekt/pydenstat/blob/main/examples/custom_recipe.py) | own technique |

They use the simulator unless the environment variable `DENSTAT_PORT` names a port.

## Citing

If you use pydenstat in published work, please cite it; GitHub shows the reference from
[CITATION.cff](https://github.com/3MPprojekt/pydenstat/blob/main/CITATION.cff).

## Development

See [CONTRIBUTING.md](https://github.com/3MPprojekt/pydenstat/blob/main/CONTRIBUTING.md) for how to report problems and
submit changes.

```sh
python -m venv .venv
# activate the environment, then:
pip install -e ".[dev]"
ruff check . && ruff format --check .
mypy
pytest
```

### Website

[3mpprojekt.github.io/pydenstat](https://3mpprojekt.github.io/pydenstat/) is made from this
file, the other Markdown files and the examples, and is updated with every push to `main`. To
see it locally: `pip install -e ".[docs]"`, then `mkdocs serve`.

### Releasing

1. Set the version in `src/denstat/__init__.py` and the date in `CHANGELOG.md`, and commit
   with the message `Release 0.1.0`.
2. Push a tag with the same version, e.g. `v0.1.0`. Its workflow run tests the commit, builds
   the packages and creates the GitHub release with them and the section of `CHANGELOG.md`.
3. Approve the job `publish` in that run to upload the packages to PyPI.

This needs a one-time setup. On PyPI, add the GitHub repository as a
[trusted publisher](https://docs.pypi.org/trusted-publishers/) with the workflow
`release.yml` and the environment `pypi`. On GitHub, create the environment `pypi` with
required reviewers (without them, a tag is published with no approval) and protect the tags
`v*` with a ruleset.

### Hardware tests

With a device and nothing but a dummy cell connected, set `DENSTAT_PORT` to run the hardware
tests too. [SPEC.md](https://github.com/3MPprojekt/pydenstat/blob/main/SPEC.md) describes the protocol and the design; changes are listed in
[CHANGELOG.md](https://github.com/3MPprojekt/pydenstat/blob/main/CHANGELOG.md).
