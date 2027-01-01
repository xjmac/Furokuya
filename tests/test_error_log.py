"""The error log of a game: what is recorded, and what is taken out."""

import os
import signal
import time
from pathlib import Path

import pytest

from tests._games import APP_ID
from tests.test_game_starter import start, steam  # noqa: F401
from tests.test_proton_change import root  # noqa: F401
from furokuya import error_log, game_starter
from furokuya.error_log import Cleaner

HOME = "/home/" + "sakura"  # invented, which the privacy check cannot know
OTHER = "/home/" + "another"
CARD, DRIVE = "/run/media/" + "deck/SD card", "/mnt/" + "My drive"
GAME = f"{HOME}/.steam/steam/steamapps/common/Sample Lantern"
SHOW = 'printf "%s|%s" "$PROTON_LOG" "$PROTON_LOG_DIR"'


# ------------------------------------------------------------ one start is recorded


def test_only_the_next_start_is_recorded(tmp_path):
    game_starter.change(APP_ID, {"TZ": "Asia/Tokyo"}, tmp_path)
    game_starter.record(APP_ID, True, tmp_path)
    assert game_starter.recording(APP_ID, tmp_path) and game_starter.log_folder(APP_ID, tmp_path).is_dir()
    game = ("sh", "-c", SHOW + '; printf "|$TZ"')
    assert start(tmp_path, *game, SteamAppId=APP_ID).stdout == f"1|{game_starter.log_folder(APP_ID, tmp_path)}|Asia/Tokyo"
    assert not game_starter.recording(APP_ID, tmp_path)
    assert start(tmp_path, *game, SteamAppId=APP_ID).stdout == "||Asia/Tokyo"


def test_a_recording_lasts_until_the_last_program_of_the_start_has_ended(tmp_path):
    """A launcher can end while the game it opened goes on."""
    game_starter.record(APP_ID, True, tmp_path)
    assert not game_starter.being_recorded(APP_ID, tmp_path)
    pid = int(start(tmp_path, "sh", "-c", "sleep 60 >/dev/null 2>&1 & echo $!", SteamAppId=APP_ID).stdout)
    log = game_starter.log_folder(APP_ID, tmp_path) / f"steam-{APP_ID}.log"
    log.write_text("x")
    try:
        assert game_starter.being_recorded(APP_ID, tmp_path) and not game_starter.being_recorded("900002", tmp_path)
        error_log.forget(APP_ID, tmp_path)
        assert log.exists()
    finally:
        os.kill(pid, signal.SIGKILL)
    deadline = time.monotonic() + 10
    while game_starter.being_recorded(APP_ID, tmp_path) and time.monotonic() < deadline:
        time.sleep(0.02)
    error_log.forget(APP_ID, tmp_path)
    assert not log.exists()


def test_the_starter_is_needed_while_it_has_something_to_do(tmp_path):
    assert not game_starter.needed(APP_ID, tmp_path)
    game_starter.record(APP_ID, True, tmp_path)
    assert game_starter.needed(APP_ID, tmp_path) and game_starter.settings(APP_ID, tmp_path) == {}
    game_starter.record(APP_ID, False, tmp_path)
    assert not game_starter.needed(APP_ID, tmp_path)


def write_log(text="Proton: sample\n", name=f"steam-{APP_ID}.log"):
    folder = game_starter.log_folder(APP_ID)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text)
    return folder / name


def test_the_newest_log_counts_also_one_of_the_user(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert error_log.recorded(APP_ID, False) is None
    mine, own = write_log(), tmp_path / f"steam-{APP_ID}.log"
    own.write_text("x")
    os.utime(own, (1000, 1000))
    assert error_log.recorded(APP_ID, False)[::2] == (mine, True)
    os.utime(mine, (900, 900))
    assert error_log.recorded(APP_ID, False)[::2] == (own, False)
    error_log.forget(APP_ID)
    assert not mine.exists() and own.exists()
    shortcut = tmp_path / f"steam-{(int(APP_ID) << 32) + 0x02000000}.log"
    shortcut.write_text("x")
    assert error_log.recorded(APP_ID, True).path == shortcut


# ------------------------------------------------------------ what is taken out


@pytest.fixture(scope="module")
def clean():
    return Cleaner(
        ["sakura", "Jo", "deck", "Aoi 桜", "Sam Sample"], ["76561197960266729", "1001"],
        [Path(GAME), Path("/games/VN/Title"), Path(f"{HOME}/.steam/steam/steamapps/compatdata/900001")], [Path(HOME), Path("/games/VN")],
    )


@pytest.mark.parametrize("line, left", [
    (f"['{GAME}/game.exe', 'run']", "['removed/game.exe', 'run']"),
    (r'L"Z:\\home\\sakura\\.steam\\steam\\steamapps\\common\\Sample Lantern\\movie\\op.wmv" at 1', r'L"removed\\movie\\op.wmv" at 1'),
    (r'L"z:\\games\\vn\\title\\op.wmv" L"Z:\\games\\VN\\Another\\a b.wmv" x', r'L"removed\\op.wmv" L"removed" x'),
    (f"{HOME}/.steam/steam/steamapps/compatdata/900001/pfx/drive_c/x.dll", "removed/pfx/drive_c/x.dll"),
    # a folder that only starts with the same name
    (f'"{GAME} 2/secret"', '"removed"'),
    (f'"{HOME}/Tom\'s Games (old), new/x" ok', '"removed" ok'),
    (f"['{HOME}/Tom's things/x', 'y']", "['removed', 'y']"),
    (f"open {HOME}/My secret folder/file.c:12: no", "open removed:12: no"),
    (f"PATH={HOME}/bin:/usr/bin:{OTHER}/My tools:/bin", "PATH=removed:/usr/bin:removed:/bin"),
    (f"{CARD}/x", "removed"), (f"{DRIVE}/x", "removed"), ("/var" + f"{HOME} x/z", "removed"),
    (f"file://{HOME}/a%20b", "file://removed"), ('LOG="$HOME/my logs/x" "~/private"', 'LOG="removed" "removed"'),
    ("user SAKURA, SakuraPC, Jo, Jolly, Sam Sample", "user removed, removedPC, removed, Jolly, removed"),
    ("the Steam Deck of deck", "the Steam Deck of deck"),
    ("76561197960266729 1001 21001 [U:1:1001] 76561198000000000", "removed removed 21001 removed removed"),
    ("userdata/77/x someone@example.com", "userdata/removed/x removed"),
    ('name L"Aoi \\x685c" Aoi 桜', 'name L"removed" removed'),
    (r"C:\\users\\steamuser\\Documents /usr/lib/wine 10.0.19045", r"C:\\users\\steamuser\\Documents /usr/lib/wine 10.0.19045"),
])
def test_names_and_folders_are_taken_out(clean, line, left):
    assert clean(line) == left
    assert clean(f"a\n{line}\nb\n") == f"a\n{left}\nb\n"


def test_what_this_computer_knows_is_taken_out(tmp_path, steam, monkeypatch):  # noqa: F811
    monkeypatch.setattr(error_log.socket, "gethostname", lambda: "sample-tower")
    game = error_log.Game("Sample", "", "", tmp_path / "library" / "Sample", False)
    place = error_log.Place(steam, APP_ID, steam, steam / "steamapps" / "compatdata" / APP_ID)
    (steam / "steamapps" / "common" / "Proton 9.0").mkdir(parents=True, exist_ok=True)
    clean = error_log.cleaner(game, place)
    assert clean(f"{steam}/steamapps/common/Proton 9.0/files/x.dll") == "removed/files/x.dll"
    assert clean(f"{steam}/steamapps/common/Another game/x") == clean(str(steam / "logs" / "x")) == "removed"
    assert clean("sample-tower 1001 Sample") == "removed removed removed"  # the last is the account's name


def test_the_start_and_the_end_of_a_long_log_are_kept(monkeypatch):
    monkeypatch.setattr(error_log, "FIRST", 100)
    monkeypatch.setattr(error_log, "LAST", 200)
    kept = error_log._read(write_log("".join(f"line {number:05}\n" for number in range(1000))))
    lines = kept.splitlines()
    assert lines[0] == "line 00000" and lines[-1] == "line 00999" and len(kept) < 400
    assert any("left out" in line for line in lines) and all(len(line) == 10 for line in lines if line.startswith("line"))
