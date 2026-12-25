"""A patch counts as applied only when it brought something."""

import tarfile
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from tests._games import apply, make_game, make_patch, snapshot
from vnpatchmanager.exceptions import PatchExtractionError
from vnpatchmanager.patch_execution import PatchExecutionEngine
from vnpatchmanager.steam_scanner import SteamScanner
from vnpatchmanager.types import UserNote


def assert_refused(tmp_path: Path, data: dict, match: str) -> list:
    game = make_game(tmp_path)
    before = snapshot(game)
    logs: list = []
    with pytest.raises(PatchExtractionError, match=match):
        apply(tmp_path, game, data, logs)
    assert snapshot(game) == before  # no backup and no patch record either
    return logs


@pytest.mark.parametrize("actions", [[], None, {}])
def test_a_patch_without_steps_is_refused(tmp_path, actions):
    data = make_patch(tmp_path, {"a.txt": b"a"})
    data["actions"] = actions
    logs = assert_refused(tmp_path, data, "This patch has no steps")
    assert not any("backup" in line.lower() or "Staging" in line for line in logs)


@pytest.mark.parametrize("source, action_type", [
    ("empty", "copy_file"), ("empty.zip", "extract_archive"), ("empty.tar", "extract_archive"),
    ("setup.exe", "extract_inno_setup"),
])
def test_a_step_without_files_is_refused(tmp_path, monkeypatch, source, action_type):
    tool = tmp_path / "tools" / "innoextract"
    tool.parent.mkdir()
    tool.write_text('#!/bin/sh\nmkdir "$3/app"\n')
    tool.chmod(0o755)
    monkeypatch.setenv("VNPM_TOOL_BIN", str(tool.parent))
    data = make_patch(tmp_path, {"a.txt": b"a", "setup.exe": b"MZ"}, [
        {"type": "copy_file", "source": "a.txt", "destination": "{game_dir}/"},
        {"type": action_type, "source": source, "destination": "{game_dir}/"},
    ])
    src = Path(data["patch_source_dir"])
    (src / "empty" / "sub").mkdir(parents=True)
    with zipfile.ZipFile(src / "empty.zip", "w") as archive:
        archive.writestr("folder/", b"")
    with tarfile.open(src / "empty.tar", "w") as archive:
        archive.add(src / "empty" / "sub", "sub")
    assert_refused(tmp_path, data, f"Step 2 of the patch has nothing to install: {source} holds no files")


def test_the_same_patch_can_be_applied_again(tmp_path):
    game = make_game(tmp_path)
    data = make_patch(tmp_path, {"data/script.dat": b"NEW", "new.txt": b"1"}, [
        {"type": "copy_file", "source": ".", "destination": "{game_dir}/"},
    ])
    assert apply(tmp_path, game, data) is True
    assert apply(tmp_path, game, data) is True


@pytest.mark.parametrize("body, noted", [("exit 0", True), ('echo x > "$3/new.txt"', False), ('rm "$3/game.exe"', False)])
def test_an_installer_that_changed_no_file_is_mentioned(tmp_path, body, noted):
    game = make_game(tmp_path)
    proton = tmp_path / "steamapps" / "common" / "Proton 9.0" / "proton"
    proton.parent.mkdir(parents=True)
    proton.write_text("#!/bin/sh\n" + body + "\n")
    proton.chmod(0o755)
    data = make_patch(tmp_path, {"setup.exe": b"MZ"}, [
        {"type": "run_proton_executable", "source": "setup.exe", "args": ["{game_dir}"]},
    ])
    logs: list = []
    record = {"name": "Sample VN", "path": str(game), "library_path": str(tmp_path), "steam_app_id": "900001"}
    with patch.object(SteamScanner, "get_steam_root", return_value=tmp_path), patch("tests._games.game_record", lambda _game: record):
        assert apply(tmp_path, game, data, logs) is True
    notes = [line for line in logs if isinstance(line, UserNote) and "without changing a file" in line]
    assert len(notes) == noted
    assert PatchExecutionEngine.get_patch_status(game) is True
