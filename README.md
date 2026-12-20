# pydenstat

Open-source (MIT) Python driver for the **DenStat** isolated potentiostat/galvanostat.

> **Status: early development.** No hardware has been tested yet; everything runs against
> the built-in simulator. See [SPEC.md](SPEC.md) for the design and milestones.

```python
import denstat

cell = denstat.sim.RedoxCouple(E0=0.2)
with denstat.connect(simulate=denstat.SimConfig(cell=cell)) as dev:
    result = dev.run_blocking(denstat.CV(-0.2, 0.6, -0.2, scan_rate=0.1, n_cycles=2))

result.save("cv")  # cv.csv and cv.json
```

## Development

```sh
python -m venv .venv
# activate the environment, then:
pip install -e ".[dev]"
ruff check . && ruff format --check .
mypy
pytest
```
