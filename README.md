# pydenstat

Open-source (MIT) Python driver for the **DenStat** isolated potentiostat/galvanostat.

> **Status: early development.** Only the protocol codec exists so far; there is no
> usable device API yet. See [SPEC.md](SPEC.md) for the design and milestones.

## Development

```sh
python -m venv .venv
# activate the environment, then:
pip install -e ".[dev]"
ruff check . && ruff format --check .
mypy
pytest
```
