"""Makes the pages of the website from the Markdown files and examples of the project."""

import ast
import re
from pathlib import Path

from mkdocs.config.defaults import MkDocsConfig
from mkdocs.structure.files import File, Files

ROOT = Path(__file__).parent.parent
PAGES = {
    "README.md": "index.md",
    "SPEC.md": "specification.md",
    "CHANGELOG.md": "changelog.md",
    "CONTRIBUTING.md": "contributing.md",
}


def on_files(files: Files, config: MkDocsConfig) -> Files:
    """Add the generated pages."""
    pages = {
        page: _separate(_link((ROOT / name).read_text(encoding="utf-8"), config))
        for name, page in PAGES.items()
    }
    pages["examples.md"] = _examples()
    text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    pages["license.md"] = f"# License\n\n```text\n{text.rstrip()}\n```\n"
    for page, content in pages.items():
        files.append(File.generated(config, page, content=content))
    return files


def _link(text: str, config: MkDocsConfig) -> str:
    """Let links to files of the project lead to their pages."""
    targets = {**PAGES, "LICENSE": "license.md"}
    targets |= {f"examples/{p.name}": f"examples.md#{_anchor(p)}" for p in _scripts()}
    for name, page in targets.items():
        for link in (name, f"{config.repo_url}/blob/main/{name}"):
            text = text.replace(f"]({link})", f"]({page})")
    return text


def _separate(text: str) -> str:
    """Put an empty line before each list and table, which MkDocs needs and GitHub does not."""
    lines: list[str] = []
    code = False
    for line in text.splitlines():
        before = lines[-1] if lines else ""
        for block in (r"([-*]|\d+\.) ", r"\|"):
            starts = re.match(block, line) and not re.match(rf"{block}|\s|$", before)
            if starts and not code:
                lines.append("")
        if line.lstrip().startswith("```"):
            code = not code
        lines.append(line)
    return "\n".join(lines) + "\n"


def _scripts() -> list[Path]:
    return sorted((ROOT / "examples").glob("*.py"))


def _anchor(script: Path) -> str:
    return script.stem.replace("_", "-")


def _examples() -> str:
    """Show each example under its docstring."""
    parts = ["# Examples\n\nThey use the built-in simulator, unless `DENSTAT_PORT` names a device."]
    for script in _scripts():
        code = script.read_text(encoding="utf-8")
        tree = ast.parse(code)
        about = ast.get_docstring(tree) or ""
        if about:
            code = "\n".join(code.splitlines()[tree.body[0].end_lineno or 0 :])
        parts.append(
            f"## {script.name} {{ #{_anchor(script)} }}\n\n{about}\n\n"
            f"```python\n{code.strip()}\n```"
        )
    return "\n\n".join(parts) + "\n"
