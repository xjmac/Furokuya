"""Small games and patches on disk, shared by the engine tests."""

import errno
import os
import shutil
from pathlib import Path
from unittest.mock import MagicMock, patch

from vnpatchmanager import backup_manager, patch_execution
from vnpatchmanager.patch_execution import PatchExecutionEngine

APP_ID = "900001"


def make_game(tmp_path: Path) -> Path:
    game = tmp_path / "SampleVN"
    (game / "data").mkdir(parents=True)
    (game / "game.exe").write_bytes(b"ORIGINAL-EXE")
    (game / "data" / "script.dat").write_bytes(b"ORIGINAL-SCRIPT")
    return game


def make_patch(tmp_path: Path, files: dict, actions: list | None = None) -> dict:
    """A patch folder holding ``files``; by default each one is copied to the same path."""
    src = tmp_path / "patches" / "sample"
    for rel, payload in files.items():
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_bytes(payload)
    if actions is None:
        actions = [
            {"type": "copy_file", "source": rel, "destination": "{game_dir}/" + rel} for rel in files
        ]
    return {"steam_app_id": APP_ID, "patch_source_dir": str(src), "actions": actions}


def game_record(game: Path) -> dict:
    return {"name": "Sample VN", "path": str(game), "steam_app_id": APP_ID}


def apply(tmp_path: Path, game: Path, patch_data: dict, logs: list | None = None) -> bool:
    cm = MagicMock(config={"mode": "local"})
    with patch.object(patch_execution, "PATCH_SOURCE_ROOT", tmp_path / "cache" / "patch-sources"):
        return PatchExecutionEngine.apply_patch(
            game_record(game), patch_data, cm, (logs if logs is not None else []).append
        )


def steam_restore(game: Path, patch_data=None, logs: list | None = None) -> bool:
    with patch.object(PatchExecutionEngine, "_spawn_steam_validate", return_value=True):
        return PatchExecutionEngine.restore_via_steam(
            game_record(game), patch_data, (logs if logs is not None else []).append
        )


def snapshot(root: Path) -> dict:
    """Every entry under ``root``: file bytes, link targets, folders."""
    found: dict = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_symlink():
            found[rel] = ("link", os.readlink(path))
        elif path.is_dir():
            found[rel] = ("dir",)
        else:
            found[rel] = ("file", path.read_bytes())
    return found


def without_backup(tree: dict) -> dict:
    return {rel: entry for rel, entry in tree.items() if not rel.startswith(".backup")}


def leftovers(parent: Path) -> list:
    return [p.name for p in parent.iterdir() if ".vnpm-" in p.name]


def flushing(monkeypatch, meanwhile) -> None:
    """``meanwhile`` happens while the changed game is written to the drive, right before the swap."""
    real_flush = backup_manager.flush_tree

    def flush(*args):
        real_flush(*args)
        meanwhile()

    monkeypatch.setattr(backup_manager, "flush_tree", flush)


def make_unreadable(monkeypatch, folder: Path) -> None:
    """Listing ``folder`` fails, as on a drive with a read error or a locked folder."""
    real_scandir = os.scandir

    def scandir(path="."):
        if isinstance(path, (str, os.PathLike)) and Path(path) == folder:
            raise PermissionError(errno.EACCES, "Permission denied", str(path))
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir)


def make_steam_game(tmp_path: Path, build: str = "111", flags: str = "4") -> Path:
    """The game in a Steam library below ``tmp_path / "Steam"``, with its app manifest."""
    game = make_game(tmp_path / "Steam" / "steamapps" / "common")
    write_app_manifest(game, build, flags)
    return game


def write_app_manifest(game: Path, build: str = "111", flags: str = "4") -> Path:
    path = game.parent.parent / f"appmanifest_{APP_ID}.acf"
    path.write_text(
        f'"AppState"\n{{\n"appid" "{APP_ID}"\n"name" "Sample VN"\n"installdir" "{game.name}"\n'
        f'"StateFlags" "{flags}"\n"buildid" "{build}"\n}}\n'
    )
    return path


def cut_off_between_the_renames(game: Path) -> None:
    """The state a crash leaves right after the live folder was renamed away."""
    shutil.copytree(game, game.with_name(f".{game.name}.vnpm-stage-cut"), dirs_exist_ok=True)
    game.rename(game.with_name(f".{game.name}.vnpm-old"))
