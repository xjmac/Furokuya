"""install.sh: which source it takes, and entries that start Furokuya from a folder with special characters."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests._installer import SOURCE_URL, Computer


@pytest.fixture
def computer(tmp_path):
    made = Computer(tmp_path)
    yield made
    made.clean_up()


def test_a_piped_installer_does_not_install_what_lies_in_the_current_folder(computer):
    computer.serve_source(computer.source("published", app=True))
    for planted in ("furokuya", "assets"):
        (computer.tmp / "here" / planted).mkdir(parents=True)
    (computer.tmp / "here" / "json.py").write_text(f"open({str(computer.tmp / 'ran')!r}, 'w')\n", encoding="utf-8")
    (computer.tmp / "here" / "main").write_text("", encoding="utf-8")  # what bash calls a piped script
    result = computer.run(["bash"], data=computer.script.encode(), cwd=computer.tmp / "here")
    assert result.returncode == 0, result.stdout
    assert computer.versions() == {"published"} and not (computer.tmp / "ran").exists()
    assert any(SOURCE_URL in call for call in computer.calls("curl"))


def _exec_of(desktop: Path) -> list:
    """Exec= as the desktop entry specification says it is read."""
    value = re.search(r"^Exec=(.*)$", desktop.read_text(encoding="utf-8"), re.M).group(1)
    value = re.sub(r"\\(.)", lambda m: {"s": " ", "n": "\n", "t": "\t", "r": "\r", "\\": "\\"}[m.group(1)], value)
    words = []
    for quoted, plain in re.findall(r'"((?:[^"\\`$]|\\["`$\\])*)"|([^\s"\'\\><~|&;$*?#()`]+)', value):
        words.append(re.sub(r'\\(["`$\\])', r"\1", quoted) if quoted else plain)
    assert all("%" not in word.replace("%%", "") for word in words)
    return [word.replace("%%", "%") for word in words]


def _program_of(unit: Path) -> str:
    """The program ExecStart= starts, as systemd reads the line. It refuses some characters in the program itself."""
    line = re.search(r'^ExecStart=(/usr/bin/env )?"(.*)" --daemon$', unit.read_text(encoding="utf-8"), re.M)
    path = re.sub(r"\\(.)", r"\1", line.group(2)).replace("%%", "%")
    if line.group(1):
        path = path.replace("$$", "$")
    else:
        assert not set(path) & set("\"'\\*?[")
    if shutil.which("systemd-analyze"):
        checked = subprocess.run(
            ["systemd-analyze", "--user", "verify", str(unit)], capture_output=True, text=True, timeout=30,
            env={"PATH": os.environ["PATH"], "XDG_RUNTIME_DIR": str(unit.parent), "HOME": str(unit.parent)},
        )
        assert "furokuya.service: Unit configuration has fatal error" not in checked.stderr, checked.stderr
    return path


@pytest.mark.parametrize("home", ["home", "home dir", "user's $HOME [1]*", 'we"ird $HOME `x` 100% \\z é'])
def test_the_start_entries_name_the_launcher_in_any_folder(tmp_path, home):
    computer = Computer(tmp_path, home)
    (computer.home / "Desktop").mkdir()
    try:
        result = computer.install(computer.source("only", app=True))
        assert result.returncode == 0, result.stdout
        menu, desktop = computer.home / ".local/share/applications/furokuya.desktop", computer.home / "Desktop/furokuya.desktop"
        assert _exec_of(menu) == [str(computer.launcher)] and menu.read_bytes() == desktop.read_bytes()
        assert ("Exec=/" in menu.read_text()) is (home == "home")
        icon = re.search(r"^Icon=(.*)$", menu.read_text(encoding="utf-8"), re.M).group(1).replace("\\\\", "\\")
        assert Path(icon).is_file()
        if shutil.which("desktop-file-validate"):
            checked = subprocess.run(["desktop-file-validate", str(menu)], capture_output=True, text=True)
            assert "error" not in checked.stdout, checked.stdout
        assert _program_of(computer.unit) == str(computer.launcher)
        assert computer.start("--daemon").poll() is None
    finally:
        computer.clean_up()
