"""Runs one game action again and again, each time killed one file operation later. See test_killed_at_every_step.py.

Its own process, because it forks: ``python -m tests._crash_driver FOLDER ACTION [no-hardlinks] [light]``.
Prints the number of steps, or what was wrong after which one.
"""

import errno
import json
import os
import shutil
import signal
import sys
import traceback
from pathlib import Path
from unittest.mock import MagicMock, patch

from tests._games import make_game, make_patch, snapshot
from furokuya import patch_execution
from furokuya.backup_manager import BackupManager
from furokuya.patch_execution import PatchExecutionEngine
from furokuya.swap_recovery import put_back_missing_game

# Everything that changes names or permissions on a drive, and the flushes.
OPERATIONS = ("replace", "rename", "link", "symlink", "unlink", "remove", "rmdir", "mkdir", "chmod", "fsync")
LIGHT = "light" in sys.argv
OWN_ENTRIES = (".backup", ".patch_applied.json", ".furokuya-moved-aside", BackupManager.SWAP_MARKER_NAME)


def game_files(game: Path) -> dict:
    return {rel: entry for rel, entry in snapshot(game).items() if not rel.startswith(OWN_ENTRIES)}


def run(action: str, folder: Path) -> None:
    game = folder / "SampleVN"
    record = {"name": "Sample VN", "path": str(game), "steam_app_id": "900001"}
    if action == "restore":
        assert PatchExecutionEngine.rollback_patch(record) is True
    elif action == "steam-restore":
        assert PatchExecutionEngine.restore_via_steam(record) is True
    else:
        patch_data = json.loads((folder.parent / f"{action}.json").read_text())
        config = MagicMock(config={"mode": "local"})
        kind = "light" if LIGHT else "full"
        assert PatchExecutionEngine.apply_patch(record, patch_data, config, lambda _line: None, backup=kind) is True


def prepare(folder: Path, action: str) -> None:
    """The game before ``action``: not patched for the first patch, else with one patch and a save made since."""
    game = make_game(folder)
    (game / "savedata").mkdir()
    (game / "savedata" / "slot1.sav").write_bytes(b"FIRST SAVE")
    first = make_patch(folder.parent / "one", {"game.exe": b"PATCH-1", "data/new.dat": b"NEW", "extra/a.dat": b"A"})
    second = make_patch(folder.parent / "two", {"game.exe": b"PATCH-2", "data/script.dat": b"PATCH-2"})
    (folder.parent / "patch.json").write_text(json.dumps(first))
    (folder.parent / "second-patch.json").write_text(json.dumps(second))
    if action != "patch":
        run("patch", folder)
        (game / "savedata" / "slot2.sav").write_bytes(b"SAVED AFTER THE PATCH")
        (game / "notes.txt").write_bytes(b"MINE")


def killed_at(step: int, action: str, folder: Path) -> bool:
    """Run ``action`` in a child that dies right before its file operation number ``step``. False when it got through."""
    pid = os.fork()
    if pid == 0:
        done = 0

        def counted(real):
            def call(*args, **kwargs):
                nonlocal done
                done += 1
                if done == step:
                    os.kill(os.getpid(), signal.SIGKILL)
                return real(*args, **kwargs)
            return call

        try:
            for name in OPERATIONS:
                setattr(os, name, counted(getattr(os, name)))
            run(action, folder)
            os._exit(0)
        except BaseException:
            traceback.print_exc()
            os._exit(1)
    _pid, status = os.waitpid(pid, 0)
    if os.WIFSIGNALED(status):
        return True
    assert os.WEXITSTATUS(status) == 0, "the action itself failed"
    return False


def check(action: str, folder: Path, before: dict, after: dict, original: dict) -> None:
    """The game is complete, as it was before or after the action, and the next action works."""
    game = folder / "SampleVN"
    put_back_missing_game(game)  # what the next library scan does
    found = game_files(game)
    assert found in (before, after), f"the game is neither as before nor as after: {sorted(found)}"
    reusable = BackupManager.backup_to_reuse(game) is not None
    if LIGHT and not reusable and action in ("restore", "steam-restore"):
        # The light backup goes with the patch. The next one makes its own.
        assert found == after, "the backup is gone, but the patch is not"
        run("patch", folder)
        after = found
    elif action != "patch":
        assert reusable, "the backup is gone or damaged"
    if action not in ("restore", "steam-restore"):
        run(action, folder)
        assert game_files(game) == after, "the same action again gives another result"
        assert not BackupManager.has_interrupted_swap(game), "the old copy is still there"
    run("restore", folder)
    saves = {rel: entry for rel, entry in before.items() if rel.startswith("savedata")}
    # A light backup leaves alone what is not of the patch. Restore via Steam leaves replaced files to Steam.
    expected = after if LIGHT and action.endswith("restore") else {**original, **saves}
    if LIGHT and "notes.txt" in before:
        expected = {**expected, "notes.txt": before["notes.txt"]}
    if LIGHT and action == "steam-restore" and reusable:
        expected = {**original, **saves, "notes.txt": before["notes.txt"]}
    assert game_files(game) == expected, "the restore does not give the original game and the saves"
    left = [path.name for path in folder.iterdir() if ".furokuya-" in path.name]
    assert left == [], f"left on the drive: {left}"


def main() -> None:
    work, action = Path(sys.argv[1]), sys.argv[2]
    patches = [
        patch.object(patch_execution, "PATCH_SOURCE_ROOT", work / "cache" / "patch-sources"),
        patch("furokuya.install_lock.LOCK_DIR", work / "cache" / "locks"),
        patch.object(PatchExecutionEngine, "_spawn_steam_validate", return_value=True),
        patch.object(BackupManager, "require_game_closed"),  # looks at every process; not what is tested here
    ]
    if "no-hardlinks" in sys.argv:
        patches.append(patch("os.link", side_effect=OSError(errno.EPERM, "Operation not permitted")))
    for item in patches:
        item.start()
    prepare(work / "template", action)
    original = game_files(make_game(work / "original"))
    before = game_files(work / "template" / "SampleVN")

    def fresh(name: str) -> Path:
        # With hardlinks inside the game, as Furokuya leaves it, but none to the template.
        folder = work / name
        shutil.copytree(work / "template", folder, symlinks=True)
        return folder

    folder = fresh("unharmed")
    run(action, folder)
    after = game_files(folder / "SampleVN")
    assert after != before
    step, killed = 0, True
    while killed:
        step += 1
        folder = fresh(f"step-{step}")
        killed = killed_at(step, action, folder)
        try:
            check(action, folder, before, after, original)
        except Exception as exc:
            traceback.print_exc()
            sys.exit(f"after step {step}: {type(exc).__name__}: {exc}")
        shutil.rmtree(folder)
    print(f"{step - 1} steps")


if __name__ == "__main__":
    main()
