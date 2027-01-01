"""After a crash between the two renames the only copy of the game is ``.furokuya-old``: every way in must find it."""

import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest
import vdf

from tests._games import (
    APP_ID,
    apply,
    cut_off_between_the_renames,
    leftovers,
    make_game,
    make_patch,
    make_steam_game,
    snapshot,
    steam_restore,
)
from tests._library import listed
from tests._window import open_window, pump
from furokuya.backup_manager import BackupManager
from furokuya.gui import dialogs, jobs
from furokuya.service import FurokuyaService
from furokuya.patch_execution import PatchExecutionEngine
from furokuya.steam_scanner import SteamScanner


def _scan(steam_root: Path) -> dict:
    with patch.object(SteamScanner, "get_steam_root", return_value=steam_root):
        return SteamScanner.get_installed_games()


def _add_shortcut(steam_root: Path, exe: Path) -> None:
    config = steam_root / "userdata" / "123" / "config"
    config.mkdir(parents=True)
    entry = {"appid": 4000000001, "AppName": "Other VN", "Exe": f'"{exe}"', "StartDir": f'"{exe.parent}"'}
    entry["appid"] -= 1 << 32
    (config / "shortcuts.vdf").write_bytes(vdf.binary_dumps({"shortcuts": {"0": entry}}))


# ------------------------------------------------------------ the library scan


def test_a_scan_puts_the_game_back(tmp_path):
    game = make_steam_game(tmp_path)
    before = snapshot(game)
    cut_off_between_the_renames(game)
    games = _scan(tmp_path / "Steam")
    assert games[APP_ID]["is_installed"] is True and games[APP_ID]["path"] == game
    assert snapshot(game) == before
    # The unfinished stage is of no use and goes with the next patch or restore.
    assert leftovers(game.parent) == [".SampleVN.furokuya-stage-cut"]


def test_a_scan_puts_back_a_game_that_steam_reaches_through_a_link(tmp_path):
    link = make_steam_game(tmp_path)
    real = tmp_path / "Other drive" / "SampleVN"
    real.parent.mkdir()
    link.rename(real)
    link.symlink_to(real)
    cut_off_between_the_renames(real)
    assert _scan(tmp_path / "Steam")[APP_ID]["is_installed"] is True
    assert (link / "game.exe").read_bytes() == b"ORIGINAL-EXE"
    assert link.is_symlink() and not real.is_symlink()


def test_a_scan_replaces_the_empty_folder_steam_made(tmp_path):
    game = make_steam_game(tmp_path)
    before = snapshot(game)
    cut_off_between_the_renames(game)
    (game / "data").mkdir(parents=True)
    _scan(tmp_path / "Steam")
    assert snapshot(game) == before


def test_a_scan_puts_back_a_non_steam_game(tmp_path):
    make_steam_game(tmp_path)
    other = make_game(tmp_path / "Own")
    _add_shortcut(tmp_path / "Steam", other / "game.exe")
    before = _scan(tmp_path / "Steam")
    cut_off_between_the_renames(other)
    assert _scan(tmp_path / "Steam") == before
    assert (other / "game.exe").read_bytes() == b"ORIGINAL-EXE"


@pytest.mark.parametrize("finished", [True, False])
def test_a_scan_leaves_the_slow_and_the_unclear_cases_to_the_next_action(tmp_path, finished):
    game = make_steam_game(tmp_path)
    old = game.with_name(".SampleVN.furokuya-old")
    old.mkdir()
    (old / "game.exe").write_bytes(b"OLD")
    if finished:
        (game / BackupManager.SWAP_MARKER_NAME).write_text("")
    before = snapshot(game.parent)
    assert _scan(tmp_path / "Steam")[APP_ID]["is_installed"] is True
    assert snapshot(game.parent) == before


# Holds the lock of the game until its input is closed.
_HOLDER = """
import sys
from furokuya.install_lock import install_lock
with install_lock(sys.argv[1]):
    print("ready", flush=True)
    sys.stdin.read()
"""


@pytest.mark.parametrize("shortcut", [False, True])
def test_a_scan_does_not_wait_for_or_touch_a_swap_of_another_process(tmp_path, shortcut):
    game = make_steam_game(tmp_path)
    if shortcut:
        game = make_game(tmp_path / "Own")
        _add_shortcut(tmp_path / "Steam", game / "game.exe")
    listed = _scan(tmp_path / "Steam")
    cut_off_between_the_renames(game)
    holder = subprocess.Popen(
        [sys.executable, "-c", _HOLDER, str(game)],
        cwd=Path(__file__).resolve().parents[1], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    )
    try:
        assert holder.stdout.readline() == "ready\n"
        start = time.monotonic()
        assert _scan(tmp_path / "Steam") == listed
        assert time.monotonic() - start < 2
        assert not game.exists()
    finally:
        holder.communicate(timeout=10)
    _scan(tmp_path / "Steam")
    assert game.is_dir()


def test_a_game_that_cannot_be_put_back_stays_in_the_list(tmp_path, caplog):
    game = make_steam_game(tmp_path)
    cut_off_between_the_renames(game)
    with patch("os.replace", side_effect=PermissionError(13, "Permission denied")):
        assert _scan(tmp_path / "Steam")[APP_ID]["is_installed"] is True
    assert "Could not put SampleVN back" in caplog.text
    assert leftovers(game.parent)


def test_a_game_that_is_really_gone_is_not_installed(tmp_path):
    game = make_steam_game(tmp_path)
    game.rename(tmp_path / "elsewhere")
    assert _scan(tmp_path / "Steam")[APP_ID]["is_installed"] is False


# ------------------------------------------------------------ the actions


def _act(action: str, tmp_path: Path, game: Path) -> bool:
    if action == "patch":
        return apply(tmp_path, game, make_patch(tmp_path / "two", {"game.exe": b"PATCH-2"}))
    if action == "restore":
        return BackupManager.restore_backup(game, lambda _line: None)
    return steam_restore(game)


@pytest.mark.parametrize("action, exe", [
    ("patch", b"PATCH-2"), ("restore", b"ORIGINAL-EXE"), ("steam restore", b"PATCH-1"),
])
def test_an_action_puts_the_game_back_first(tmp_path, action, exe):
    game = make_game(tmp_path)
    (game / "save").mkdir()
    (game / "save" / "slot1.sav").write_bytes(b"MINE")
    assert apply(tmp_path, game, make_patch(tmp_path / "one", {"game.exe": b"PATCH-1"})) is True
    cut_off_between_the_renames(game)
    assert _act(action, tmp_path, game) is True
    # Restore via Steam leaves the files that Steam itself repairs.
    assert (game / "game.exe").read_bytes() == exe
    assert (game / "data" / "script.dat").read_bytes() == b"ORIGINAL-SCRIPT"
    assert (game / "save" / "slot1.sav").read_bytes() == b"MINE"
    assert leftovers(tmp_path) == []


def test_a_game_without_its_folder_is_listed_and_can_be_restored(tmp_path):
    game = make_steam_game(tmp_path)
    assert apply(tmp_path, game, make_patch(tmp_path, {"game.exe": b"PATCH"})) is True
    cut_off_between_the_renames(game)
    service = FurokuyaService()
    with patch.object(SteamScanner, "get_steam_root", return_value=tmp_path / "Steam"), \
         patch.object(service, "_include_in_library", return_value=True):
        found = listed(service)[APP_ID]
        assert found["status_info"]["is_installed"] is True
        cut_off_between_the_renames(game)
        result = service.restore_backup(APP_ID, found)
    assert result["success"] is True, result
    assert (game / "game.exe").read_bytes() == b"ORIGINAL-EXE"


@pytest.mark.parametrize("action", ["run_patch", "run_rollback", "run_steam_restore"])
def test_the_window_does_not_call_such_a_game_uninstalled(tmp_path, action):
    game = make_game(tmp_path)
    assert apply(tmp_path, game, make_patch(tmp_path / "one", {"game.exe": b"PATCH-1"})) is True
    record = {"name": "Sample VN", "path": str(game), "is_installed": True, "steam_app_id": APP_ID}
    args = (make_patch(tmp_path / "two", {"game.exe": b"PATCH-2"}),) if action == "run_patch" else ()
    with open_window() as app, patch.object(PatchExecutionEngine, "_spawn_steam_validate", return_value=True):
        cut_off_between_the_renames(game)
        getattr(app, action)(record, *args)
        assert dialogs.open_dialogs(app) == []
        pump(app, lambda: not jobs.running(app))
        assert "installed" not in app.lbl_status.cget("text")
    assert game.is_dir() and leftovers(tmp_path) == []
