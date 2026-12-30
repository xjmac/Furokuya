"""Microsoft's video files in the Proton folder of a game: put in by protontricks, and taken out without losing a save."""

import json
import os
import struct
import subprocess
import sys

import pytest

from furokuya import luna, video_files, wine_processes
from furokuya.exceptions import NotEnoughSpaceError
from furokuya.video_files import FOLDER, VideoFilesError

APP_ID = "900001"
WINES = b"MZ" + b"\0" * 62 + b"Wine builtin DLL\0" + b"\0" * 40
MICROSOFTS = b"MZ" + b"\0" * 62 + b"\x0e\x1f\xba\x0e This program" + b"\0" * 40
SAVES = "drive_c/users/steamuser/Documents/Sample Lantern"


def write(path, data=b"x", when=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    if when is not None:
        os.utime(path, (when, when))
    return path


def make_prefix(library, app_id=APP_ID):
    """The Proton folder of a game that ran before."""
    compatdata = library / "steamapps" / "compatdata" / app_id
    prefix = compatdata / "pfx"
    write(compatdata / "version", b"9.0-203\n")
    write(prefix / "user.reg", b"before\n", 1000)
    for system in ("system32", "syswow64"):
        for name in ("wmp.dll", "wmvcore.dll"):
            write(prefix / "drive_c" / "windows" / system / name, WINES, 1000)
    write(prefix / SAVES / "save01.dat", b"one", 1000)
    (prefix / "dosdevices").mkdir()
    (prefix / "dosdevices" / "c:").symlink_to("../drive_c")
    (prefix / "dosdevices" / "z:").symlink_to("/")
    return compatdata


INSTALLS = """
for name in wmp.dll wmvcore.dll; do cp "$FAKE_DLL" "$windows/syswow64/$name"; done
echo after > "$pfx/user.reg"
mkdir -p "$pfx/drive_c/Program Files (x86)/Windows Media Player" "$pfx/drive_c/users/steamuser/Temp"
echo player > "$pfx/drive_c/Program Files (x86)/Windows Media Player/wmplayer.exe"
echo junk > "$pfx/drive_c/users/steamuser/Temp/junk"
"""


@pytest.fixture
def protontricks(tmp_path, monkeypatch):
    """A stand-in that does what the text it is given says, and notes how it was called."""
    folder = tmp_path / "bin"
    write(tmp_path / "native.dll", MICROSOFTS)
    monkeypatch.setenv("FAKE_DLL", str(tmp_path / "native.dll"))
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "called"))
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(video_files, "_IDLE_SECONDS", 0.3)
    monkeypatch.setattr(video_files, "_END_SECONDS", 0.3)

    def does(text):
        for name in ("protontricks", "protontricks-launch"):
            write(folder / name, (
                '#!/bin/bash\necho "$@" >> "$FAKE_LOG"\npfx="$STEAM_COMPAT_DATA_PATH/pfx"\nwindows="$pfx/drive_c/windows"\n' + text
            ).encode()).chmod(0o755)

    does(INSTALLS)
    return does


@pytest.fixture
def library(tmp_path):
    return tmp_path / "Library"


@pytest.fixture
def compatdata(library, protontricks):
    return make_prefix(library)


def everything(folder):
    """What is in a folder, without what Furokuya keeps there."""
    found = {}
    for root, dirs, files in os.walk(folder):
        if FOLDER in dirs:
            dirs.remove(FOLDER)
        for name in [*files, *(d for d in dirs if os.path.islink(os.path.join(root, d)))]:
            path = os.path.join(root, name)
            found[os.path.relpath(path, folder)] = os.readlink(path) if os.path.islink(path) else open(path, "rb").read()
    return found


def test_they_are_installed_and_undone(compatdata, library, tmp_path):
    before, told = everything(compatdata), []
    assert video_files.status(compatdata) == (False, None, None)
    video_files.install(APP_ID, compatdata, library, lambda *how: told.append(how))
    assert (tmp_path / "called").read_text() == f"{APP_ID} -q --force wmp9\n"
    assert [step for step, _done, _all in told if not _done] == [1, 2, 3] and told[-3][1] == told[-3][2] > 5
    status = video_files.status(compatdata)
    assert status.there and status.ours and status.kept is None
    assert everything(compatdata) != before and video_files.newer_files(compatdata) == []

    assert video_files.undo(compatdata) == 0
    status = video_files.status(compatdata)
    assert not status.there and not status.ours and status.kept
    assert everything(compatdata) == before


def test_what_was_saved_since_comes_along(compatdata, library):
    video_files.install(APP_ID, compatdata, library)
    saves = compatdata / "pfx" / SAVES
    write(saves / "save01.dat", b"one, further on")
    write(saves / "new" / "セーブ02.dat", b"two")
    write(compatdata / "pfx" / "drive_c" / "Sample Lantern" / "options.ini", b"loud")
    write(compatdata / "pfx" / "drive_c" / "windows" / "win.ini", b"not of the game")
    names = video_files.newer_files(compatdata)
    assert set(names) == {f"{SAVES}/save01.dat", f"{SAVES}/new/セーブ02.dat", "drive_c/Sample Lantern/options.ini"}
    assert video_files.undo(compatdata) == 3
    assert (saves / "save01.dat").read_bytes() == b"one, further on" and (saves / "new" / "セーブ02.dat").read_bytes() == b"two"
    assert not (compatdata / "pfx" / "drive_c" / "Program Files (x86)").exists()
    assert (compatdata / "pfx" / "user.reg").read_bytes() == b"before\n"


def test_the_folder_from_before_the_undo_can_come_back(compatdata, library):
    video_files.install(APP_ID, compatdata, library)
    write(compatdata / "pfx" / SAVES / "save02.dat", b"two")
    with_files = everything(compatdata)
    video_files.undo(compatdata)
    video_files.bring_back(compatdata)
    assert everything(compatdata) == with_files and video_files.status(compatdata).ours
    assert video_files.undo(compatdata) == 0  # the copy has the save by now
    assert (compatdata / "pfx" / SAVES / "save02.dat").read_bytes() == b"two"
    video_files.delete_kept(compatdata)
    assert not (compatdata / FOLDER).exists() and video_files.status(compatdata) == (False, None, None)
    with pytest.raises(VideoFilesError, match="gone"):
        video_files.bring_back(compatdata)


@pytest.mark.parametrize("does, says", [
    ("echo half > \"$pfx/user.reg\"; echo 'sha256sum mismatch!' >&2; exit 1", "sha256sum mismatch!"),
    ("echo half > \"$pfx/user.reg\"", "the files are not there"),
])
def test_a_failure_leaves_the_folder_as_it_was(compatdata, library, protontricks, does, says):
    protontricks(does)
    before = everything(compatdata)
    with pytest.raises(VideoFilesError, match=says) as failed:
        video_files.install(APP_ID, compatdata, library)
    assert "as it was before" in str(failed.value)
    assert everything(compatdata) == before and not (compatdata / FOLDER).exists()


def test_the_files_count_and_not_what_the_installer_says(compatdata, library, protontricks):
    protontricks(INSTALLS + "exit 1")
    video_files.install(APP_ID, compatdata, library)
    assert video_files.status(compatdata).there


def test_an_installer_that_does_not_end_is_stopped(compatdata, library, protontricks, monkeypatch):
    protontricks("sleep 600")
    monkeypatch.setattr(video_files, "_INSTALL_SECONDS", 0.5)
    before = everything(compatdata)
    with pytest.raises(VideoFilesError, match="did not end"):
        video_files.install(APP_ID, compatdata, library)
    assert everything(compatdata) == before and not wine_processes.others_in_prefix(compatdata)


def test_nothing_happens_while_the_game_runs(compatdata, library):
    before = everything(compatdata)
    game = subprocess.Popen([sys.executable, "-c", "import time; print(flush=True); time.sleep(60)"], stdout=subprocess.PIPE,
                            env={**os.environ, "WINEPREFIX": str(compatdata / "pfx")})
    try:
        game.stdout.readline()
        with pytest.raises(VideoFilesError, match="still uses"):
            video_files.install(APP_ID, compatdata, library)
    finally:
        game.kill()
        game.communicate()
    assert everything(compatdata) == before and not (compatdata / FOLDER).exists()


def test_without_room_nothing_is_copied(compatdata, library, monkeypatch):
    monkeypatch.setattr(video_files, "_ROOM_TO_INSTALL", 1 << 60)
    with pytest.raises(NotEnoughSpaceError):
        video_files.install(APP_ID, compatdata, library)
    assert not (compatdata / FOLDER).exists()


def test_a_game_that_never_ran_or_no_protontricks(compatdata, library, tmp_path, monkeypatch):
    with pytest.raises(VideoFilesError, match="Start it once"):
        video_files.install("900002", library / "steamapps" / "compatdata" / "900002", library)
    monkeypatch.setattr(video_files, "command", lambda _library: None)
    with pytest.raises(VideoFilesError, match="Protontricks was not found"):
        video_files.install(APP_ID, compatdata, library)


@pytest.mark.parametrize("at", range(1, 5))
def test_a_swap_that_was_cut_off_is_finished(compatdata, library, monkeypatch, at):
    """Furokuya is ended before or after either half of it."""
    video_files.install(APP_ID, compatdata, library)
    write(compatdata / "pfx" / SAVES / "save02.dat", b"two")
    moves, rename = [], os.rename

    def cut_off(source, target):
        moves.append(source)
        if len(moves) == (at + 1) // 2 and at % 2:
            raise KeyboardInterrupt
        rename(source, target)
        if len(moves) == (at + 1) // 2:
            raise KeyboardInterrupt

    with monkeypatch.context() as patched:
        patched.setattr(video_files.os, "rename", cut_off)
        with pytest.raises(KeyboardInterrupt):
            video_files.undo(compatdata)
    status = video_files.status(compatdata)
    assert status.there == status.ours == (at == 1)
    if status.ours:
        video_files.undo(compatdata)
    assert (compatdata / "pfx" / "user.reg").read_bytes() == b"before\n"
    assert (compatdata / "pfx" / SAVES / "save02.dat").read_bytes() == b"two"
    assert (compatdata / "version").read_bytes() == b"9.0-203\n"


def test_a_folder_the_user_deleted_does_not_come_back(compatdata, library):
    video_files.install(APP_ID, compatdata, library)
    os.rename(compatdata / "pfx", compatdata / "mine")
    video_files.status(compatdata)
    assert not (compatdata / "pfx").exists()


def test_after_an_install_that_was_cut_off_the_next_one_starts_over(compatdata, library, monkeypatch):
    before = everything(compatdata)
    with monkeypatch.context() as patched:
        patched.setattr(video_files, "_in_prefix", lambda _prefix: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            video_files.install(APP_ID, compatdata, library)
    write(compatdata / "pfx" / SAVES / "save02.dat", b"two")
    assert video_files.status(compatdata).ours
    video_files.install(APP_ID, compatdata, library)
    video_files.undo(compatdata)
    now = everything(compatdata)
    assert now.pop(f"pfx/{SAVES}/save02.dat") == b"two"
    assert {name: now[name] for name in before} == before


def test_damaged_notes_do_not_stop_an_undo(compatdata, library):
    video_files.install(APP_ID, compatdata, library)
    (compatdata / FOLDER / "notes.json").write_text("{")
    write(compatdata / "pfx" / SAVES / "save02.dat", b"two")
    assert video_files.status(compatdata).ours and video_files.newer_files(compatdata)[0].endswith("save02.dat")
    video_files.undo(compatdata)
    assert (compatdata / "pfx" / SAVES / "save02.dat").exists() and not video_files.status(compatdata).there


# ------------------------------------------------------------ how protontricks is called


def test_the_flatpak_may_see_the_drive_of_the_game(library, monkeypatch):
    found = ["/usr/bin/flatpak", "run", "--command=protontricks-launch", luna.PROTONTRICKS_FLATPAK_ID]
    monkeypatch.setattr(luna, "protontricks_launch_command", lambda: ("Flatpak", found))
    assert video_files.command(library) == [
        "/usr/bin/flatpak", "run", f"--filesystem={library}", "--command=protontricks", luna.PROTONTRICKS_FLATPAK_ID]


def test_a_launcher_without_the_program_itself_is_not_enough(library, tmp_path, monkeypatch):
    alone = write(tmp_path / "alone" / "protontricks-launch")
    monkeypatch.setattr(luna, "protontricks_launch_command", lambda: ("PATH", [str(alone)]))
    assert video_files.command(library) is None


def test_steams_own_variables_do_not_lead_to_another_prefix(compatdata, monkeypatch):
    monkeypatch.setenv("STEAM_COMPAT_DATA_PATH", "/somewhere/else")
    monkeypatch.setenv("WINE", "/another/wine")
    monkeypatch.setenv("LD_PRELOAD", "overlay.so")
    monkeypatch.setenv("LD_LIBRARY_PATH", "/steam/runtime")
    monkeypatch.setenv("SYSTEM_LD_LIBRARY_PATH", "")
    env = video_files._environment(compatdata, "mark")
    assert env["STEAM_COMPAT_DATA_PATH"] == str(compatdata) and env[wine_processes.MARKER] == "mark"
    assert not {"WINE", "LD_PRELOAD", "LD_LIBRARY_PATH", "SYSTEM_LD_LIBRARY_PATH"} & set(env)


# ------------------------------------------------------------ which games


def program(machine):
    return b"MZ" + b"\0" * 58 + struct.pack("<I", 0x40) + b"PE\0\0" + struct.pack("<H", machine) + b"\0" * 20


@pytest.mark.parametrize("files, expected", [
    ({"Lantern.exe": program(0x8664)}, True),
    ({"Lantern.exe": program(0x14C)}, False),
    ({"Lantern.exe": program(0x8664), "Lantern32.exe": program(0x14C)}, False),
    ({"Lantern.exe": program(0x14C), "UnityCrashHandler64.exe": program(0x8664)}, False),
    ({"Lantern.exe": b"MZ"}, False),
    ({}, False),
])
def test_a_64_bit_game_has_no_use_for_them(tmp_path, files, expected):
    for name, data in files.items():
        write(tmp_path / "game" / name, data)
    assert video_files.is_64_bit(tmp_path / "game") is expected
    assert video_files.is_64_bit(None) is False


def test_the_notes_hold_no_more_than_names_and_times(compatdata, library):
    video_files.install(APP_ID, compatdata, library)
    notes = json.loads((compatdata / FOLDER / "notes.json").read_text())
    assert set(notes) == {"copied", "files"} and f"{SAVES}/save01.dat" in notes["files"]
