"""The examples and the code in the README must work as shown."""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
EXAMPLES = sorted((ROOT / "examples").glob("*.py"))
SNIPPETS = re.findall(r"```python\n(.*?)```", (ROOT / "README.md").read_text("utf-8"), re.S)

# One line of output that shows the example did what it claims
EXPECTED = {
    "ca_steps": r"Step 1 at 0.5 V ended with \d+",
    "custom_recipe": r"^(99|100)\.\d µC in \d\.\d s, reached: True\nChargeLimit\(",
    "custom_sequence": r"Cycle 2: turned around at 0\.[12]\d+ V",
    "cv": r"Anodic peak: .* at 0\.2[23]\d V\nCathodic peak: .* at 0\.1[67]\d V",
    "eis": r"Series resistance about (9\d|10\d) Ω, charge transfer about (99\d|100\d) Ω",
    "io_trigger": r"Trigger at 2\.00 s\n\d+ points, run completed",
    "mux_loop": r"Channel 3: peak current \d\d\.\d µA",
}


def run(code: list[str], cwd: Path) -> str:
    env = {k: v for k, v in os.environ.items() if k != "DENSTAT_PORT"}
    env["PYTHONUTF8"] = "1"
    command = [sys.executable, "-W", "error", *code]
    done = subprocess.run(
        command, cwd=cwd, env=env, capture_output=True, encoding="utf-8", timeout=60
    )
    assert done.returncode == 0, done.stderr
    assert done.stderr == ""
    return done.stdout


def test_all_examples_are_covered() -> None:
    assert {path.stem for path in EXAMPLES} == set(EXPECTED)
    assert len(SNIPPETS) == 5


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda path: path.stem)
def test_example(path: Path, tmp_path: Path) -> None:
    assert re.search(EXPECTED[path.stem], run([str(path)], tmp_path), re.M)


@pytest.mark.parametrize("snippet", SNIPPETS, ids=range(len(SNIPPETS)))
def test_readme(snippet: str, tmp_path: Path) -> None:
    run(["-c", snippet], tmp_path)
