# Contributing to pydenstat

Thank you for helping. Bug reports, questions and merge requests are welcome on
[GitLab](https://gitlab.com/3mpprojekt/pydenstat).

## Reporting a problem

Open an [issue](https://gitlab.com/3mpprojekt/pydenstat/-/issues) and include:

- the versions of pydenstat (`denstat.__version__`), Python and the operating system;
- the firmware version and variant (`dev.info.fw_version`, `dev.info.variant`) if a device is
  involved, or whether it happens with `simulate=True`;
- a short script that shows the problem, and the full traceback.

Please report security problems, e.g. with the checks of signed calibrations or firmware,
privately to the maintainers instead of in a public issue.

## Setting up

```sh
git clone https://gitlab.com/3mpprojekt/pydenstat.git
cd pydenstat
python -m venv .venv
# activate the environment, then:
pip install -e ".[dev]"
```

Python 3.10 is the oldest supported version; please do not use newer features of the
language or the standard library.

## Before a merge request

```sh
ruff check . && ruff format --check .
mypy
pytest
```

All three must pass; the pipeline runs them on Python 3.10 to 3.14, and on Windows for the
default branch. The tests use the built-in simulator and need no device. Tests marked
`hardware` run only with a real DenStat with nothing but a dummy cell connected, when
`DENSTAT_PORT` is set.

- Add tests for what you change; coverage must stay above 85 %.
- Public functions and classes have docstrings in the NumPy style.
- Note user-visible changes under *Unreleased* in [CHANGELOG.md](CHANGELOG.md).
- Keep a merge request to one topic, with commit messages that say what changes, in the
  imperative ("Add …", "Fix …").

## Protocol changes

[SPEC.md](SPEC.md) defines the protocol between the computer and the device, and the API. A
change to the protocol is made in SPEC.md first, then in the simulator (`denstat.sim`), then in
the driver, so that everything stays testable without hardware. The firmware follows SPEC.md;
please open an issue to discuss a protocol change before you implement it.

## Licence

pydenstat is licensed under the [MIT + No Capture License (MITNC-1.1)](LICENSE). By contributing,
you agree that your contribution is licensed under the same terms.
