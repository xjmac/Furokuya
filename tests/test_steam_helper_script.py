"""scripts/add_to_steam.py run the way uninstall.sh and the user run it: as a file, from anywhere."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import vdf

from vnpatchmanager.shortcuts_vdf import load_shortcuts_vdf

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture
def install(tmp_path) -> Path:
    """An install folder holding the helper and the package."""
    root = tmp_path / "home" / ".local" / "share" / "vnpm"
    shutil.copytree(REPO / "scripts", root / "scripts")
    shutil.copytree(REPO / "vnpatchmanager", root / "vnpatchmanager", ignore=shutil.ignore_patterns("__pycache__"))
    return root


def _run(install: Path, *args: str, python_args=()) -> subprocess.CompletedProcess:
    home = install.parents[2]
    env = {"HOME": str(home), "PATH": os.environ["PATH"], "PYTHONDONTWRITEBYTECODE": "1"}
    script = install / "scripts" / "add_to_steam.py"
    return subprocess.run(
        [sys.executable, *python_args, str(script), *args],
        cwd=home, env=env, capture_output=True, text=True, timeout=60,
    )


def _profile(install: Path, account: str) -> Path:
    config = install.parents[2] / ".local" / "share" / "Steam" / "userdata" / account / "config"
    config.mkdir(parents=True, exist_ok=True)
    return config


def test_helper_finds_its_own_package_without_pythonpath(install):
    result = _run(install, "--steam-running")
    # An import error also exits 1, so "not running" needs a clean run.
    assert (result.returncode, result.stderr) == (1, "")


def test_a_helper_that_cannot_work_never_answers_yes_or_no(install):
    # -S hides site-packages, so the vdf package is missing.
    for args in (("--steam-running",), ("--remove", "/x/vnpm"), ("--clear-luna", "/x/luna-launch")):
        result = _run(install, *args, python_args=("-S",))
        assert result.returncode == 3, (args, result.stdout, result.stderr)
        assert "could not run" in result.stderr


def test_a_failed_steam_check_is_not_an_answer(install):
    (install / "vnpatchmanager" / "steam_guard.py").open("a", encoding="utf-8").write(
        "\n\ndef is_steam_running(**_kw):\n    raise PermissionError('no access')\n"
    )
    assert _run(install, "--steam-running").returncode == 3


# ------------------------------------------------------------------ uninstall: every profile


def _entry(name: str, exe: str, **extra) -> dict:
    return {"AppName": name, "Exe": exe, **extra}


def test_all_profiles_removes_only_entries_that_start_this_launcher(install):
    launcher = install / "bin" / "vnpm"
    launcher.parent.mkdir()
    launcher.write_text("#!/bin/sh\n", encoding="utf-8")
    link = install.parents[2] / ".local" / "bin" / "vnpm"
    link.parent.mkdir()
    link.symlink_to(launcher)
    app_id = 0x80000001
    others = [
        _entry("VN Patch Manager", '"/home/user/other/vnpm"'),
        _entry("Edited", '"/usr/bin/true"', appid=app_id - 0x100000000),
        _entry("Longer", f'"{launcher}-old"'),
    ]
    first, second = _profile(install, "10001"), _profile(install, "10002")
    entries = [others[0], _entry("VN Patch Manager", f'"{launcher}"', appid=app_id - 0x100000000), *others[1:]]
    (first / "shortcuts.vdf").write_bytes(vdf.binary_dumps({"shortcuts": {str(i): e for i, e in enumerate(entries)}}))
    (second / "shortcuts.vdf").write_bytes(vdf.binary_dumps({"shortcuts": {"0": {"appname": "Mine", "exe": str(link)}}}))
    art = first / "grid" / f"{app_id}p.jpg"
    art.parent.mkdir()
    art.write_bytes(b"vnpm art")
    (first / "grid" / "900001p.jpg").write_bytes(b"other art")

    result = _run(install, "--remove", str(launcher), "--all-profiles")

    assert result.returncode == 0, result.stdout + result.stderr
    assert list(load_shortcuts_vdf(first / "shortcuts.vdf")["shortcuts"].values()) == others
    assert load_shortcuts_vdf(second / "shortcuts.vdf")["shortcuts"] == {}
    # "Edited" has the same id, so the art is its art too.
    assert sorted(path.name for path in (first / "grid").iterdir()) == [f"{app_id}p.jpg", "900001p.jpg"]


def test_all_profiles_reports_a_shortcut_it_could_not_remove(install):
    launcher = install / "bin" / "vnpm"
    with_arguments, damaged = _profile(install, "10001"), _profile(install, "10002")
    data = vdf.binary_dumps({"shortcuts": {"0": _entry("Mine", f'"{launcher}" --list')}})
    (with_arguments / "shortcuts.vdf").write_bytes(data)
    (damaged / "shortcuts.vdf").write_bytes(b"\x00broken" + f'"{launcher}"'.encode())

    result = _run(install, "--remove", str(launcher), "--all-profiles")

    assert result.returncode == 1
    assert result.stdout.count("may still have a shortcut") == 2
    assert (with_arguments / "shortcuts.vdf").read_bytes() == data


def test_plain_remove_still_changes_only_the_active_profile(install):
    launcher = install / "bin" / "vnpm"
    for account in ("10001", "10002"):
        data = {"shortcuts": {"0": _entry("VN Patch Manager", f'"{launcher}"')}}
        (_profile(install, account) / "shortcuts.vdf").write_bytes(vdf.binary_dumps(data))
    before = (_profile(install, "10002") / "shortcuts.vdf").read_bytes()
    result = _run(install, "--remove", str(launcher))
    assert "Could not tell which Steam account" in result.stdout
    assert (_profile(install, "10002") / "shortcuts.vdf").read_bytes() == before
