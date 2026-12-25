"""Where the files of a patch go: paths written on Windows, and the names the game uses."""

import json
import zipfile
from pathlib import Path

import pytest

from tests._games import apply, make_game, make_patch, snapshot, steam_restore, without_backup
from vnpatchmanager.backup_manager import BackupManager
from vnpatchmanager.exceptions import PatchExtractionError, PatchSecurityError
from vnpatchmanager.installed_names import windows_key
from vnpatchmanager.patch_execution import PatchExecutionEngine

# ---------------------------------------------------------------- backslashes in patch.json


@pytest.mark.parametrize("destination, installed", [
    ("{game_dir}\\game\\", "game/voice.rpa"),
    ("{game_dir}\\game\\new.rpa", "game/new.rpa"),
    ("game\\", "game/voice.rpa"),
    ("{game_dir}\\", "voice.rpa"),
    ("{game_dir}/a\\b/..\\", "a/voice.rpa"),
])
def test_backslashes_separate_folders(tmp_path, destination, installed):
    game = make_game(tmp_path)
    data = make_patch(tmp_path, {"files/voice.rpa": b"NEW"}, [
        {"type": "copy_file", "source": "files\\voice.rpa", "destination": destination},
    ])
    assert apply(tmp_path, game, data) is True
    assert json.loads((game / ".patch_applied.json").read_text())["added_files"] == [installed]


@pytest.mark.parametrize("destination", [
    "..\\out\\", "{game_dir}\\..\\out", "{game_dir}\\a\\..\\..\\out", "C:\\out\\", "c:out", "C:/out",
    "\\\\nas.example\\share\\", "\\out\\", "/out/", "{game_dir}out", "a/{game_dir}/b",
])
def test_a_destination_outside_the_game_is_refused_with_any_slash(tmp_path, destination):
    game = make_game(tmp_path)
    before = snapshot(game)
    data = make_patch(tmp_path, {"voice.rpa": b"NEW"}, [
        {"type": "copy_file", "source": "voice.rpa", "destination": destination},
    ])
    with pytest.raises(PatchSecurityError, match="Destination escapes the install directory"):
        apply(tmp_path, game, data)
    assert snapshot(game) == before


@pytest.mark.parametrize("source", [
    "..\\secret.txt", "files\\..\\..\\secret.txt", "C:\\secret.txt", "\\\\nas.example\\share\\secret.txt", "\\secret.txt",
])
def test_a_source_outside_the_patch_folder_is_refused_with_any_slash(tmp_path, source):
    data = make_patch(tmp_path, {"files/voice.rpa": b"NEW"}, [
        {"type": "copy_file", "source": source, "destination": "{game_dir}/"},
    ])
    (Path(data["patch_source_dir"]).parent / "secret.txt").write_text("private")
    with pytest.raises(PatchSecurityError, match="outside the patch folder"):
        apply(tmp_path, make_game(tmp_path), data)


def test_the_patch_status_reads_a_destination_with_backslashes(tmp_path):
    game = make_game(tmp_path)
    data = make_patch(tmp_path, {"other.txt": b"x"}, [
        {"type": "copy_file", "source": "voice.dat", "destination": "{game_dir}\\voices\\"},
    ])
    assert PatchExecutionEngine.get_patch_status(game, data) is False
    (game / "voices").mkdir()
    (game / "voices" / "voice.dat").write_bytes(b"installed by hand")
    assert PatchExecutionEngine.get_patch_status(game, data) is True


# ---------------------------------------------------------------- upper and lower case


def windows_game(tmp_path: Path) -> Path:
    game = tmp_path / "SampleVN"
    (game / "Data" / "Voice").mkdir(parents=True)
    (game / "Game.exe").write_bytes(b"ORIGINAL-EXE")
    (game / "Data" / "Script.xp3").write_bytes(b"ORIGINAL-SCRIPT")
    (game / "Data" / "Voice" / "A.ogg").write_bytes(b"ORIGINAL-VOICE")
    return game


def record(game: Path) -> tuple:
    data = json.loads((game / ".patch_applied.json").read_text(encoding="utf-8"))
    return data["added_files"], data["replaced_files"]


def zipped(data: dict, name: str, files: dict) -> None:
    with zipfile.ZipFile(Path(data["patch_source_dir"]) / name, "w") as archive:
        for member, payload in files.items():
            archive.writestr(member, payload)


@pytest.mark.parametrize("action", [
    {"type": "copy_file", "source": ".", "destination": "{game_dir}/"},
    {"type": "copy_file", "source": "data", "destination": "{game_dir}/DATA"},
    {"type": "copy_file", "source": "data/script.xp3", "destination": "{game_dir}/data/"},
    {"type": "copy_file", "source": "data/script.xp3", "destination": "{game_dir}/data"},
    {"type": "copy_file", "source": "data/script.xp3", "destination": "{game_dir}/data/SCRIPT.xp3"},
    {"type": "extract_archive", "source": "patch.zip", "destination": "{game_dir}/"},
])
def test_a_patch_replaces_the_file_the_game_spells_in_another_case(tmp_path, action):
    game = windows_game(tmp_path)
    original = snapshot(game)
    data = make_patch(tmp_path, {"data/script.xp3": b"TRANSLATED"}, [action])
    if action["type"] == "extract_archive":
        zipped(data, "patch.zip", {"data/script.xp3": b"TRANSLATED"})

    assert apply(tmp_path, game, data) is True

    expected = {**original, "Data/Script.xp3": ("file", b"TRANSLATED")}
    patched = without_backup(snapshot(game))
    patched.pop(".patch_applied.json")
    assert patched == expected
    assert record(game) == ([], ["Data/Script.xp3"])
    assert BackupManager.restore_backup(game) is True
    assert without_backup(snapshot(game)) == original


def test_new_files_go_into_the_folder_the_game_has(tmp_path):
    game = windows_game(tmp_path)
    data = make_patch(tmp_path, {"data/voice/NEW.ogg": b"new", "data/extra/x.txt": b"x"}, [
        {"type": "copy_file", "source": ".", "destination": "{game_dir}/"},
    ])
    assert apply(tmp_path, game, data) is True
    assert record(game) == (["Data/Voice/NEW.ogg", "Data/extra/x.txt"], [])
    assert steam_restore(game) is True
    assert sorted(p.name for p in (game / "Data").iterdir()) == ["Script.xp3", "Voice"]


def test_an_exact_name_always_wins(tmp_path):
    game = windows_game(tmp_path)  # as in a native Linux game
    (game / "data").mkdir()
    (game / "data" / "script.xp3").write_bytes(b"lower")
    (game / "data" / "SCRIPT.XP3").write_bytes(b"upper")
    data = make_patch(tmp_path, {"data/script.xp3": b"NEW lower", "data/SCRIPT.XP3": b"NEW upper"}, [
        {"type": "copy_file", "source": ".", "destination": "{game_dir}/"},
    ])
    assert apply(tmp_path, game, data) is True
    assert record(game) == ([], ["data/SCRIPT.XP3", "data/script.xp3"])
    assert (game / "data" / "script.xp3").read_bytes() == b"NEW lower"
    assert (game / "Data" / "Script.xp3").read_bytes() == b"ORIGINAL-SCRIPT"


@pytest.mark.parametrize("files", [
    {"data/SCRIPT.xp3": b"x"},  # the game has two files it could be
    {"DATA/other.xp3": b"x"},  # and two folders
])
def test_several_names_that_fit_stop_the_patch(tmp_path, files):
    game = windows_game(tmp_path)
    (game / "data").mkdir()
    (game / "data" / "Script.xp3").write_bytes(b"1")
    (game / "data" / "script.xp3").write_bytes(b"2")
    before = snapshot(game)
    data = make_patch(tmp_path, files, [{"type": "copy_file", "source": ".", "destination": "{game_dir}/"}])
    with pytest.raises(PatchExtractionError, match="differ only in upper and lower case"):
        apply(tmp_path, game, data)
    assert snapshot(game) == before


def test_files_of_a_patch_that_differ_only_in_case_are_all_kept(tmp_path):
    game = windows_game(tmp_path)
    data = make_patch(tmp_path, {
        "Data/Script.xp3": b"exact", "Data/script.xp3": b"beside", "Data/new.txt": b"1", "Data/NEW.txt": b"2",
    }, [{"type": "copy_file", "source": ".", "destination": "{game_dir}/"}])
    assert apply(tmp_path, game, data) is True
    assert record(game) == (["Data/NEW.txt", "Data/new.txt", "Data/script.xp3"], ["Data/Script.xp3"])
    assert (game / "Data" / "Script.xp3").read_bytes() == b"exact"


@pytest.mark.parametrize("files", [
    {"Data/SCRIPT.xp3": b"1", "Data/script.xp3": b"2"},  # neither is spelled like the game's file
    {"Data/x.txt": b"1", "data/x.txt": b"2"},
    {"new/x.txt": b"1", "New/X.txt": b"2"},
])
def test_two_files_of_a_patch_for_one_installed_file_stop_it(tmp_path, files):
    game = windows_game(tmp_path)
    before = snapshot(game)
    data = make_patch(tmp_path, files, [{"type": "copy_file", "source": ".", "destination": "{game_dir}/"}])
    with pytest.raises(PatchExtractionError, match="same file for a Windows game"):
        apply(tmp_path, game, data)
    assert snapshot(game) == before


def test_folders_of_a_patch_that_differ_only_in_case_become_one(tmp_path):
    game = windows_game(tmp_path)
    data = make_patch(tmp_path, {"new/a.txt": b"1", "New/b.txt": b"2", "DATA/c.txt": b"3", "data/d.txt": b"4"}, [
        {"type": "copy_file", "source": ".", "destination": "{game_dir}/"},
    ])
    assert apply(tmp_path, game, data) is True
    assert record(game)[0] == ["Data/c.txt", "Data/d.txt", "New/a.txt", "New/b.txt"]


@pytest.mark.parametrize("one, other, same", [
    ("Script.xp3", "sCRIPT.XP3", True),
    ("ＯＰ.mpg", "ｏｐ.mpg", True),  # full-width letters
    ("Été.txt", "éTÉ.txt", True),
    ("が.txt", "か\u3099.txt", False),  # one code point or two
    ("カ.txt", "ｶ.txt", False),
    ("は.txt", "ば.txt", False),
    ("つ.txt", "っ.txt", False),
    ("straße.txt", "strasse.txt", False),
    ("ı.txt", "i.txt", False),
    ("ſ.txt", "s.txt", False),
])
def test_which_names_windows_takes_for_one(one, other, same):
    assert (windows_key(one) == windows_key(other)) is same


def test_saves_in_another_case_are_kept(tmp_path):
    game = windows_game(tmp_path)
    (game / "SaveData").mkdir()
    (game / "SaveData" / "Save1.dat").write_bytes(b"MINE")
    data = make_patch(tmp_path, {"savedata/save1.dat": b"PATCH", "savedata/save2.dat": b"PATCH"}, [
        {"type": "copy_file", "source": ".", "destination": "{game_dir}/"},
    ])
    assert apply(tmp_path, game, data) is True
    assert sorted(p.name for p in (game / "SaveData").iterdir()) == ["Save1.dat", "save2.dat"]
    assert (game / "SaveData" / "Save1.dat").read_bytes() == b"MINE"
    assert not (game / "savedata").exists()


def test_a_linked_folder_in_another_case_is_still_checked(tmp_path):
    game = windows_game(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (game / "Voices").symlink_to(outside, target_is_directory=True)
    data = make_patch(tmp_path, {"voices/a.ogg": b"x"}, [
        {"type": "copy_file", "source": ".", "destination": "{game_dir}/"},
    ])
    with pytest.raises(PatchSecurityError, match="Voices"):
        apply(tmp_path, game, data)
    data["actions"] = [{"type": "copy_file", "source": "voices", "destination": "{game_dir}/voices/"}]
    with pytest.raises(PatchSecurityError, match="Destination escapes"):
        apply(tmp_path, game, data)
    assert list(outside.iterdir()) == []


def test_undoing_a_patch_of_an_older_version_leaves_the_games_own_spelling_alone(tmp_path):
    game = windows_game(tmp_path)
    (game / ".patch_applied.json").write_text("{}")  # no list of files
    data = make_patch(tmp_path, {"script.xp3": b"x"}, [
        {"type": "copy_file", "source": "script.xp3", "destination": "{game_dir}/data/script.xp3"},
    ])
    steam_restore(game, data)
    assert (game / "Data" / "Script.xp3").read_bytes() == b"ORIGINAL-SCRIPT"


@pytest.mark.parametrize("smb", [False, True])
def test_a_source_in_another_case_is_found(tmp_path, monkeypatch, smb):
    game = windows_game(tmp_path)
    data = make_patch(tmp_path, {"Files/Voice.rpa": b"NEW", "Files/unused.rpa": b"no"}, [
        {"type": "copy_file", "source": "files/voice.RPA", "destination": "{game_dir}/"},
    ])
    if smb:
        from tests.test_apply_source_staging import SHARE_ROOT, _FakeShare, _smb_apply
        share = _FakeShare(Path(data["patch_source_dir"]))
        assert _smb_apply(tmp_path, share, game, data["actions"]) is True
        assert share.copied == [SHARE_ROOT + r"\Files\Voice.rpa"]
    else:
        assert apply(tmp_path, game, data) is True
    assert record(game) == (["Voice.rpa"], [])


def test_two_sources_that_fit_stop_the_patch(tmp_path):
    data = make_patch(tmp_path, {"Voice.rpa": b"1", "VOICE.rpa": b"2"}, [
        {"type": "copy_file", "source": "voice.rpa", "destination": "{game_dir}/"},
    ])
    with pytest.raises(PatchExtractionError, match="The patch folder holds VOICE.rpa and Voice.rpa"):
        apply(tmp_path, windows_game(tmp_path), data)
