"""Print the section of a version in CHANGELOG.md, for its release: release_notes.py 0.2.0."""

import re
import sys
from pathlib import Path


def notes_of(version: str, changelog: str) -> str:
    """Return the text under ``## <version>``, or "" if there is none."""
    pattern = rf"^## {re.escape(version)}(?=\s)[^\n]*\n(.*?)(?=^## |\Z)"
    found = re.search(pattern, changelog, re.MULTILINE | re.DOTALL)
    if found is None:
        return ""
    # GitHub shows line breaks within a paragraph of a release, unlike in a file
    return re.sub(r"(?<=\S)\n +(?=[^\s*-])", " ", found[1].strip())


def main() -> None:
    """Print the notes of the version given as argument."""
    text = (Path(__file__).parent.parent / "CHANGELOG.md").read_text(encoding="utf-8")
    notes = notes_of(sys.argv[1], text)
    if not notes:
        raise SystemExit(f"CHANGELOG.md has no section for {sys.argv[1]}")
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    sys.stdout.write(f"{notes}\n")


if __name__ == "__main__":
    main()
