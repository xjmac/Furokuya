"""A second patch goes on top of the first. The user hears which files of the first one stay."""

import json
from unittest.mock import patch

import pytest

from tests._games import apply, make_game, make_patch
from vnpatchmanager.steam_scanner import SteamScanner
from vnpatchmanager.types import UserNote

WHOLE = [{"type": "copy_file", "source": ".", "destination": "{game_dir}/"}]
OLD = {"data/script.dat": b"OLD", "old.txt": b"1", "voices/a.ogg": b"A"}


def staying(logs: list) -> list:
    return [line for line in logs if isinstance(line, UserNote) and "of an earlier patch stay" in line]


def test_files_only_the_earlier_patch_had_are_named(tmp_path):
    game = make_game(tmp_path)
    assert apply(tmp_path, game, make_patch(tmp_path / "v1", {**OLD, "savedata/save1.dat": b"s"}, WHOLE)) is True
    (game / "old2.txt").write_text("the player's")
    logs: list = []
    assert apply(tmp_path, game, make_patch(tmp_path / "v2", {"voices/a.ogg": b"B"}, WHOLE), logs) is True

    (note,) = staying(logs)
    assert note.startswith("2 file(s) of an earlier patch stay in the game")
    assert "bring them: data/script.dat, old.txt." in note
    assert (game / "old.txt").read_bytes() == b"1"
    assert (game / "data" / "script.dat").read_bytes() == b"OLD"
    assert "old.txt" in json.loads((game / ".patch_applied.json").read_text())["added_files"]


@pytest.mark.parametrize("second", [
    OLD,  # the same patch again
    {**OLD, "old.txt": b"2", "new.txt": b"3"},
    {name.upper(): payload for name, payload in OLD.items()},
])
def test_no_note_when_the_later_patch_brings_all_files(tmp_path, second):
    game = make_game(tmp_path)
    assert apply(tmp_path, game, make_patch(tmp_path / "v1", OLD, WHOLE)) is True
    logs: list = []
    assert apply(tmp_path, game, make_patch(tmp_path / "v2", second, WHOLE), logs) is True
    assert staying(logs) == []


def test_no_note_for_files_the_player_deleted_or_reached_through_a_linked_folder(tmp_path):
    game = make_game(tmp_path)
    (game / "speech").symlink_to("data", target_is_directory=True)
    files = {"speech/new.dat": b"1", "gone.txt": b"2"}
    assert apply(tmp_path, game, make_patch(tmp_path / "v1", files, WHOLE)) is True
    (game / "gone.txt").unlink()
    logs: list = []
    assert apply(tmp_path, game, make_patch(tmp_path / "v2", {"speech/new.dat": b"1"}, WHOLE), logs) is True
    assert staying(logs) == []


def test_running_the_same_installer_again_gives_no_note(tmp_path):
    game = make_game(tmp_path)
    proton = tmp_path / "steamapps" / "common" / "Proton 9.0" / "proton"
    proton.parent.mkdir(parents=True)
    proton.write_text('#!/bin/sh\nprintf same > "$3/new.txt"\n')
    proton.chmod(0o755)
    data = make_patch(tmp_path, {"setup.exe": b"MZ"}, [
        {"type": "run_proton_executable", "source": "setup.exe", "args": ["{game_dir}"]},
    ])
    record = {"name": "Sample VN", "path": str(game), "library_path": str(tmp_path), "steam_app_id": "900001"}
    logs: list = []
    with patch.object(SteamScanner, "get_steam_root", return_value=tmp_path), \
         patch("tests._games.game_record", lambda _game: record):
        assert apply(tmp_path, game, data) is True
        assert apply(tmp_path, game, data, logs) is True
    assert staying(logs) == []
