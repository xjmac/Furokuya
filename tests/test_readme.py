"""What README.md, CONTRIBUTING.md and docs/ say about the repository is true."""

import argparse
import re
from pathlib import Path
from unittest.mock import patch

import pytest

from furokuya import cli

ROOT = Path(__file__).resolve().parents[1]
DEVELOPMENT = (ROOT / "docs/DEVELOPMENT.md").read_text(encoding="utf-8")
COMMANDS = (ROOT / "docs/COMMANDS.md").read_text(encoding="utf-8")
DOCUMENTS = ["README.md", "CONTRIBUTING.md", *sorted(f"docs/{path.name}" for path in (ROOT / "docs").glob("*.md"))]


def test_the_file_tree_names_every_module_and_nothing_else():
    tree = DEVELOPMENT[DEVELOPMENT.index("Furokuya/\n"):DEVELOPMENT.index("## Tests")]
    named = set(re.findall(r"^│   [├└]── ([\w.-]+)", tree, re.M))
    package = ROOT / "furokuya"
    assert {path.name for path in package.glob("*.py")} - named <= {"__init__.py", "__main__.py"}
    assert [name for name in named if not (package / name).exists()] == []
    top = [name for line in re.findall(r"^[├└]── (.+?)  ", tree, re.M) for name in line.split(", ")]
    assert "docs/COMMANDS.md" in top and "install.sh" in top
    assert [name for name in top if not (ROOT / name).exists()] == []


def test_the_table_has_every_option_of_the_command_line():
    seen = []
    with patch.object(argparse.ArgumentParser, "parse_args", lambda self, _args=None: seen.append(self) or 1 / 0):
        with pytest.raises(ZeroDivisionError):
            cli.main([])
    options = {option for action in seen[0]._actions for option in action.option_strings} - {"-h", "--help"}
    table = COMMANDS[COMMANDS.index("| Flag |"):COMMANDS.index("`--list`, `--daemon`, `--sync-vndb`")]
    named = {option for row in table.splitlines()[2:] if row for option in re.findall(r"(?<![\w-])--?[\w-]+", row.split("|")[1])}
    assert named == options


def _anchor(heading: str) -> str:
    return re.sub(r"[^\w -]", "", heading.strip().lower()).replace(" ", "-")


@pytest.mark.parametrize("name", DOCUMENTS)
def test_every_link_to_a_file_or_heading_leads_somewhere(name):
    document = ROOT / name
    text = document.read_text(encoding="utf-8")
    targets = re.findall(r"\]\((?!https?:)([^)\s]*)\)", text) + re.findall(r'(?:href|src)="(?!https?:)([^"]*)"', text)
    for target in targets:
        file, _, anchor = target.partition("#")
        path = (document.parent / file) if file else document
        assert path.exists(), target
        if anchor:
            headings = re.findall(r"^#+ (.+)$", path.read_text(encoding="utf-8"), re.M)
            assert anchor in map(_anchor, headings), target


def test_no_document_asks_for_a_virtual_display():
    """The suite has to run without one; ``xvfb-run`` is only an offer."""
    for name in ("docs/DEVELOPMENT.md", "CONTRIBUTING.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert text.index("\npython -m pytest tests/") < text.index("xvfb-run")
