"""What the scan of the patch folder finds, and which file of a folder it uses for which game."""

import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from vnpatchmanager import patch_execution, patch_repository
from vnpatchmanager.archive_types import ARCHIVE_SUFFIXES
from vnpatchmanager.gui import patch_question
from vnpatchmanager.patch_repository import PatchRepository
from vnpatchmanager.utils import user_folder

SCANNER = "vnpatchmanager.steam_scanner.SteamScanner."
VN, TWO, VOICE = "900001", "900002", "900003"
GAMES = {VN: "Sample VN", TWO: "Other Tale", VOICE: "Voice"}


@pytest.fixture(autouse=True)
def installed():
    games = {app_id: {"name": name, "is_installed": True} for app_id, name in GAMES.items()}
    with patch(SCANNER + "get_installed_games", side_effect=lambda: {k: dict(v) for k, v in games.items()}), \
            patch(SCANNER + "get_owned_games", side_effect=lambda: {k: dict(v) for k, v in games.items()}):
        yield games


@pytest.fixture
def root(tmp_path):
    folder = tmp_path / "Library" / "Patches"
    folder.mkdir(parents=True)
    return folder


def make(root, *files, content=b"x"):
    for name in files:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)


def scan(root):
    manager = SimpleNamespace(config={"mode": "local", "local_path": str(root)})
    no_database = Path("no-database.json")
    repo = PatchRepository(manager, bundled_db_path=no_database)
    with patch.object(PatchRepository, "find_database_file", staticmethod(lambda _path=None: no_database)):
        repo.refresh_patches()
    return repo


def sources(repo):
    """``{app id: the source of the first step}``."""
    return {app_id: record["actions"][0]["source"] for app_id, record in repo.available_patches.items()}


# ------------------------------------------------ file types


@pytest.mark.parametrize("suffix", [*ARCHIVE_SUFFIXES, ".ZIP", ".Tar.Gz"])
def test_every_archive_the_engine_unpacks_is_found(root, suffix):
    make(root, f"Sample VN{suffix}")
    assert sources(scan(root)) == {VN: f"Sample VN{suffix}"}


def test_the_engine_names_the_same_types(tmp_path):
    with pytest.raises(patch_execution.PatchExtractionError, match=r"\.zip, \.tar, .*\.7z, \.rar"):
        patch_execution.PatchExecutionEngine._unpack_archive(tmp_path / "a.lzh", tmp_path)


@pytest.mark.parametrize("files, source", [
    (["Sample VN/ADULT.XP3"], "."), (["Sample VN/Data.PFS.040"], "."), (["Sample VN/update.Arc"], "."),
    (["Sample VN/Movie/op.mpg"], "."), (["Sample VN/R18.RPA"], "R18.RPA"),
])
def test_game_files_are_found_in_any_case(root, files, source):
    make(root, *files)
    assert sources(scan(root)) == {VN: source}


def test_patch_json_is_found_in_any_case(root):
    make(root, "folder/Patch.JSON", content=json.dumps({"steam_app_id": 7}).encode())
    assert set(scan(root).available_patches) == {"7"}


def test_the_volumes_of_one_archive_are_one_patch(root):
    make(root, "Sample VN.part2.rar", "Sample VN.part1.rar", "Sample VN.part3.rar")
    repo = scan(root)
    assert sources(repo) == {VN: "Sample VN.part1.rar"}
    assert repo.questions == []


def test_an_archive_in_pieces_is_not_ignored_silently(root):
    make(root, "Sample VN.7z.001", "Sample VN.7z.002", "Unrelated.7z.001")
    repo = scan(root)
    assert repo.available_patches == {}
    warning, = repo.scan_warnings
    assert "Sample VN.7z.001" in warning and str(root) in warning


@pytest.mark.parametrize("files", [
    ["Sample VN.part2.rar"], ["Sample VN.part2.rar", "Sample VN.part3.rar"], ["SAMPLE VN.PART3.RAR"],
])
def test_a_piece_whose_first_one_is_missing_is_no_patch(root, files):
    make(root, *files, "Unrelated.part2.rar")
    repo = scan(root)
    assert repo.available_patches == {} and repo.questions == []
    warning, = repo.scan_warnings
    assert files[0] in warning and str(root) in warning and "first piece" in warning


@pytest.mark.parametrize("name", ["Sample VN/patch.part2.rar", "Sample VN/Sample VN.part2.rar"])
def test_a_piece_in_the_folder_of_a_game_is_asked_about(root, name):
    make(root, name)
    repo = scan(root)
    assert repo.available_patches == {}
    question, = repo.questions
    assert [candidate["app_id"] for candidate in question["candidates"]] == [VN]
    assert "first piece is missing" in patch_question.ask_lines(question)[1]
    assert repo.choose_patch_game(question["patch"], VN)
    assert sources(repo) == {VN: name.rpartition("/")[2]}


@pytest.mark.parametrize("name", ["Sample VN.part2.rar", "patch.part2.rar"])
def test_a_piece_in_the_folder_of_that_part_is_asked_about_too(root, installed, name):
    installed[VN]["name"] = "Sample VN Part 2"
    make(root, f"Sample VN Part 2/{name}")
    repo = scan(root)
    assert repo.available_patches == {} and [q["name"] for q in repo.questions] == [name]


# ------------------------------------------------ the folder or the archive


def test_a_part_of_a_patch_is_not_taken_for_a_game_of_that_name(root):
    make(root, "Sample VN/Voice.zip")
    assert sources(scan(root)) == {VN: "Voice.zip"}


def test_the_readme_counts_before_the_archive(root):
    make(root, "stuff/Voice.zip")
    make(root, "stuff/readme.txt", content=b'Patch for "Sample VN".')
    assert sources(scan(root)) == {VN: "Voice.zip"}


def test_an_archive_that_names_another_game_goes_to_that_one(root):
    make(root, "Sample VN/Other Tale Patch.zip")
    assert sources(scan(root)) == {TWO: "Other Tale Patch.zip"}


def test_archives_of_several_games_in_one_folder(root):
    make(root, "Sample VN.zip", "Other Tale.zip", "Voice.zip")
    assert sources(scan(root)) == {VN: "Sample VN.zip", TWO: "Other Tale.zip", VOICE: "Voice.zip"}


def test_a_volume_in_the_name_of_the_archive_counts_in_its_folder(root, installed):
    installed[VN]["name"] = "Sample VN Vol. 1"
    installed[TWO]["name"] = "Sample VN Vol. 2"
    make(root, "Sample VN Vol. 1/Vol. 2 Patch.zip", "Sample VN Vol. 1/Vol.1.zip", "Sample VN/Vol 2.zip")
    repo = scan(root)
    assert sources(repo) == {VN: "Vol.1.zip", TWO: "Vol 2.zip"}


def test_an_archive_with_a_volume_the_folder_does_not_bear_out_is_a_question(root):
    make(root, "Sample VN/Vol. 2.zip")
    repo = scan(root)
    assert repo.available_patches == {}
    assert [c["app_id"] for c in repo.questions[0]["candidates"]] == [VN]


def test_the_number_of_an_update_is_not_a_volume(root):
    make(root, "Sample VN/Patch 2.zip")
    assert sources(scan(root)) == {VN: "Patch 2.zip"}


# ------------------------------------------------ readmes


@pytest.mark.parametrize("extra", ["", " "])  # an even and an odd number of bytes
@pytest.mark.parametrize("encoding, note", [
    ("ascii", ""), ("utf-8-sig", "物語"), ("utf-8", "物語"), ("cp932", "物語"), ("cp1252", "Grüße – für Käufer"),
    ("utf-16", "物語"),
])
def test_a_readme_is_read_in_its_encoding(root, encoding, note, extra):
    make(root, "stuff/adult.xp3")
    make(root, "stuff/readme.txt", content=f'{note} Patch for "Sample VN".{extra}'.encode(encoding))
    assert sources(scan(root)) == {VN: "."}


def test_a_long_readme_may_end_inside_a_character(root):
    make(root, "stuff/adult.xp3")
    make(root, "stuff/readme.txt", content='Patch for "Sample VN". '.encode() + "語".encode() * 30000)
    assert sources(scan(root)) == {VN: "."}


# ------------------------------------------------ the folder or its parent


@pytest.mark.parametrize("folder", ["patch", "R18", "Patch 2024", "18+ patch v1.2", "sample_patch"])
def test_a_folder_that_says_nothing_takes_the_name_of_its_parent(root, folder):
    make(root, f"Sample VN/{folder}/adult.xp3")
    assert sources(scan(root)) == {VN: "."}


@pytest.mark.parametrize("folder", ["Patchwork Tale", "R18 Other Tale"])
def test_a_folder_with_a_name_of_its_own_keeps_it(root, installed, folder):
    installed[TWO]["name"] = folder
    make(root, f"Sample VN/{folder}/adult.xp3")
    assert sources(scan(root)) == {TWO: "."}


def test_a_name_that_only_starts_like_patch_is_not_replaced(root):
    make(root, "Sample VN/Patchwork Tale/adult.xp3")
    assert sources(scan(root)) == {}


def test_the_folder_above_the_patch_folder_does_not_name_a_game(root, installed):
    installed[TWO]["name"] = "Library"
    make(root, "adult.xp3")
    assert sources(scan(root)) == {}
    assert sources(scan(root.parent)) == {}


# ------------------------------------------------ two patches for one game


def manifest(root, folder, app_id=VN, **extra):
    data = {"steam_app_id": app_id, "actions": [{"type": "copy_file", "source": folder}], **extra}
    make(root, f"{folder}/patch.json", content=json.dumps(data).encode())


def test_a_patch_json_beats_a_folder_that_was_guessed(root):
    make(root, "Sample VN/adult.xp3")
    manifest(root, "zz second")
    manifest(root, "zz third")
    assert sources(scan(root)) == {VN: "zz second"}


def test_a_patch_json_for_the_old_id_of_a_shortcut_beats_a_guess_too(root, installed):
    shortcut, old = "2900000001", "2900000002"
    installed[shortcut] = {"name": "Added Tale", "is_installed": True, "old_app_id": old}
    make(root, "Added Tale/adult.xp3")
    manifest(root, "zz", app_id=old)
    repo = scan(root)
    assert repo.available_patches[shortcut]["actions"][0]["source"] == "zz"
    assert repo.available_patches[shortcut]["steam_app_id"] == shortcut


# ------------------------------------------------ several archives for one game


def test_the_archives_that_are_not_installed_are_named(root):
    make(root, "Sample VN/Main.zip", "Sample VN/Voice.zip", "Sample VN/Update.7z")
    repo = scan(root)
    assert sources(repo) == {VN: "Main.zip"}
    note = repo.unused_note(VN)
    assert note.startswith("Only Main.zip is installed.")
    assert "Update.7z" in note and "Voice.zip" in note
    assert repo.unused_note(TWO) == ""


def test_two_archives_named_after_the_game_are_the_same_case(root):
    make(root, "Sample VN English.zip", "Sample VN Patch.zip", "Other Tale.zip")
    repo = scan(root)
    assert repo.unused_archives == {VN: ["Sample VN Patch.zip"]}


def test_volumes_and_copies_in_other_folders_are_not_called_unused(root):
    make(root, "a/Sample VN.part1.rar", "a/Sample VN.part2.rar", "b/Sample VN.zip")
    assert scan(root).unused_archives == {}


# ------------------------------------------------ the top folder, and what is not a folder or file


def test_a_patch_in_the_top_folder_does_not_hide_the_others(root):
    make(root, "patch.json", content=json.dumps({"steam_app_id": 7}).encode())
    make(root, "Sample VN/adult.xp3")
    assert set(scan(root).available_patches) == {"7", VN}


def test_a_bad_patch_json_in_the_top_folder_does_not_either(root):
    make(root, "patch.json", content=json.dumps({"steam_app_id": 7, "actions": [1]}).encode())
    make(root, "Sample VN/adult.xp3", "Other Tale.zip")
    assert set(scan(root).available_patches) == {VN}


@pytest.mark.parametrize("name", ["patch.json", "readme.txt"])
def test_a_named_pipe_does_not_block_the_scan(root, name):
    make(root, "Sample VN/adult.xp3")
    os.mkfifo(root / "Sample VN" / name)
    done = threading.Thread(target=lambda: results.append(scan(root)), daemon=True)
    results: list = []
    done.start()
    done.join(5)
    assert results and sources(results[0]) == {VN: "."}


def test_reading_a_pipe_that_took_the_place_of_a_file_fails_at_once(root):
    os.mkfifo(root / "patch.json")
    with pytest.raises(OSError, match="not a regular file"):
        patch_repository._LocalPatchSource().read_file(root, "patch.json", 10)


def test_the_scan_has_a_limit_on_depth_and_says_so(root):
    deep = "/".join(["d"] * (patch_repository.MAX_SCAN_DEPTH - 1))
    make(root, f"{deep}/Sample VN/adult.xp3", f"{deep}/x/y/z/Other Tale.zip")
    repo = scan(root)
    assert set(repo.available_patches) == {VN}
    assert "folders deep" in repo.scan_warnings[0]


def test_the_scan_has_a_limit_on_folders_and_says_so(root, monkeypatch):
    monkeypatch.setattr(patch_repository._LocalPatchSource, "MAX_FOLDERS", 3)
    make(root, "a/Sample VN.zip", "b/x.txt", "c/Other Tale.zip")
    repo = scan(root)
    assert set(repo.available_patches) == {VN}
    assert "after 3 folders" in repo.scan_warnings[0]


def test_a_tilde_in_the_patch_folder_is_the_home_folder(root, monkeypatch):
    monkeypatch.setenv("HOME", str(root.parent))
    make(root, "Sample VN.zip")
    repo = scan(" ~/Patches ")
    assert repo.available_patches[VN]["patch_source_dir"] == str(root)


def test_a_typed_folder():
    assert user_folder("  ") is None and user_folder(None) is None
    assert user_folder("~no-such-user/x") == Path("~no-such-user/x")
