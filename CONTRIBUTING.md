# Contributing to pydenstat

Thanks for helping improve pydenstat, the source-available Python driver for the DenStat
potentiostat/galvanostat. Bug reports, new recipes, docs and fixes are all welcome.

## Where to start

- **Questions** ("how do I run DPV?"): open a [Discussion](https://github.com/3MPprojekt/pydenstat/discussions), not an issue.
- **Bugs**: open an issue with the bug report template and a short script that reproduces it.
- **New techniques**: open a feature request first, so we can agree on the approach.
  Most techniques fit as a recipe built from `SEQUENCE` segments.
- **Hardware faults, warranty, calibration**: email support, not GitHub.

Please report security problems, e.g. with the checks of signed calibrations or firmware,
privately to the maintainers instead of in a public issue.

## Setting up

```sh
git clone https://github.com/3MPprojekt/pydenstat.git
cd pydenstat
python -m venv .venv
# activate the environment, then:
pip install -e ".[dev]"
```

Python 3.10 is the oldest supported version; please do not use newer features of the
language or the standard library.

You don't need a DenStat to contribute: everything runs against the built-in simulator.

```python
import denstat
dev = denstat.connect(simulate=True)
```

## Before a pull request

```sh
ruff check . && ruff format --check .
mypy
pytest
```

All three must pass; GitHub runs them on Linux with Python 3.10 to 3.14, and on Windows
and macOS with the oldest and the newest. The tests use the built-in simulator and need no
device. Tests marked `hardware` run only with a real DenStat with nothing but a dummy cell
connected, when `DENSTAT_PORT` is set.

- Add tests for what you change; coverage must stay above 85 %.
- Public functions and classes have docstrings in the NumPy style.
- Note user-visible changes under *Unreleased* in [CHANGELOG.md](CHANGELOG.md).
- Keep a pull request to one topic, with commit messages that say what changes, in the
  imperative ("Add …", "Fix …").

## Code rules

- **SPEC.md is the source of truth** for the protocol and API. If your change
  affects behaviour, update SPEC.md in the same pull request.
- SI units everywhere (V, A, s, Hz, Ω). Current sign follows IUPAC (anodic positive).
  AC amplitude is given as peak, not RMS.
- No `print()` in library code; use `logging` with the `denstat` logger.
- Keep dependencies minimal (pyserial, numpy, msgpack). Discuss new ones in an issue first.
- Safety: any exception or interrupt during a run must abort the run and turn the cell off.
- NumPy-style docstrings for public functions.
- Factory commands (message types 0xE0–0xFF) are not part of this driver. Pull requests that
  add them will not be accepted.

## Commits and sign-off

Keep pull requests focused on one change. Sign off each commit to certify the
[Developer Certificate of Origin](https://developercertificate.org/):

```bash
git commit -s -m "Add NPV recipe"
```

Pull requests are squash-merged, so the PR title becomes the commit message.
Write it in the imperative: "Add NPV recipe", "Fix range switching on LR".

## Licence

pydenstat is licensed under the [MIT + No Capture License (MITNC-1.1)](LICENSE). By contributing,
you agree that your contribution is licensed under the same terms.
