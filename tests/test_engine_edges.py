"""Engine edges: Shift-JIS zip names, streamed members, symlinked stage folders,
patch sources kept inside the patch folder, a game's own nested .backup folder,
and 7z/rar members listed for a restore of an older patch."""

import io
import json
import tarfile
import zipfile
import zlib
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from furokuya import patch_execution
from furokuya.backup_manager import BackupManager
from furokuya.exceptions import PatchSecurityError
from furokuya.patch_execution import PatchExecutionEngine

MOVED = BackupManager.MOVED_ASIDE_DIR_NAME


def _game(tmp_path: Path) -> Path:
    game = tmp_path / "Library" / "steamapps" / "common" / "SampleVN"
    (game / "data").mkdir(parents=True)
    (game / "game.exe").write_bytes(b"ORIGINAL-EXE")
    (game / "data" / "script.dat").write_bytes(b"ORIGINAL-SCRIPT")
    return game


def _source(tmp_path: Path) -> Path:
    src = tmp_path / "patches" / "sample"
    src.mkdir(parents=True)
    return src


def _apply(tmp_path: Path, game: Path, patch_data: dict) -> bool:
    game_data = {"name": "Sample VN", "path": str(game), "steam_app_id": "900001"}
    cm = MagicMock(config={"mode": "local"})
    with patch.object(patch_execution, "PATCH_SOURCE_ROOT", tmp_path / "cache" / "patch-sources"):
        return PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None)


def _patch_data(src: Path, *actions: dict) -> dict:
    return {"steam_app_id": "900001", "patch_source_dir": str(src), "actions": list(actions)}


def _sjis_zip(archive: Path, name: str, payload: bytes = b"text") -> bytes:
    """Write a zip whose member name is stored as Shift-JIS bytes without the UTF-8 flag."""
    sjis_name = name.encode("cp932")
    placeholder = b"A" * (len(sjis_name) - 4) + b".txt"
    assert sjis_name.endswith(b".txt")
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr(placeholder.decode("ascii"), payload)
    raw = archive.read_bytes()
    assert raw.count(placeholder) == 2  # local header and central directory
    archive.write_bytes(raw.replace(placeholder, sjis_name))
    return sjis_name


def _steam_restore(game: Path, patch_data, logs):
    with patch.object(PatchExecutionEngine, "_spawn_steam_validate", return_value=True):
        return PatchExecutionEngine.restore_via_steam(
            {"name": "Sample VN", "path": str(game), "steam_app_id": "900001"},
            patch_data,
            logs.append,
        )


# ---------------------------------------------------------------- Shift-JIS zip names


def test_shift_jis_zip_member_name_is_decoded_as_cp932(tmp_path):
    # Ported from the audit repro, which saw the name come out as cp437 mojibake.
    archive = tmp_path / "jp.zip"
    _sjis_zip(archive, "日本語.txt")
    out = tmp_path / "out"
    out.mkdir()
    with zipfile.ZipFile(archive) as zf:
        PatchExecutionEngine._safe_extract_zip(zf, out)
    assert [p.name for p in out.iterdir()] == ["日本語.txt"]
    assert (out / "日本語.txt").read_bytes() == b"text"


def test_shift_jis_name_with_a_backslash_trail_byte_stays_one_file(tmp_path):
    # The second byte of "ソ" in Shift-JIS is 0x5C, a backslash in cp437.
    archive = tmp_path / "jp.zip"
    raw_name = _sjis_zip(archive, "ソフト.txt")
    assert b"\\" in raw_name
    out = tmp_path / "out"
    out.mkdir()
    with zipfile.ZipFile(archive) as zf:
        PatchExecutionEngine._safe_extract_zip(zf, out)
    assert [p.name for p in out.iterdir()] == ["ソフト.txt"]
    assert (out / "ソフト.txt").is_file()


def test_utf8_flagged_and_plain_ascii_zip_names_are_unchanged(tmp_path):
    archive = tmp_path / "mixed.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("音声/voice.ogg", b"utf8 flagged")  # Python sets the UTF-8 flag
        zf.writestr("plain/readme.txt", b"ascii")
    out = tmp_path / "out"
    out.mkdir()
    with zipfile.ZipFile(archive) as zf:
        PatchExecutionEngine._safe_extract_zip(zf, out)
    assert (out / "音声" / "voice.ogg").read_bytes() == b"utf8 flagged"
    assert (out / "plain" / "readme.txt").read_bytes() == b"ascii"


def test_apply_installs_and_records_a_shift_jis_member_under_its_real_name(tmp_path):
    game = _game(tmp_path)
    src = _source(tmp_path)
    _sjis_zip(src / "patch.zip", "台詞.txt", b"translated")
    data = _patch_data(src, {"type": "extract_archive", "source": "patch.zip", "destination": "{game_dir}"})

    assert _apply(tmp_path, game, data) is True

    assert (game / "台詞.txt").read_bytes() == b"translated"
    tracking = json.loads((game / ".patch_applied.json").read_text())
    assert "台詞.txt" in tracking["added_files"]
    # A restore of an older patch guesses the same name from the archive.
    assert PatchExecutionEngine._archive_members(src / "patch.zip") == [
        ("台詞.txt", len(b"translated"), zlib.crc32(b"translated"))
    ]


# ---------------------------------------------------------------- streamed members


class _NoWholeReadZip(zipfile.ZipFile):
    """A real zip that refuses to hand out a whole member in one bytes object."""

    def read(self, name, pwd=None):  # type: ignore[override]
        raise AssertionError("zip member read whole into memory")


def test_zip_members_are_streamed_not_read_whole(tmp_path, monkeypatch):
    monkeypatch.setattr(PatchExecutionEngine, "_MEMBER_CHUNK_BYTES", 7)
    payload = bytes(range(256)) * 40
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("data/big.bin", payload)
    buffer.seek(0)
    out = tmp_path / "out"
    out.mkdir()
    with _NoWholeReadZip(buffer) as zf:
        PatchExecutionEngine._safe_extract_zip(zf, out)
    assert (out / "data" / "big.bin").read_bytes() == payload


class _RecordingStream(io.BytesIO):
    def __init__(self, data: bytes):
        super().__init__(data)
        self.requests: list = []

    def read(self, size=-1):  # type: ignore[override]
        self.requests.append(size)
        return super().read(size)


def test_write_new_file_copies_a_stream_in_bounded_chunks(tmp_path, monkeypatch):
    monkeypatch.setattr(PatchExecutionEngine, "_MEMBER_CHUNK_BYTES", 5)
    stream = _RecordingStream(b"0123456789abcdef")
    PatchExecutionEngine._write_new_file(tmp_path / "out.bin", stream)
    assert (tmp_path / "out.bin").read_bytes() == b"0123456789abcdef"
    assert stream.requests and all(0 < size <= 5 for size in stream.requests)


def test_manual_tar_extraction_streams_members(tmp_path, monkeypatch):
    monkeypatch.setattr(PatchExecutionEngine, "_MEMBER_CHUNK_BYTES", 3)
    archive_path = tmp_path / "patch.tar"
    payload = b"streamed tar member"
    with tarfile.open(archive_path, "w") as archive:
        info = tarfile.TarInfo("data/note.txt")
        info.size = len(payload)
        archive.addfile(info, io.BytesIO(payload))
    out = tmp_path / "out"
    out.mkdir()
    with tarfile.open(archive_path) as archive:
        PatchExecutionEngine._extract_tar_manually(archive, out)
    assert (out / "data" / "note.txt").read_bytes() == payload


# ---------------------------------------------------------------- symlinked folders in the stage


def test_apply_refuses_to_write_through_a_game_folder_link_that_leaves_the_install(tmp_path):
    game = _game(tmp_path)
    shared = tmp_path / "shared-data"
    shared.mkdir()
    (shared / "voice.pak").write_bytes(b"SHARED")
    (game / "voices").symlink_to(shared, target_is_directory=True)
    src = _source(tmp_path)
    with zipfile.ZipFile(src / "patch.zip", "w") as zf:
        zf.writestr("voices/voice.pak", b"PATCHED")
        zf.writestr("voices/extra.pak", b"NEW")
    data = _patch_data(src, {"type": "extract_archive", "source": "patch.zip", "destination": "{game_dir}"})

    with pytest.raises(PatchSecurityError, match="voices"):
        _apply(tmp_path, game, data)

    assert (shared / "voice.pak").read_bytes() == b"SHARED"
    assert not (shared / "extra.pak").exists()
    assert (game / "voices").is_symlink()
    assert not (game / ".patch_applied.json").exists()


def test_apply_writes_through_a_game_folder_link_that_stays_inside_the_install(tmp_path):
    game = _game(tmp_path)
    (game / "data_v2").mkdir()
    (game / "data_v2" / "voice.pak").write_bytes(b"ORIGINAL")
    (game / "voices").symlink_to("data_v2", target_is_directory=True)
    src = _source(tmp_path)
    (src / "payload" / "voices").mkdir(parents=True)
    (src / "payload" / "voices" / "voice.pak").write_bytes(b"PATCHED")
    data = _patch_data(src, {"type": "copy_file", "source": "payload", "destination": "{game_dir}"})

    assert _apply(tmp_path, game, data) is True
    assert (game / "voices").is_symlink()
    assert (game / "data_v2" / "voice.pak").read_bytes() == b"PATCHED"


def test_merge_tree_without_a_confine_root_refuses_any_linked_folder(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    dest = tmp_path / "dest"
    dest.mkdir()
    (dest / "data").symlink_to(outside, target_is_directory=True)
    src = tmp_path / "src"
    (src / "data").mkdir(parents=True)
    (src / "data" / "file.bin").write_bytes(b"x")
    with pytest.raises(PatchSecurityError, match="Symlink traversal"):
        PatchExecutionEngine._merge_tree(src, dest)
    assert not (outside / "file.bin").exists()


# ---------------------------------------------------------------- source confinement


@pytest.mark.parametrize("action_type", ["copy_file", "extract_archive"])
def test_apply_refuses_an_absolute_source_outside_the_patch_folder(tmp_path, action_type):
    game = _game(tmp_path)
    private = tmp_path / "private"
    private.mkdir()
    secret = private / "secret.txt"
    secret.write_text("private")
    with zipfile.ZipFile(private / "secret.zip", "w") as zf:
        zf.writestr("secret.txt", "private")
    src = _source(tmp_path)
    source = str(secret) if action_type == "copy_file" else str(private / "secret.zip")
    data = _patch_data(src, {"type": action_type, "source": source, "destination": "{game_dir}/"})

    with pytest.raises(PatchSecurityError, match="outside the patch folder"):
        _apply(tmp_path, game, data)
    assert not (game / "secret.txt").exists()
    assert not (game / "secret.zip").exists()


def test_apply_refuses_a_dotdot_source(tmp_path):
    game = _game(tmp_path)
    (tmp_path / "private").mkdir()
    (tmp_path / "private" / "secret.txt").write_text("private")
    src = _source(tmp_path)
    # The working copy sits at <tmp>/cache/patch-sources/furokuya_*, so this
    # climbs to <tmp>/private/secret.txt.
    data = _patch_data(
        src, {"type": "copy_file", "source": "../../../private/secret.txt", "destination": "{game_dir}/"}
    )
    with pytest.raises(PatchSecurityError, match="outside the patch folder"):
        _apply(tmp_path, game, data)
    assert not (game / "secret.txt").exists()


def test_resolve_action_source_keeps_paths_inside_the_folder(tmp_path):
    root = tmp_path / "patch"
    (root / "sub").mkdir(parents=True)
    assert PatchExecutionEngine._resolve_action_source("sub/../sub", root) == (root / "sub").resolve()
    assert PatchExecutionEngine._resolve_action_source("", root) == root.resolve()
    assert PatchExecutionEngine._resolve_action_source(".", root) == root.resolve()
    (root / "escape").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(PatchSecurityError):
        PatchExecutionEngine._resolve_action_source("escape/other", root)


# ---------------------------------------------------------------- nested .backup folders


def test_clone_keeps_a_nested_backup_folder_and_skips_only_the_root_one(tmp_path):
    # Ported from the audit repro, which saw data/.backup dropped from the stage.
    live = tmp_path / "live"
    (live / "data" / ".backup").mkdir(parents=True)
    (live / "data" / ".backup" / "engine.cfg").write_bytes(b"game file")
    (live / ".backup").mkdir()
    (live / ".backup" / "furokuya.bin").write_bytes(b"furokuya store")
    stage = tmp_path / "stage"
    BackupManager._clone_tree(live, stage, skip_dir_names={BackupManager.BACKUP_DIR_NAME})
    assert (stage / "data" / ".backup" / "engine.cfg").read_bytes() == b"game file"
    assert not (stage / ".backup").exists()


def test_apply_and_restore_keep_a_games_own_nested_backup_folder(tmp_path):
    game = _game(tmp_path)
    (game / "data" / ".backup").mkdir()
    (game / "data" / ".backup" / "engine.cfg").write_bytes(b"game file")
    src = _source(tmp_path)
    (src / "script.dat").write_bytes(b"TRANSLATED")
    data = _patch_data(src, {"type": "copy_file", "source": "script.dat", "destination": "{game_dir}/data/script.dat"})

    assert _apply(tmp_path, game, data) is True
    assert (game / "data" / ".backup" / "engine.cfg").read_bytes() == b"game file"
    _, manifest = BackupManager.get_latest_backup(game)
    assert "data/.backup/engine.cfg" in manifest["files"]

    assert BackupManager.restore_backup(game) is True
    assert (game / "data" / ".backup" / "engine.cfg").read_bytes() == b"game file"
    assert (game / "data" / "script.dat").read_bytes() == b"ORIGINAL-SCRIPT"
    assert not (game / MOVED).exists()


def test_restore_keeps_a_nested_backup_folder_an_older_backup_does_not_list(tmp_path):
    game = _game(tmp_path)
    BackupManager.create_backup(game, "900001", "Sample VN")
    # Older Furokuya backups skipped nested .backup folders, so the manifest lacks it.
    (game / "data" / ".backup").mkdir()
    (game / "data" / ".backup" / "engine.cfg").write_bytes(b"game file")
    (game / "stray.txt").write_text("unknown")

    assert BackupManager.restore_backup(game) is True

    assert (game / "data" / ".backup" / "engine.cfg").read_bytes() == b"game file"
    aside = next((game / MOVED).iterdir())
    assert (aside / "stray.txt").exists()
    assert not (aside / "data").exists()


def test_steam_restore_keeps_a_nested_backup_folder_an_older_backup_does_not_list(tmp_path):
    game = _game(tmp_path)
    BackupManager.create_backup(game, "900001", "Sample VN")
    (game / "data" / ".backup").mkdir()
    (game / "data" / ".backup" / "engine.cfg").write_bytes(b"game file")
    (game / ".patch_applied.json").write_text(
        json.dumps({"added_files": [], "replaced_files": [], "file_list_complete": True})
    )
    logs: list = []

    assert _steam_restore(game, {"steam_app_id": "900001", "actions": []}, logs) is True
    assert (game / "data" / ".backup" / "engine.cfg").read_bytes() == b"game file"


def test_is_nested_backup_path():
    assert BackupManager.is_nested_backup_path("data/.backup/engine.cfg")
    assert BackupManager.is_nested_backup_path("data/.backup")
    assert not BackupManager.is_nested_backup_path(".backup/backup_1/manifest.json")
    assert not BackupManager.is_nested_backup_path("data/backup/engine.cfg")


# ---------------------------------------------------------------- 7z/rar members of an older patch


def _fake_7z(tool_bin: Path, listing: str) -> None:
    tool_bin.mkdir(exist_ok=True)
    script = tool_bin / "7z"
    script.write_text("#!/bin/sh\nprintf '%s' '" + listing + "'\n")
    script.chmod(0o755)


_LISTING = (
    "Path = sub\nFolder = +\nAttributes = D\n\n"
    "Path = sub/from7z.bin\nSize = 7\nAttributes = A\n\n"
    "Path = top.bin\nSize = 3\nAttributes = A\n"
)


@pytest.mark.parametrize("suffix", [".7z", ".rar"])
def test_archive_members_lists_7z_and_rar_with_7z(tmp_path, monkeypatch, suffix):
    _fake_7z(tmp_path / "toolbin", _LISTING)
    monkeypatch.setenv("FUROKUYA_TOOL_BIN", str(tmp_path / "toolbin"))
    archive = tmp_path / f"patch{suffix}"
    archive.write_bytes(b"placeholder")
    assert PatchExecutionEngine._archive_members(archive) == [("sub/from7z.bin", 7, None), ("top.bin", 3, None)]


def test_archive_members_without_7z_reports_uncheckable(tmp_path, monkeypatch):
    empty = tmp_path / "no-tools"
    empty.mkdir()
    monkeypatch.setenv("FUROKUYA_TOOL_BIN", str(empty))
    monkeypatch.setenv("PATH", str(empty))
    archive = tmp_path / "patch.7z"
    archive.write_bytes(b"placeholder")
    assert PatchExecutionEngine._archive_members(archive) is None


def test_archive_members_with_a_failing_7z_reports_uncheckable(tmp_path, monkeypatch):
    tool_bin = tmp_path / "toolbin"
    tool_bin.mkdir()
    script = tool_bin / "7z"
    script.write_text("#!/bin/sh\nexit 2\n")
    script.chmod(0o755)
    monkeypatch.setenv("FUROKUYA_TOOL_BIN", str(tool_bin))
    archive = tmp_path / "patch.7z"
    archive.write_bytes(b"placeholder")
    assert PatchExecutionEngine._archive_members(archive) is None


def test_steam_restore_of_an_older_7z_patch_moves_its_members_aside(tmp_path, monkeypatch):
    _fake_7z(tmp_path / "toolbin", _LISTING)
    monkeypatch.setenv("FUROKUYA_TOOL_BIN", str(tmp_path / "toolbin"))
    game = _game(tmp_path)
    (game / "sub").mkdir()
    (game / "sub" / "from7z.bin").write_bytes(b"from 7z")
    (game / "top.bin").write_bytes(b"top")
    (game / ".patch_applied.json").write_text("{}")  # older Furokuya: no file list
    src = _source(tmp_path)
    (src / "patch.7z").write_bytes(b"placeholder")
    data = _patch_data(src, {"type": "extract_archive", "source": "patch.7z", "destination": "{game_dir}"})
    logs: list = []

    assert _steam_restore(game, data, logs) is True

    assert not (game / "sub" / "from7z.bin").exists()
    assert not (game / "top.bin").exists()
    aside = next((game / MOVED).iterdir())
    assert (aside / "sub" / "from7z.bin").read_bytes() == b"from 7z"
    assert (aside / "top.bin").read_bytes() == b"top"
    assert (game / "game.exe").read_bytes() == b"ORIGINAL-EXE"
    assert not any("patch.7z" in line for line in logs)
