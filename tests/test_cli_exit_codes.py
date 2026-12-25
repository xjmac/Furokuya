"""A script can rely on the exit code, and a typing mistake never opens the window."""

import os
import subprocess
import sys
import tkinter
from pathlib import Path
from unittest.mock import patch

import pytest

from vnpatchmanager import cli, patch_repository
from vnpatchmanager.config_manager import ConfigManager
from vnpatchmanager.ipc_service import EXIT_NO_SOCKET
from vnpatchmanager.steam_scanner import SteamScanner
from vnpatchmanager.vndb_scanner import VNDBScanner

OWNED = {"900001": {"name": "Sample VN", "path": "", "is_installed": False}}


def _code(*argv):
    with patch("vnpatchmanager.gui.VNPatchManagerApp", side_effect=AssertionError("the window opened")):
        try:
            cli.main(list(argv))
        except SystemExit as ended:
            return ended.code
    return 0


@pytest.mark.parametrize(
    "argv",
    [
        ["--output-file", "names.txt"],
        ["-o", "names.txt"],
        ["--output-file", "names.txt", "--list"],
        ["--export-licenses", ""],
        ["--export-licenses", " "],
        ["--export-licenses", "dump.txt", "--output-file", ""],
        ["--list", "--sync-vndb"],
        ["--daemon", "--list"],
        ["--service", "--export-licenses"],
        ["--lst"],
        ["list"],
        [""],
    ],
)
def test_a_mistake_is_said_and_starts_nothing(argv, capsys, monkeypatch):
    monkeypatch.setattr("vnpatchmanager.ipc_service.run_ipc_server", lambda: pytest.fail("the daemon started"))
    assert _code(*argv) == 2
    captured = capsys.readouterr()
    assert "error:" in captured.err and captured.out == ""


@pytest.mark.parametrize(("worked", "code"), [(True, 0), (False, 1)])
def test_sync(worked, code, capsys):
    with patch.object(VNDBScanner, "sync_vndb_snapshot", return_value=worked):
        assert _code("--sync-vndb") == code
    captured = capsys.readouterr()
    assert ("sync failed" in captured.err) is not worked
    assert "failed" not in captured.out


@pytest.fixture
def patches(tmp_path):
    folder = tmp_path / "patches"
    (folder / "locked").mkdir(parents=True)
    ConfigManager().update_and_save({"mode": "local", "local_path": str(folder)})
    with patch.object(SteamScanner, "get_owned_games", return_value=OWNED), \
            patch.object(VNDBScanner, "get_cached_vns", return_value={"900001": {"is_vn": True}}):
        yield folder


def test_list(patches, capsys):
    assert _code("--list") == 0
    assert "Sample VN" in capsys.readouterr().out


def test_list_without_a_patch_folder_in_the_settings_is_no_failure(patches):
    ConfigManager().update_and_save({"local_path": ""})
    assert _code("--list") == 0


def test_list_when_the_patch_folder_is_missing(patches, capsys):
    """An SD card that is not in its reader: the patches are unknown, not gone."""
    patches.rename(patches.with_name("elsewhere"))
    assert _code("--list") == cli.EXIT_PATCH_FOLDER_UNREADABLE == 3
    out = capsys.readouterr().out
    assert "Sample VN" in out and "was not found" in out


def test_list_when_a_part_cannot_be_read(patches, monkeypatch):
    listing = patch_repository._LocalPatchSource.list_children

    def list_children(self, path):
        if path.name == "locked":
            raise PermissionError(13, "Permission denied", str(path))
        return listing(self, path)

    monkeypatch.setattr(patch_repository._LocalPatchSource, "list_children", list_children)
    assert _code("--list") == 3


def test_list_when_the_scan_breaks(patches, monkeypatch, capsys):
    monkeypatch.setattr(patch_repository.PatchRepository, "_scan_local", lambda self: 1 / 0)
    assert _code("--list") == 3
    assert "Sample VN" in capsys.readouterr().out


def test_list_without_steam(capsys):
    assert _code("--list") == 1
    assert "Steam was not found" in capsys.readouterr().err


def test_the_window_still_opens_without_a_mode():
    with patch("vnpatchmanager.gui.VNPatchManagerApp") as window, \
            patch("customtkinter.set_appearance_mode"), patch("customtkinter.set_default_color_theme"):
        cli.main(["--debug"])
    window.return_value.mainloop.assert_called_once()


def test_errors_go_to_the_error_stream(capsys):
    with patch.dict("sys.modules", {"customtkinter": None}):
        with pytest.raises(SystemExit) as ended:
            cli.main([])
    assert ended.value.code == 1
    captured = capsys.readouterr()
    assert "Could not launch GUI" in captured.err and captured.out == ""


# ------------------------------------------------------------ no display


@pytest.mark.parametrize("display", [None, ":987"])
def test_the_window_without_a_display_says_so_in_one_line(tmp_path, display):
    env = {key: value for key, value in os.environ.items() if key not in ("DISPLAY", "WAYLAND_DISPLAY")}
    if display:
        env["DISPLAY"] = display  # there is none with that number
    done = subprocess.run(
        [sys.executable, "-m", "vnpatchmanager"], env=env, cwd=Path(__file__).parents[1],
        capture_output=True, text=True, timeout=60,
    )
    said = [line for line in done.stderr.splitlines() if " [INFO] " not in line]
    assert done.returncode == 1 and done.stdout == ""
    assert len(said) == 1 and "no display" in said[0] and "--daemon" in said[0] and "--list" in said[0]


def test_another_fault_of_the_window_is_not_blamed_on_the_display():
    with patch("vnpatchmanager.gui.VNPatchManagerApp", side_effect=tkinter.TclError("bad option")):
        with pytest.raises(tkinter.TclError, match="bad option"):
            cli.main([])


# ------------------------------------------------------------------ a home folder that cannot be used


def _vnpm(home: Path, *argv: str) -> subprocess.CompletedProcess:
    env = {"HOME": str(home), "PATH": os.environ["PATH"], "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
    return subprocess.run(
        [sys.executable, "-m", "vnpatchmanager", *argv], env=env, cwd=home.parent, capture_output=True, text=True, timeout=60
    )


@pytest.mark.parametrize("argv", [["--list"], ["--sync-vndb"], []], ids=["list", "sync", "window"])
@pytest.mark.parametrize("fault", ["home is a file", "cache is a file"])
def test_a_home_folder_that_cannot_be_used_is_said_in_one_line(tmp_path, argv, fault):
    home = tmp_path / "home"
    if fault == "home is a file":
        home.write_text("", encoding="utf-8")
    else:
        home.mkdir()
        (home / ".cache").write_text("", encoding="utf-8")
    result = _vnpm(home, *argv)
    assert result.returncode == cli.EXIT_NO_USER_FOLDER == EXIT_NO_SOCKET, result.stderr
    assert result.stdout == ""
    assert len(result.stderr.splitlines()) == 1 and str(home / ".cache" / "vnpatchmanager") in result.stderr


def test_the_window_needs_the_folder_of_the_pictures_too(tmp_path):
    home = tmp_path / "home"
    covers = home / ".cache" / "vnpatchmanager" / "covers"
    covers.parent.mkdir(parents=True)
    covers.write_text("", encoding="utf-8")
    result = _vnpm(home)
    assert result.returncode == cli.EXIT_NO_USER_FOLDER, result.stderr
    assert len(result.stderr.splitlines()) == 1 and str(covers) in result.stderr
    assert _vnpm(home, "--list").returncode == 1  # no Steam here; the list needs no pictures
