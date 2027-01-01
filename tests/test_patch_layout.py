"""Where the files of an archive go when it packs the whole patch into a folder of its own."""

import io
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from furokuya import patch_execution
from furokuya.backup_manager import BackupManager
from furokuya.patch_execution import PatchExecutionEngine
from furokuya.types import BACKUP_FULL, BACKUP_LIGHT, BACKUP_NONE, UserNote
from tests._games import apply, game_record, make_patch, snapshot, steam_restore

STEP = {"type": "extract_archive", "source": "p.zip", "destination": "{game_dir}/", "recognized": True}


def zipped(files: dict) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def make_game(tmp_path: Path, files: dict) -> Path:
    game = tmp_path / "SampleVN"
    for rel, content in files.items():
        (game / rel).parent.mkdir(parents=True, exist_ok=True)
        (game / rel).write_bytes(content)
    return game


def install(tmp_path: Path, game: Path, files: dict, **step) -> list:
    logs: list = []
    assert apply(tmp_path, game, make_patch(tmp_path, {"p.zip": zipped(files)}, [{**STEP, **step}]), logs)
    return logs


def notes(logs: list) -> list:
    return [line for line in logs if isinstance(line, UserNote)]


def files_of(game: Path) -> set:
    return {
        path.relative_to(game).as_posix() for path in game.rglob("*")
        if path.is_file() and not BackupManager.is_furokuya_entry(path.relative_to(game))
    }


BGI = {"game.exe": b"EXE", "sysgrp.arc": b"OLD", "Archive/data01.arc": b"1"}
BGI_PATCH = {
    "R18_1.0/ReadMe.txt": b"Copy all files into the game",
    "R18_1.0/sysgrp.arc": b"NEW",
    "R18_1.0/Archive/data02.arc": b"2",
}


def test_a_folder_that_only_holds_the_patch_is_left_out(tmp_path):
    game = make_game(tmp_path, BGI)
    logs = install(tmp_path, game, BGI_PATCH)

    assert (game / "sysgrp.arc").read_bytes() == b"NEW"
    assert files_of(game) == {*BGI, "ReadMe.txt", "Archive/data02.arc"}
    assert not (game / "R18_1.0").exists()
    assert notes(logs) == [] and any("Leaving out the folder R18_1.0," in line for line in logs)
    record = json.loads((game / ".patch_applied.json").read_text())
    assert record["added_files"] == ["Archive/data02.arc", "ReadMe.txt"]
    assert record["replaced_files"] == ["sysgrp.arc"]


@pytest.mark.parametrize("game_files, patch, expected", [
    # Several folders around it, a readme and a picture beside them, and other capitals than the game.
    ({"Data/a.dat": b"1"}, {"Read me.txt": b"x", "cover.png": b"x", "__MACOSX/._x": b"x", "A/B/data/a.dat": b"2"},
     {"Data/a.dat": b"2"}),
    # A new archive of the type that the game keeps in its own folder.
    ({"data.xp3": b"1"}, {"Patch/patch.xp3": b"2"}, {"data.xp3": b"1", "patch.xp3": b"2"}),
    ({"base.pfs": b"1"}, {"Patch/base.pfs.010": b"2"}, {"base.pfs": b"1", "base.pfs.010": b"2"}),
    ({"game/script.rpa": b"1"}, {"Patch/game/r18.rpa": b"2"}, {"game/script.rpa": b"1", "game/r18.rpa": b"2"}),
])
def test_what_fits_the_game_is_found_in_the_outer_folders(tmp_path, game_files, patch, expected):
    game = make_game(tmp_path, game_files)
    assert notes(install(tmp_path, game, patch)) == []
    assert {rel: (game / rel).read_bytes() for rel in files_of(game)} == expected


@pytest.mark.parametrize("game_files, patch", [
    ({"data/a.dat": b"1"}, {"data/b.dat": b"2"}),  # the game's own folder
    ({"data/a.dat": b"1"}, {"data/data/b.dat": b"2"}),  # the outer one is the game's too
    ({"a.exe": b"1"}, {"patch.xp3": b"2", "Patch/a.exe": b"2"}),  # not only a folder
])
def test_an_archive_that_fits_as_it_is_is_copied_as_it_is(tmp_path, game_files, patch):
    game = make_game(tmp_path, game_files)
    assert notes(install(tmp_path, game, patch)) == []
    assert files_of(game) == {*game_files, *patch}


@pytest.mark.parametrize("patch, folders", [
    ({"Patch/new.dat": b"2", "Read me.txt": b"x"}, "Patch"),
    ({"English/a.exe": b"2", "French/a.exe": b"2"}, "English, French"),
    ({"Patch/readme.txt": b"2", "Patch/new.dat": b"2"}, "Patch"),  # a readme is no sign
    ({"Patch/new.rpa": b"2"}, "Patch"),
])
def test_a_patch_that_may_be_in_the_wrong_place_is_said_to_the_user(tmp_path, patch, folders):
    game = make_game(tmp_path, {"a.exe": b"1", "readme.txt": b"1", "game/script.rpa": b"1"})
    logs = install(tmp_path, game, patch)
    assert set(patch) <= files_of(game)
    (note,) = notes(logs)
    assert f"folders that the game did not have: {folders}." in note


def test_a_patch_json_keeps_the_folders_it_has(tmp_path):
    game = make_game(tmp_path, BGI)
    assert notes(install(tmp_path, game, BGI_PATCH, recognized=False)) == []
    assert files_of(game) == {*BGI, *BGI_PATCH}


# ------------------------------------------ games that an earlier Furokuya patched one folder too deep


@pytest.mark.parametrize("backup", [BACKUP_NONE, BACKUP_LIGHT, BACKUP_FULL])
def test_applying_again_moves_a_patch_out_of_its_outer_folder(tmp_path, monkeypatch, backup):
    monkeypatch.setattr(patch_execution, "PATCH_SOURCE_ROOT", tmp_path / "cache" / "patch-sources")
    game = make_game(tmp_path, BGI)
    before = snapshot(game)
    logs: list = []

    def run(**step) -> None:
        data = make_patch(tmp_path, {"p.zip": zipped(BGI_PATCH)}, [{**STEP, **step}])
        settings = SimpleNamespace(config={"mode": "local"})
        PatchExecutionEngine.apply_patch(game_record(game), data, settings, logs.append, backup=backup)

    run(recognized=False)
    assert (game / "R18_1.0" / "sysgrp.arc").exists()  # as an earlier Furokuya left it
    run()
    assert files_of(game) == {*BGI, "ReadMe.txt", "Archive/data02.arc"}
    assert (game / "sysgrp.arc").read_bytes() == b"NEW"
    assert not (game / "R18_1.0").exists()
    assert not any("earlier patch stay" in line for line in logs)
    record = json.loads((game / ".patch_applied.json").read_text())
    assert record["added_files"] == ["Archive/data02.arc", "ReadMe.txt"]
    assert record["replaced_files"] == ["sysgrp.arc"]
    if backup != BACKUP_NONE:
        assert not list((game / ".backup").rglob("R18_1.0"))
        BackupManager.restore_backup(game)
        assert {rel: entry for rel, entry in snapshot(game).items() if not rel.startswith(".")} == before


def test_a_file_that_was_changed_since_stays(tmp_path):
    game = make_game(tmp_path, BGI)
    install(tmp_path, game, BGI_PATCH, recognized=False)
    (game / "R18_1.0" / "sysgrp.arc").unlink()
    (game / "R18_1.0" / "sysgrp.arc").write_bytes(b"MINE")

    install(tmp_path, game, BGI_PATCH)
    assert {rel for rel in files_of(game) if rel.startswith("R18_1.0")} == {"R18_1.0/sysgrp.arc"}
    assert "R18_1.0/sysgrp.arc" in json.loads((game / ".patch_applied.json").read_text())["added_files"]


def test_a_folder_with_files_of_the_user_counts_as_one_of_the_game(tmp_path):
    game = make_game(tmp_path, {**BGI, "R18_1.0/mine.txt": b"mine"})
    install(tmp_path, game, BGI_PATCH)
    assert files_of(game) == {*BGI, *BGI_PATCH, "R18_1.0/mine.txt"}


def test_a_restore_after_that_leaves_nothing_of_the_patch(tmp_path):
    game = make_game(tmp_path, {**BGI, "sysgrp.arc": b"NEW"})  # the patch only adds files here
    before = snapshot(game)
    install(tmp_path, game, BGI_PATCH, recognized=False)
    install(tmp_path, game, BGI_PATCH)
    assert steam_restore(game)
    assert {rel: entry for rel, entry in snapshot(game).items() if not rel.startswith(".")} == before
