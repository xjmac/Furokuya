"""Script and CLI edges: no git at import, the conversion scripts keep personal data private,
symlinked game paths still match shortcuts, and Luna is not installed over a running copy."""

import importlib
import os
import stat
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from vnpatchmanager import luna
from vnpatchmanager.luna import LunaError
from vnpatchmanager.non_steam_manager import NonSteamManager
from vnpatchmanager.shortcuts_vdf import (
    find_entry_by_exe,
    find_same_name_entries,
    load_shortcuts_vdf,
    write_shortcuts_vdf,
)


# ------------------------------------------------------------------ cli import


def test_importing_cli_does_not_run_git():
    sys.modules.pop("vnpatchmanager.cli", None)
    with patch("subprocess.run", side_effect=AssertionError("git ran at import")):
        cli = importlib.import_module("vnpatchmanager.cli")
    with patch("vnpatchmanager.cli.get_version", return_value="9.9.9"):
        assert cli.VERSION == "9.9.9"


def test_version_flag_reports_the_version(capsys):
    from vnpatchmanager import cli

    with patch("vnpatchmanager.cli.get_version", return_value="9.9.9"):
        with pytest.raises(SystemExit):
            cli.main(["--version"])
    assert "9.9.9" in capsys.readouterr().out


# ------------------------------------------------------------------ scripts


def test_convert_offline_writes_private_file_next_to_input(tmp_path, capsys):
    from scripts import convert_offline

    dump = tmp_path / "raw_licenses.txt"
    dump.write_text("AppID 900001\nAppID 900002\n")
    owned = {"900001": {"name": "Sample VN"}}
    with patch("vnpatchmanager.steam_scanner.SteamScanner.get_owned_games", return_value=owned):
        assert convert_offline.main(["--input", str(dump)]) == 0

    out = tmp_path / "my_steam_games.txt"
    assert out.read_text() == "Sample VN\n"
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    text = capsys.readouterr().out
    assert "paste" not in text.lower()
    assert "Sample VN" not in text


def test_convert_offline_unresolved_does_not_ask_to_paste_data(tmp_path, capsys):
    from scripts import convert_offline

    dump = tmp_path / "raw_licenses.txt"
    dump.write_text("AppID 900001\n")
    with patch("vnpatchmanager.steam_scanner.SteamScanner.get_owned_games", return_value={}):
        assert convert_offline.main(["--input", str(dump)]) == 1
    assert "paste" not in capsys.readouterr().out.lower()
    assert not (tmp_path / "my_steam_games.txt").exists()


def test_convert_steam_uses_the_steam_app_list_and_writes_private_file(tmp_path):
    from scripts import convert_steam

    assert convert_steam.APP_LIST_URL.startswith("https://api.steampowered.com/")
    dump = tmp_path / "raw_licenses.txt"
    dump.write_text("AppID 900001\n")
    response = MagicMock()
    response.json.return_value = {"applist": {"apps": [{"appid": 900001, "name": "Sample VN"}]}}
    with patch.object(convert_steam.requests, "get", return_value=response) as get:
        assert convert_steam.main(["--input", str(dump)]) == 0
    assert get.call_args.args[0] == convert_steam.APP_LIST_URL
    out = tmp_path / "my_steam_games.txt"
    assert out.read_text() == "Sample VN\n"
    assert stat.S_IMODE(out.stat().st_mode) == 0o600


# ------------------------------------------------------------------ symlinked exe


def _linked_game(tmp_path: Path):
    real = tmp_path / "games" / "SampleVN"
    real.mkdir(parents=True)
    (real / "Sample.exe").write_bytes(b"MZ")
    link = tmp_path / "links" / "SampleVN"
    link.parent.mkdir()
    os.symlink(real, link)
    return real, link


def test_exact_exe_match_follows_symlinks(tmp_path):
    real, link = _linked_game(tmp_path)
    shortcuts = {"0": {"AppName": "Sample VN", "Exe": f'"{link / "Sample.exe"}"'}}
    assert find_entry_by_exe(shortcuts, str(real / "Sample.exe")) == "0"
    assert find_same_name_entries(shortcuts, "Sample VN", str(real / "Sample.exe")) == []


def test_register_updates_the_shortcut_that_uses_a_symlinked_path(tmp_path):
    real, link = _linked_game(tmp_path)
    steam_root = tmp_path / "Steam"
    path = steam_root / "userdata" / "10001" / "config" / "shortcuts.vdf"
    path.parent.mkdir(parents=True)
    write_shortcuts_vdf(path, {"shortcuts": {"0": {
        "appid": -100, "AppName": "Sample VN", "Exe": f'"{link / "Sample.exe"}"',
        "LaunchOptions": "-x", "LastPlayTime": 1700000000,
    }}})
    scanner = MagicMock()
    scanner.bundled_db = {}
    manager = NonSteamManager(steam_root=steam_root, vndb_scanner=scanner, cover_manager=MagicMock())

    ok, msg, _ = manager.register_non_steam_game(real, "Sample VN", custom_artwork={"portrait": None})

    assert ok, msg
    entries = load_shortcuts_vdf(path)["shortcuts"]
    assert list(entries) == ["0"]
    assert entries["0"]["LaunchOptions"] == "-x"
    assert entries["0"]["LastPlayTime"] == 1700000000


def test_remove_matches_a_symlinked_exe(tmp_path):
    real, link = _linked_game(tmp_path)
    steam_root = tmp_path / "Steam"
    path = steam_root / "userdata" / "10001" / "config" / "shortcuts.vdf"
    path.parent.mkdir(parents=True)
    write_shortcuts_vdf(path, {"shortcuts": {"0": {
        "appid": -100, "AppName": "Sample VN", "Exe": f'"{link / "Sample.exe"}"',
    }}})
    scanner = MagicMock()
    scanner.bundled_db = {}
    manager = NonSteamManager(steam_root=steam_root, vndb_scanner=scanner, cover_manager=MagicMock())

    ok, _msg = manager.remove_non_steam_game("Sample VN", exe_path=str(real / "Sample.exe"))

    assert ok
    assert load_shortcuts_vdf(path)["shortcuts"] == {}


# ------------------------------------------------------------------ install while running


def test_install_luna_refuses_while_luna_runs(tmp_path):
    with patch("vnpatchmanager.luna.luna_is_running", return_value=True), \
         patch("vnpatchmanager.luna.requests.get") as get:
        with pytest.raises(LunaError, match="running"):
            luna.install_luna(share_dir=tmp_path / "share")
    get.assert_not_called()
