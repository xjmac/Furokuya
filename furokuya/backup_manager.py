import contextlib
import os
import json
import shutil
import stat
import hashlib
import tempfile
import time
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, NamedTuple, Optional, Set, Tuple, Union
from .disk_space import SpaceCheck, can_hardlink, tree_size
from .exceptions import BackupBuildMismatchError, BackupDamagedError, BackupError, BackupUnreadableError
from .running_game import require_not_running
from .safe_write import atomic_write_text
from .save_paths import is_save_path
from .steam_app_state import read_app_state
from .tree_files import copy_folder_modes, flush_folder, flush_tree, remove_tree
from .types import BACKUP_FULL, BACKUP_LIGHT, BACKUP_NONE, HeldNotes, UserNote, file_progress, tell_user

logger = logging.getLogger(__name__)


class _Backup(NamedTuple):
    """One of Furokuya's backup folders, as it was found."""

    folder: Path
    manifest: Dict[str, Any]  # empty when it cannot be read
    timestamp: float
    problem: str  # why it cannot be restored, "" when nothing is known to be wrong


class BackupStatus(NamedTuple):
    """What a scan shows about the backup of a game."""

    exists: bool
    clean: bool
    unreadable: bool  # it cannot be told; the other two are False then


class BackupManager:
    """Manages creation, verification, and atomic rollback of game backups."""

    BACKUP_DIR_NAME = ".backup"
    MANIFEST_NAME = "manifest.json"
    TRACKING_FILE_NAME = ".patch_applied.json"
    # Files a restore cannot account for are moved here, under a dated folder,
    # instead of being deleted.
    MOVED_ASIDE_DIR_NAME = ".furokuya-moved-aside"
    _OLD_SUFFIX = ".furokuya-old"
    _KEPT_OLD_SUFFIX = ".furokuya-old-kept-"
    _STAGE_PREFIX = ".furokuya-stage-"
    # Written into a stage just before it is swapped in. Its presence in the
    # install proves the swap finished, so a leftover .furokuya-old is safe to delete.
    SWAP_MARKER_NAME = ".furokuya-swap-complete"
    # The manifest key holding the Steam build id the backup was taken from.
    BUILD_ID_KEY = "steam_build_id"
    # The game's own links (path -> target) and empty folders. A backup from an
    # older Furokuya has neither key: it stored a linked file as a plain copy and
    # left out links to folders and empty folders.
    # Added to a manifest when the user restored this backup over a newer build:
    # which files that made older. See ``_older_files_state``.
    RESTORED_OVER_KEY = "restored_over"
    LINKS_KEY = "links"
    EMPTY_DIRS_KEY = "empty_dirs"
    # A light backup holds only the originals of what the patches replaced or
    # deleted, and lists what they added. It goes with the patch: a restore uses it up.
    LIGHT_KEY = "light"
    ADDED_KEY = "added_files"
    # What to do without a good backup. Restore via Steam is refused for a game that
    # is not from Steam, and the folder does not tell which kind it is.
    ORIGINAL_FILES_ADVICE = (
        "Use Restore via Steam to get the original files (install a game that is not from Steam again)."
    )
    INSTEAD_ADVICE = "Use Restore via Steam instead (install a game that is not from Steam again)."
    # Archives and the trees they unpack. A restored game backup is not capped.
    MAX_BOUND_FILES = 100_000
    MAX_BOUND_BYTES = 32 * 1024 ** 3

    @staticmethod
    def is_protected_save_path(relative_path: Union[str, Path]) -> bool:
        """Return True for user save files that rollback keeps in place.

        Rollback never deletes or overwrites these. Other files the patch did not
        add are moved aside, not deleted.

        The names that count as saves are listed in ``save_paths``.
        """
        return is_save_path(str(relative_path))

    @staticmethod
    def walk_tree(root: Union[str, Path]) -> Iterator[Tuple[str, List[str], List[str]]]:
        """``os.walk`` without following links, raising when a folder cannot be read.

        Plain ``os.walk`` leaves an unreadable folder out without a word. A stage
        or backup built that way misses files, and the swap would then delete the
        only copy of them.
        """
        root = Path(root)

        def _fail(exc: OSError) -> None:
            shown = str(exc.filename or root)
            try:
                shown = Path(shown).relative_to(root).as_posix()
            except ValueError:
                pass
            raise BackupError(
                f"Cannot read the folder '{shown}' in '{root.name}': {exc.strerror or exc}. "
                "Nothing was changed."
            ) from exc

        return os.walk(root, followlinks=False, onerror=_fail)

    @staticmethod
    def fingerprint_tree(install_dir: Union[str, Path]) -> Dict[str, tuple]:
        """Stat fingerprint of the live install, without Furokuya's ``<install>/.backup`` and swap marker.

        Two equal fingerprints mean no file or link was added, removed, replaced
        or written in between. The marker is left out because Furokuya removes it
        itself when it deletes the old copy of an earlier swap.
        """
        install_dir = Path(install_dir)
        fingerprint: Dict[str, tuple] = {}
        for root, dirs, files in BackupManager.walk_tree(install_dir):
            root_path = Path(root)
            if root_path == install_dir:
                dirs[:] = [d for d in dirs if d != BackupManager.BACKUP_DIR_NAME]
                files = [name for name in files if name != BackupManager.SWAP_MARKER_NAME]
            for name in files + [d for d in dirs if (root_path / d).is_symlink()]:
                path = root_path / name
                try:
                    st = path.lstat() if path.is_symlink() else path.stat()
                except OSError:
                    continue
                rel = str(path.relative_to(install_dir))
                fingerprint[rel] = (st.st_dev, st.st_ino, st.st_size, getattr(st, "st_mtime_ns", st.st_mtime))
        return fingerprint

    @staticmethod
    def real_install_dir(install_dir: Union[str, Path]) -> Path:
        """The real folder of an install that may be reached through a link.

        Stages, swaps and recovery work beside the real folder: renaming the link
        would replace it and leave the game behind. Steam's app manifest is found
        from the path Steam uses, so build ids are read with the unresolved path.
        """
        return Path(install_dir).resolve()

    @staticmethod
    def _old_tree_path(install_dir: Path) -> Path:
        return install_dir.parent / f".{install_dir.name}{BackupManager._OLD_SUFFIX}"

    @staticmethod
    def is_furokuya_entry(relative_path: Union[str, Path]) -> bool:
        """True for Furokuya's own top-level entries: the backup store, the tracking
        file, and the moved-aside folder. These are never patch or game files."""
        parts = Path(str(relative_path).replace("\\", "/")).parts
        if not parts:
            return False
        if len(parts) == 1 and parts[0] in (
            BackupManager.TRACKING_FILE_NAME,
            BackupManager.SWAP_MARKER_NAME,
        ):
            return True
        return parts[0] in (BackupManager.BACKUP_DIR_NAME, BackupManager.MOVED_ASIDE_DIR_NAME)

    @staticmethod
    def require_game_closed(install_dir: Union[str, Path]) -> None:
        """Raise ``GameRunningError`` when a program uses the install.

        Another Furokuya window or daemon may be reading Furokuya's own files in there.
        """
        require_not_running(BackupManager.real_install_dir(install_dir), BackupManager.is_furokuya_entry)

    @staticmethod
    def is_nested_backup_path(relative_path: Union[str, Path]) -> bool:
        """True for a path inside (or naming) a game's own ``.backup`` folder below the root.

        Only ``<install>/.backup`` belongs to Furokuya. Backups taken by older Furokuya
        versions skipped nested ``.backup`` folders, so their manifests do not
        list these files; restore keeps them in place instead of moving them aside.
        """
        parts = Path(str(relative_path).replace("\\", "/")).parts
        return len(parts) > 1 and BackupManager.BACKUP_DIR_NAME in parts[1:]

    @staticmethod
    def read_file_record(install_dir: Union[str, Path]) -> Optional[Dict[str, Any]]:
        """Return the files the applied patch added and replaced, or None.

        The lists come from ``.patch_applied.json``. A patch applied by an older
        Furokuya has no lists, and None is returned. ``complete`` is False when the
        lists were started on top of such an older patch, so they may miss files.
        """
        tracking = Path(install_dir) / BackupManager.TRACKING_FILE_NAME
        if tracking.is_symlink() or not tracking.is_file():
            return None
        try:
            data = json.loads(tracking.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        added = data.get("added_files")
        if not isinstance(added, list) or not all(isinstance(item, str) for item in added):
            return None
        replaced = data.get("replaced_files")
        if not isinstance(replaced, list) or not all(isinstance(item, str) for item in replaced):
            replaced = []
        return {
            "added": set(added),
            "replaced": set(replaced),
            "complete": data.get("file_list_complete", True) is not False,
        }

    @staticmethod
    def _entry_parts(relative: object) -> Optional[List[str]]:
        """Components of a recorded path, or None if it could leave its root.

        Furokuya records paths as they are on disk, so a name is taken literally: on
        Linux a backslash, an outer space or a colon is part of a file name.
        Only ``/`` separates folders. An absolute path, a Windows drive path
        (``C:/...``) and ``..`` between either kind of slash are refused.
        """
        if not isinstance(relative, str) or "\0" in relative:
            return None
        if relative.startswith("/") or (relative[:1].isalpha() and relative[1:3] == ":/"):
            return None
        if ".." in relative.replace("\\", "/").split("/"):
            return None
        return [part for part in relative.split("/") if part not in ("", ".")] or None

    @staticmethod
    def confined_entry(root: Union[str, Path], relative: object) -> Optional[Path]:
        """Return ``relative`` under ``root``, or None if it could leave ``root``.

        Unlike ``_manifest_destination`` the last component is not resolved, so a
        symlink can be removed or moved without following it.
        """
        parts = BackupManager._entry_parts(relative)
        if parts is None:
            return None
        root = Path(root)
        entry = root.joinpath(*parts)
        try:
            if not entry.parent.resolve().is_relative_to(root.resolve()):
                return None
        except OSError:
            return None
        return entry

    @staticmethod
    def new_moved_aside_dir(root: Union[str, Path]) -> Path:
        """Return an unused dated folder under ``root/.furokuya-moved-aside``. Not created."""
        base = Path(root) / BackupManager.MOVED_ASIDE_DIR_NAME
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        candidate = base / stamp
        counter = 1
        while candidate.exists() or candidate.is_symlink():
            candidate = base / f"{stamp}_{counter}"
            counter += 1
        return candidate

    @staticmethod
    def _prepare_moved_aside_parent(aside_dir: Path, relative: str) -> Path:
        """Create the parent of ``aside_dir/relative`` without writing through a symlink."""
        top = aside_dir.parent
        if top.is_symlink():
            top.unlink()
        elif top.exists() and not top.is_dir():
            raise OSError(f"{top.name} is not a directory")
        dest = aside_dir / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        return dest

    @staticmethod
    def move_aside(root: Union[str, Path], relative: str, aside_dir: Path) -> bool:
        """Rename ``root/relative`` to ``aside_dir/relative``. False when it fails.

        The entry is renamed, never copied or deleted. A symlink is moved as a link.
        """
        root = Path(root)
        source = BackupManager.confined_entry(root, relative)
        if source is None:
            return False
        try:
            dest = BackupManager._prepare_moved_aside_parent(aside_dir, relative)
            os.rename(source, dest)
        except OSError as exc:
            logger.warning("Could not move %s aside: %s", relative, exc)
            return False
        BackupManager.prune_empty_parents(root, source)
        return True

    @staticmethod
    def prune_empty_parents(root: Path, removed: Path) -> None:
        """Remove now-empty directories above ``removed``, stopping at ``root``."""
        root = Path(root)
        current = Path(removed).parent
        while current != root and current.is_relative_to(root):
            try:
                current.rmdir()
            except OSError:
                return
            current = current.parent

    @staticmethod
    def _carry_entry(src: Path, dest: Path) -> None:
        """Put ``src`` at ``dest``: a symlink as a link, a file hardlinked or copied."""
        dest.parent.mkdir(parents=True, exist_ok=True)
        if src.is_symlink():
            dest.symlink_to(os.readlink(src))
            return
        try:
            os.link(src, dest, follow_symlinks=False)
        except OSError:
            BackupManager._place_file(src, dest)

    @staticmethod
    def _put_live_entry(live: Path, stage_root: Path, relative: Path) -> None:
        """Make ``stage_root/relative`` the live file or link again.

        Whatever a patch left there in the stage is dropped, including a file or
        link where the live install has one of the parent folders.
        """
        parent = stage_root
        for part in relative.parent.parts:
            parent = parent / part
            if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
                parent.unlink()
            parent.mkdir(exist_ok=True)
        staged = stage_root / relative
        if staged.is_dir() and not staged.is_symlink():
            shutil.rmtree(staged)
        elif os.path.lexists(staged):
            staged.unlink()
        BackupManager._carry_entry(live, staged)

    @staticmethod
    def _tree_has_files(root: Path) -> bool:
        """True when ``root`` holds any file or symlink. Empty folders do not count.

        A folder that cannot be read may hold files, so it counts as holding some.
        """
        try:
            for _dirpath, dirs, files in BackupManager.walk_tree(root):
                if files:
                    return True
                if any((Path(_dirpath) / d).is_symlink() for d in dirs):
                    return True
        except BackupError:
            return True
        return False

    @staticmethod
    def _has_game_files(install_dir: Path) -> bool:
        """True when the install holds anything besides Furokuya's own entries."""
        for root, dirs, files in BackupManager.walk_tree(install_dir):
            root_path = Path(root)
            if root_path == install_dir:
                dirs[:] = [d for d in dirs if not BackupManager.is_furokuya_entry(d)]
                files = [name for name in files if not BackupManager.is_furokuya_entry(name)]
            if files or any((root_path / d).is_symlink() for d in dirs):
                return True
        return False

    @staticmethod
    def _clear_swap_marker(install_dir: Path) -> None:
        marker = install_dir / BackupManager.SWAP_MARKER_NAME
        if marker.is_symlink() or marker.is_file():
            try:
                marker.unlink()
            except OSError as exc:
                logger.warning("Could not remove swap marker in %s: %s", install_dir.name, exc)

    @staticmethod
    def kept_old_tree_paths(install_dir: Union[str, Path]) -> list:
        """Previous full copies that recovery kept beside the install, oldest first."""
        install_dir = Path(install_dir)
        prefix = f".{install_dir.name}{BackupManager._KEPT_OLD_SUFFIX}"
        try:
            return sorted(p for p in install_dir.parent.iterdir() if p.name.startswith(prefix))
        except OSError:
            return []

    @staticmethod
    def has_interrupted_swap(install_dir: Union[str, Path]) -> bool:
        """True when ``recover_interrupted_swap`` has a previous copy of the game to look at."""
        return os.path.lexists(BackupManager._old_tree_path(Path(install_dir)))

    @staticmethod
    def recover_interrupted_swap(install_dir: Union[str, Path]) -> List[str]:
        """Finish or undo a directory swap that stopped between the two renames.

        ``.furokuya-old`` can be the only full copy of the game, so it is deleted only
        when the install proves the swap finished (it holds the swap marker):

        - install missing: the previous tree is renamed back;
        - install holds the marker: the swap finished, the leftover is removed;
        - install holds no files (for example Steam recreated an empty folder
          after a crash): the empty folder is removed and the previous tree is
          renamed back;
        - otherwise it cannot tell which copy is right, so neither is deleted:
          the previous tree is renamed to ``.{name}.furokuya-old-kept-<time>``.

        The previous tree is never renamed over an install that holds files.
        Returns sentences for the user: about a tree that was kept, or one that
        could not be deleted.
        """
        install_dir = Path(install_dir)
        old = BackupManager._old_tree_path(install_dir)
        if not (old.exists() or old.is_symlink()):
            if install_dir.is_dir():
                BackupManager._clear_swap_marker(install_dir)
            return []
        if not install_dir.exists() and not install_dir.is_symlink():
            logger.warning("Recovering interrupted install swap for %s", install_dir)
            os.replace(old, install_dir)
            return []
        marker = install_dir / BackupManager.SWAP_MARKER_NAME
        if install_dir.is_dir() and not install_dir.is_symlink() and marker.is_file() and not marker.is_symlink():
            return BackupManager._delete_old_tree(install_dir)
        if (
            install_dir.is_dir()
            and not install_dir.is_symlink()
            and not BackupManager._tree_has_files(install_dir)
            and BackupManager._remove_empty_folders(install_dir)
        ):
            logger.warning(
                "Install folder %s was empty but a previous full copy exists; putting it back",
                install_dir.name,
            )
            os.replace(old, install_dir)
            return []
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        kept = install_dir.parent / f".{install_dir.name}{BackupManager._KEPT_OLD_SUFFIX}{stamp}"
        counter = 1
        while kept.exists() or kept.is_symlink():
            kept = install_dir.parent / (
                f".{install_dir.name}{BackupManager._KEPT_OLD_SUFFIX}{stamp}_{counter}"
            )
            counter += 1
        logger.warning(
            "Found a previous copy of %s from an unfinished swap; kept it as %s",
            install_dir.name,
            kept.name,
        )
        os.replace(old, kept)
        return [
            "An earlier patch or restore of this game was cut short, and Furokuya cannot tell which copy of the game is "
            f"the right one. It kept the earlier copy as {kept.name}, next to the game folder in {kept.parent}. "
            + BackupManager.KEPT_COPY_ADVICE
        ]

    # Also shown on the game page (left_copies.py).
    KEPT_COPY_ADVICE = (
        "It can be the only complete copy of the game and its saves: start the game and check your saves "
        "before you delete it."
    )

    @staticmethod
    def _remove_empty_folders(folder: Path) -> bool:
        """Delete a tree of empty folders. False when a file turned up in it meanwhile."""
        try:
            for root, _dirs, _files in os.walk(folder, topdown=False, followlinks=False):
                os.rmdir(root)
        except OSError as exc:
            logger.warning("%s is not empty any more: %s", folder.name, exc)
            return False
        return True

    @staticmethod
    def _delete_old_tree(install_dir: Path) -> List[str]:
        """Delete ``.furokuya-old`` after a swap that is known to be finished.

        The marker in the install stays while any of the tree is left, so the next
        recovery knows that it may delete the rest. Returns a sentence for the
        user when something is left.
        """
        old = BackupManager._old_tree_path(install_dir)
        try:
            flush_folder(install_dir.parent)
        except OSError as exc:
            # A power loss could still undo the renames, so both copies stay.
            logger.warning("Could not flush %s, so %s stays: %s", install_dir.parent, old.name, exc)
            return [
                f"The drive reported an error ({exc.strerror or exc}) when the changed game took its place, so the "
                f"previous copy was not deleted: {old.name}, next to the game folder in {old.parent}. "
                "Furokuya tries again at the next patch or restore."
            ]
        left = remove_tree(old)
        if not left:
            BackupManager._clear_swap_marker(install_dir)
            return []
        logger.warning("Could not delete %s completely: %s", old.name, left)
        return [
            f"The previous copy of the game could not be deleted completely: {old.name}, next to the game folder in "
            f"{old.parent}, still holds {left}. It is not needed any more. Furokuya tries again at the next patch or "
            "restore; you can also delete it by hand."
        ]

    @staticmethod
    def read_steam_build_id(install_dir: Union[str, Path], app_id: object) -> Optional[str]:
        """Return the Steam build id of the installed game, or None if unknown.

        It is read from ``appmanifest_<app_id>.acf`` in the library that holds
        ``steamapps/common/<install>``. Non-Steam games have none.
        """
        state = read_app_state(install_dir, app_id)
        if state is None:
            return None
        build = str(state.get("buildid") or "").strip()
        if not build or build == "0":
            return None
        return build

    @staticmethod
    def stale_build(manifest: Optional[Dict[str, Any]], install_dir: Union[str, Path]) -> Optional[Tuple[str, str]]:
        """Return (backup build, installed build) when Steam updated the game since
        the backup was taken. None when they match or either one is unknown.

        Also None while the files of this backup are the installed ones, whatever
        Steam's build id says: the user restored it over the update.
        """
        if not manifest:
            return None
        stored = str(manifest.get(BackupManager.BUILD_ID_KEY) or "").strip()
        if not stored:
            return None
        current = BackupManager.read_steam_build_id(install_dir, manifest.get("steam_app_id"))
        if current is None or current == stored:
            return None
        if BackupManager._older_files_state(manifest, install_dir, current) == "older":
            return None
        return stored, current

    @staticmethod
    def _older_files_note(
        install_dir: Path, manifest: Dict[str, Any], changed: List[str], moved: List[str], replaced: set, build: str
    ) -> Dict[str, Any]:
        """What to remember when a backup is restored over a newer build.

        ``changed``: files the restore made older, with the hash they had before.
        ``patched``: files a patch had replaced, so their hash says nothing.
        ``removed``: files the backup does not have, moved aside.
        """
        files = manifest.get("files") or {}
        hashes = {
            rel: BackupManager.compute_sha256(install_dir / rel)
            for rel in changed if rel in files and (install_dir / rel).is_file()
        }
        return {
            BackupManager.BUILD_ID_KEY: build,
            "changed": hashes,
            "patched": sorted(
                rel for rel in replaced & set(files)
                if not BackupManager._is_original(install_dir / rel, install_dir, rel, manifest)
            ),
            "removed": sorted(moved),
        }

    @staticmethod
    def _older_files_state(manifest: Dict[str, Any], install_dir: Union[str, Path], installed_build: str) -> str:
        """Whether a game still has the files of a backup restored over a newer build.

        Steam does not notice such a restore: its build id stays the newer one, and
        neither an update nor a check leaves a sign that it repaired the game. The
        files do. ``"older"``: they are still those of the backup. ``"repaired"``:
        Steam's own are back, or this backup was never restored that way.
        ``"mixed"``: some of each, for example after a check that was cut short.
        """
        note = manifest.get(BackupManager.RESTORED_OVER_KEY)
        if not isinstance(note, dict):
            return "repaired"
        root = BackupManager.real_install_dir(install_dir)
        files = manifest.get("files") or {}
        record = BackupManager.read_file_record(root)
        from_patch = record["added"] | record["replaced"] if record else set()

        def contents(rel: str) -> Optional[str]:
            path = BackupManager.confined_entry(root, rel)
            return BackupManager.compute_sha256(path) if path is not None and path.is_file() else None

        def original(rel: str) -> Optional[str]:
            return files[rel]["sha256"] if rel in files else None

        old = new = other = 0
        changed = note.get("changed")
        for rel, newer in changed.items() if isinstance(changed, dict) else ():
            now = contents(rel)
            if now == newer:
                new += 1
            elif now == original(rel):
                old += 1
            elif rel not in from_patch:
                other += 1
        if old + new + other == 0:
            repaired = any(
                rel not in from_patch and contents(rel) != original(rel) for rel in note.get("patched") or []
            ) or any(contents(rel) is not None for rel in note.get("removed") or [])
            return "repaired" if repaired else "older"
        if old == 0 or new > old:
            # A file the player had edited, such as a settings file, can stay old for good.
            return "repaired"
        if new == 0 and (other == 0 or installed_build == note.get(BackupManager.BUILD_ID_KEY)):
            return "older"
        return "mixed"

    @staticmethod
    def sweep_abandoned_stages(install_dir: Union[str, Path]) -> List[str]:
        """Delete leftover ``.{install}.furokuya-stage-*`` siblings of this install.

        A symlink is unlinked and not followed. ``.furokuya-old`` is left for
        ``recover_interrupted_swap``. Other installs in the same parent stay.
        Returns a sentence for the user about each one that could not be deleted.
        """
        notes: List[str] = []
        install_dir = Path(install_dir)
        parent = install_dir.parent
        prefix = f".{install_dir.name}{BackupManager._STAGE_PREFIX}"
        try:
            children = list(parent.iterdir())
        except OSError as exc:
            logger.warning("Cannot list staging siblings of %s: %s", install_dir.name, exc)
            return notes
        for child in children:
            if not child.name.startswith(prefix):
                continue
            notes += BackupManager.remove_stage(child)
            if not os.path.lexists(child):
                logger.info("Removed abandoned stage %s", child.name)
        return notes

    @staticmethod
    def remove_stage(stage: Path) -> List[str]:
        """Delete a working copy of the game. Returns a sentence for the user when something is left."""
        left = remove_tree(stage)
        if not left:
            return []
        logger.warning("Failed to remove abandoned stage %s: %s", stage.name, left)
        return [
            f"A working copy of the game could not be deleted completely: {stage.name}, next to the game folder in "
            f"{stage.parent}, still holds {left}. The game does not need it. Furokuya tries again at the next patch or "
            "restore; you can also delete it by hand."
        ]

    @staticmethod
    def make_staging_dir(install_dir: Union[str, Path]) -> Path:
        """Create a sibling staging directory on the same filesystem as the install."""
        install_dir = Path(install_dir)
        return Path(tempfile.mkdtemp(
            prefix=f".{install_dir.name}{BackupManager._STAGE_PREFIX}",
            dir=str(install_dir.parent),
        ))

    @staticmethod
    def commit_directory_swap(
        staging: Union[str, Path],
        install_dir: Union[str, Path],
        last_check: Optional[Callable[[], Any]] = None,
    ) -> List[str]:
        """Replace ``install_dir`` with ``staging`` via two same-filesystem renames.

        On failure of the second rename, the previous tree is moved back when that
        rename itself succeeds. A crash that skips that rollback leaves the complete
        previous tree at ``.furokuya-old``. The stage carries the swap marker, so a
        crash after the second rename is told apart from one before it.
        The new tree is flushed to the drive before the first rename, and the
        renames before the previous tree is deleted.
        The flush can take minutes on a slow drive. ``last_check`` runs after it,
        directly before the first rename, and raises to stop when the game was
        started or changed meanwhile; nothing was renamed then.
        Returns sentences for the user, about copies that were kept or are left.
        """
        install_dir = Path(install_dir)
        staging = Path(staging)
        if install_dir.is_symlink():
            # Renaming would replace the link and leave the real folder behind.
            raise BackupError(f"The game folder {install_dir.name} is a link; its real folder must be used.")
        notes = BackupManager.recover_interrupted_swap(install_dir) or []
        if not install_dir.exists():
            raise BackupError(f"Game directory does not exist: {install_dir}")
        if not staging.exists():
            raise BackupError(f"Staging directory does not exist: {staging}")
        if staging.stat().st_dev != install_dir.stat().st_dev:
            raise BackupError("Staging directory is not on the same filesystem as the game install.")

        old = BackupManager._old_tree_path(install_dir)
        if old.exists() or old.is_symlink():
            # Recovery left it because its delete failed. Only a finished swap
            # (marker in the install) makes it safe to remove.
            if not (install_dir / BackupManager.SWAP_MARKER_NAME).is_file():
                raise BackupError(
                    f"A previous copy of the game is in the way at {old.name}; it was not deleted."
                )
            notes = BackupManager._delete_old_tree(install_dir)
            if notes:
                raise BackupError(f"{notes[0]} Nothing was changed.")
        BackupManager._clear_swap_marker(install_dir)
        marker = staging / BackupManager.SWAP_MARKER_NAME
        if marker.is_symlink() or marker.is_dir():
            raise BackupError("The staged tree holds an unexpected swap marker entry.")
        marker.write_text("", encoding="utf-8")
        copy_folder_modes(install_dir, staging)
        # Everything new has to be on the drive before the old copy is touched.
        try:
            flush_tree(staging, install_dir)
        except OSError as exc:
            raise BackupError(
                f"The drive could not store the changed game: {exc.strerror or exc}. Nothing was changed."
            ) from exc
        if last_check is not None:
            last_check()
        os.replace(install_dir, old)
        try:
            os.replace(staging, install_dir)
        except Exception:
            try:
                if not install_dir.exists() and old.exists():
                    os.replace(old, install_dir)
            except Exception as rollback_exc:
                logger.error("Failed to roll back directory swap for %s: %s", install_dir, rollback_exc)
            raise
        return notes + BackupManager._delete_old_tree(install_dir)

    @staticmethod
    def _place_file(src: Path, dest: Path) -> None:
        """Copy ``src`` onto ``dest`` through a same-directory temp name and ``os.replace``.

        ``os.replace`` swaps the directory entry, so a hardlinked ``dest`` is not
        written through. A crash during the copy leaves the previous ``dest`` in place.
        If the copy produces no file, ``dest`` is left unchanged and the caller checks.
        A folder at ``dest`` is replaced only when it is empty.
        """
        src = Path(src)
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.is_symlink():
            dest.unlink()
        elif dest.is_dir():
            try:
                dest.rmdir()
            except OSError as exc:
                raise BackupError(
                    f"The file '{dest.name}' has the same name as a game folder that holds files. "
                    "The folder was kept and nothing was changed."
                ) from exc
        # A short name of its own: the target name plus a suffix can pass the
        # 255 byte limit, which long Japanese file names already come close to.
        digest = hashlib.sha256(os.fsencode(dest.name)).hexdigest()[:16]
        partial = dest.with_name(f".{digest}.furokuya-partial")
        if partial.is_symlink() or (partial.exists() and not partial.is_dir()):
            partial.unlink()
        elif partial.is_dir():
            shutil.rmtree(partial)
        try:
            shutil.copy2(src, partial)
            if not partial.exists():
                return
            os.replace(partial, dest)
        finally:
            if partial.exists():
                try:
                    partial.unlink()
                except OSError:
                    pass

    @staticmethod
    def _clone_tree(
        src: Path,
        dest: Path,
        skip_dir_names: Optional[Iterable[str]] = None,
        link_files: bool = True,
        on_file: Optional[Callable[[int], None]] = None,
    ) -> None:
        """Reproduce ``src`` at ``dest``, hardlinking files when the filesystem allows.

        Directory symlinks are not followed. File symlinks are recreated. ``OSError``
        from ``os.link`` (exFAT, FAT, cross-device) falls back to ``_place_file``.

        With ``link_files=False`` every regular file is a real copy. Use it when a
        third-party program (a Proton installer) will write into ``dest``: such a
        program may rewrite a file in place, which would change a hardlinked
        source file too.

        ``skip_dir_names`` are skipped only directly under ``src`` (Furokuya's own
        ``<install>/.backup``); a folder of the same name deeper in the tree is
        the game's own and is cloned.

        ``on_file`` gets the number of files and links that are done, after each one.

        Raises ``BackupError`` when nothing could be cloned: ``src`` is missing, or
        it is a link and ``dest`` is already taken.
        """
        src = Path(src)
        dest = Path(dest)
        if not src.exists() and not src.is_symlink():
            raise BackupError(f"Cannot copy {src.name}: it does not exist.")
        if src.is_symlink():
            if dest.exists() or dest.is_symlink():
                raise BackupError(f"Cannot copy {src.name}: it is a link, and nothing was copied from it.")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.symlink_to(os.readlink(src))
            return
        if not src.is_dir():
            BackupManager._place_file(src, dest)
            return

        skip = set(skip_dir_names or ())
        dest.mkdir(parents=True, exist_ok=True)
        done = 0
        for root, dirs, files in BackupManager.walk_tree(src):
            root_path = Path(root)
            target_root = dest / root_path.relative_to(src)
            target_root.mkdir(parents=True, exist_ok=True)
            kept_dirs = []
            for directory in dirs:
                dir_path = root_path / directory
                if directory in skip and root_path == src:
                    continue
                if dir_path.is_symlink():
                    link_dest = target_root / directory
                    if not link_dest.exists() and not link_dest.is_symlink():
                        link_dest.symlink_to(os.readlink(dir_path))
                    continue
                kept_dirs.append(directory)
            dirs[:] = kept_dirs
            for name in files:
                done += 1
                if on_file is not None:
                    on_file(done)
                src_file = root_path / name
                dest_file = target_root / name
                if dest_file.exists() or dest_file.is_symlink():
                    continue
                if src_file.is_symlink():
                    dest_file.symlink_to(os.readlink(src_file))
                    continue
                if not link_files:
                    BackupManager._place_file(src_file, dest_file)
                    continue
                try:
                    os.link(src_file, dest_file, follow_symlinks=False)
                except OSError:
                    BackupManager._place_file(src_file, dest_file)

    @staticmethod
    def compute_sha256(file_path: Path) -> str:
        """Computes the SHA256 hex digest of a file in 64KB chunks."""
        hasher = hashlib.sha256()
        with open(file_path, "rb") as f:
            while chunk := f.read(65536):
                hasher.update(chunk)
        return hasher.hexdigest()

    @staticmethod
    def is_backup_dir(path: Path) -> bool:
        """True for a folder Furokuya made inside ``.backup``.

        Furokuya names them ``backup_<time>``. A folder with another name counts when
        it holds a Furokuya manifest (a backup somebody renamed). Everything else in
        there belongs to the game or the user and is never read as a backup or
        deleted. Raises ``OSError`` when it cannot be told.
        """
        try:
            if not stat.S_ISDIR(os.lstat(path).st_mode):
                return False
        except FileNotFoundError:
            return False
        if path.name.startswith("backup_"):
            return True
        try:
            manifest = json.loads((path / BackupManager.MANIFEST_NAME).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return isinstance(manifest, dict) and "timestamp" in manifest and isinstance(manifest.get("files"), dict)

    @staticmethod
    def _unreadable(folder: Path, exc: OSError) -> BackupUnreadableError:
        return BackupUnreadableError(
            f"Cannot read the backup of this game ({folder.name}: {exc.strerror or exc}), so nothing was changed. "
            "Check that the drive works and that you may read the folder, then try again."
        )

    @staticmethod
    def _backups(game_install_path: Union[str, Path]) -> List[_Backup]:
        """Furokuya's backups of a game, newest first, also the damaged ones.

        Raises ``BackupUnreadableError`` when a folder or manifest is there but
        cannot be read: that must not look like a game without a backup.
        """
        root = Path(game_install_path) / BackupManager.BACKUP_DIR_NAME
        try:
            folders = [root / name for name in os.listdir(root) if BackupManager.is_backup_dir(root / name)]
        except (FileNotFoundError, NotADirectoryError):
            return []
        except OSError as exc:
            raise BackupManager._unreadable(root, exc) from exc
        found = [BackupManager._read_backup(folder) for folder in folders]
        return sorted(found, key=lambda backup: (backup.timestamp, backup.folder.name), reverse=True)

    @staticmethod
    def _read_backup(folder: Path) -> _Backup:
        """Read the manifest of one backup folder. Its stored files are not looked at."""
        manifest: Any = None
        problem = ""
        try:
            manifest = json.loads((folder / BackupManager.MANIFEST_NAME).read_bytes())
        except FileNotFoundError:
            problem = "The backup is not complete: it has no manifest.json."
        except OSError as exc:
            raise BackupManager._unreadable(folder, exc) from exc
        except (ValueError, RecursionError):
            problem = "Corrupted backup: its manifest.json is damaged."
        if not isinstance(manifest, dict):
            problem = problem or "Corrupted backup: its manifest.json is damaged."
            manifest = {}
        if not problem:
            try:
                BackupManager._checked_manifest_files(manifest)
            except BackupError as exc:
                problem = str(exc)
        if problem:
            logger.warning("Backup %s cannot be used: %s", folder.name, problem)
        stamp = manifest.get("timestamp")
        if not isinstance(stamp, (int, float)) or isinstance(stamp, bool):
            stamp = BackupManager._time_in_name(folder.name)
        return _Backup(folder, manifest, float(stamp), problem)

    @staticmethod
    def _time_in_name(name: str) -> float:
        """The time in ``backup_<date>_<time>`` (UTC), or 0."""
        try:
            made = datetime.strptime(name[len("backup_"):][:15], "%Y%m%d_%H%M%S")
        except ValueError:
            return 0.0
        return made.replace(tzinfo=timezone.utc).timestamp()

    @staticmethod
    def _missing_files_problem(backup: _Backup) -> str:
        """Why the stored files do not match the manifest, or "".

        Every file has to be there with its size. The contents are not read: on
        a slow card that takes minutes for a large game, and a restore reads and
        checks all of them before it changes anything.
        """
        if backup.problem:
            return backup.problem
        stored = backup.folder / "files"
        for rel, meta in backup.manifest["files"].items():
            try:
                info = os.lstat(BackupManager._manifest_destination(stored, rel))
            except (FileNotFoundError, NotADirectoryError):
                return f"Corrupted backup: missing file '{rel}' in backup storage."
            except OSError as exc:
                raise BackupManager._unreadable(backup.folder, exc) from exc
            except BackupError as exc:
                return str(exc)
            size = meta.get("size")
            if not stat.S_ISREG(info.st_mode) or (isinstance(size, int) and info.st_size != size):
                return f"Corrupted backup: checksum mismatch for '{rel}' (its size is wrong)."
        return ""

    @staticmethod
    def _choose_backup(game_install_path: Union[str, Path]) -> Tuple[Optional[_Backup], List[_Backup]]:
        """The backup to go back to, and the newer ones that are damaged.

        That is the newest one. When it is damaged, an older one takes its place
        only if it is known to hold the originals of the installed version: it is
        clean and has the installed Steam build id. Otherwise it could put files
        of another version into the game, so there is none.
        """
        damaged: List[_Backup] = []
        for backup in BackupManager._backups(game_install_path):
            if damaged:
                build = BackupManager.read_steam_build_id(game_install_path, backup.manifest.get("steam_app_id"))
                if build is None or backup.manifest.get(BackupManager.BUILD_ID_KEY) != build:
                    continue
                if backup.manifest.get("is_clean_original", True) is not True:
                    continue
            problem = BackupManager._missing_files_problem(backup)
            if not problem:
                return backup, damaged
            damaged.append(backup._replace(problem=problem))
        return None, damaged

    @staticmethod
    def has_patch_record(install_dir: Union[str, Path]) -> bool:
        """True while a patch Furokuya applied is in the game."""
        return os.path.lexists(Path(install_dir) / BackupManager.TRACKING_FILE_NAME)

    @staticmethod
    def backup_to_reuse(game_install_path: Union[str, Path]) -> Optional[Path]:
        """The backup a further patch keeps using, or None when a fresh one has to be made.

        Pass the path Steam uses: the build id depends on it. Raises
        ``BackupDamagedError`` when the backup is damaged while a patch is in the
        game. A fresh one would then hold patched files, and there would be no way back.
        """
        chosen, damaged = BackupManager._choose_backup(game_install_path)
        if chosen is None:
            if damaged and BackupManager.has_patch_record(game_install_path):
                raise BackupDamagedError(
                    f"{damaged[0].problem} A patch is in the game, so Furokuya cannot make a new backup of the "
                    "original files. Nothing was changed. Get the original files back first (Restore via "
                    "Steam, or install a game that is not from Steam again), then apply the patch."
                )
            return None
        if BackupManager.is_light(chosen.manifest) and not BackupManager.has_patch_record(game_install_path):
            return None  # it is of a patch that is not in the game any more
        return None if BackupManager.stale_build(chosen.manifest, game_install_path) else chosen.folder

    @staticmethod
    def _set_backups_aside(
        folders: List[Path],
        stage_root: Path,
        log_callback: Optional[Callable[[str], None]],
        reason: str = "is damaged and cannot be used",
    ) -> None:
        """Put backups that are not used any more into the moved-aside folder of the stage, and say so."""
        if not folders:
            return
        aside = BackupManager.new_moved_aside_dir(stage_root)
        for folder in folders:
            relative = f"{BackupManager.BACKUP_DIR_NAME}/{folder.name}"
            BackupManager._clone_tree(folder, BackupManager._prepare_moved_aside_parent(aside, relative))
        if log_callback:
            log_callback(UserNote(
                f"The backup {BackupManager.name_some([folder.name for folder in folders])} {reason}. "
                f"It was moved to {BackupManager.MOVED_ASIDE_DIR_NAME}/{aside.name} in the game folder."
            ))

    @staticmethod
    def _carry_backup_folder(install_dir: Path, stage_root: Path, without: Set[str]) -> None:
        """Bring ``<install>/.backup`` into the stage as it is, except for the folders in ``without``."""
        live = install_dir / BackupManager.BACKUP_DIR_NAME
        staged = stage_root / BackupManager.BACKUP_DIR_NAME
        if live.is_symlink() or live.is_file():
            BackupManager._carry_entry(live, staged)
        elif live.is_dir() and any(entry.name not in without for entry in live.iterdir()):
            BackupManager._clone_tree(live, staged, skip_dir_names=without)

    @staticmethod
    def _carry_foreign_backup_entries(install_dir: Path, stage_root: Path) -> Optional[str]:
        """Bring what others keep in ``<install>/.backup`` into the stage.

        A plain file or a link named ``.backup`` is in the way of Furokuya's folder
        and goes to the moved-aside folder. Returns a message when that happened.
        """
        live = install_dir / BackupManager.BACKUP_DIR_NAME
        if not os.path.lexists(live):
            return None
        if live.is_symlink() or not live.is_dir():
            aside = BackupManager.new_moved_aside_dir(stage_root)
            BackupManager._carry_entry(
                live, BackupManager._prepare_moved_aside_parent(aside, BackupManager.BACKUP_DIR_NAME)
            )
            return (
                f"The game folder had its own {BackupManager.BACKUP_DIR_NAME}, which Furokuya needs for its "
                f"backup. It was moved to {BackupManager.MOVED_ASIDE_DIR_NAME}/{aside.name}."
            )
        for entry in live.iterdir():
            if not BackupManager.is_backup_dir(entry):
                BackupManager._clone_tree(entry, stage_root / BackupManager.BACKUP_DIR_NAME / entry.name)
        return None

    @staticmethod
    def has_backup(game_install_path: Union[str, Path]) -> bool:
        """True when there is a backup with a usable manifest.

        Whether every stored file is still there is checked before the backup is used.
        """
        return any(not backup.problem for backup in BackupManager._backups(game_install_path))

    @staticmethod
    def get_latest_backup(game_install_path: Union[str, Path]) -> Tuple[Optional[Path], Optional[Dict[str, Any]]]:
        """Returns the path to the newest backup directory with a usable manifest, and that manifest."""
        for backup in BackupManager._backups(game_install_path):
            if not backup.problem:
                return backup.folder, backup.manifest
        return None, None

    @staticmethod
    def has_clean_backup(game_install_path: Union[str, Path]) -> bool:
        """Returns True if the newest backup is marked clean and free of pre-existing patch files."""
        _, manifest = BackupManager.get_latest_backup(game_install_path)
        if not manifest:
            return False
        return manifest.get("is_clean_original", True) is True

    @staticmethod
    def backup_status(game_install_path: Union[str, Path]) -> BackupStatus:
        """The backup as a list or page shows it. Never raises, so one bad drive does not hide other games.

        Actions must not use this: they ask with methods that raise when the
        backup cannot be read. Another process may be swapping the folder right
        now, so a look that found the game gone is repeated.
        """
        install_dir = Path(game_install_path)
        for attempt in range(3):
            if attempt:
                time.sleep(0.05)
            try:
                status = BackupStatus(
                    BackupManager.has_backup(install_dir), BackupManager.has_clean_backup(install_dir), False
                )
            except (BackupError, OSError) as exc:
                logger.warning("Could not look at the backup of %s: %s", install_dir.name, exc)
                continue
            if status.exists or attempt == 2 or os.path.lexists(install_dir):
                return status
        return BackupStatus(False, False, True)

    @staticmethod
    def create_backup(
        game_install_path: Union[str, Path],
        app_id: Union[str, int],
        game_name: str,
        log_callback: Optional[Callable[[str], None]] = None,
        backup_parent: Optional[Union[str, Path]] = None,
        already_there: Iterable[str] = (),
        original: bool = True,
    ) -> Path:
        """
        Computes SHA256 checksums of all original game files, stores them in
        .backup/<timestamp>/ with a manifest.json. Pass ``backup_parent`` to write
        that directory under a staging tree instead of the live install.

        The backup is unclean when the game holds files of the patch already.
        ``already_there`` are those the caller found where the patch installs
        them. ``original=False`` marks it unclean for a reason the caller knows.
        """
        install_dir = BackupManager.real_install_dir(game_install_path)
        if not install_dir.exists():
            raise BackupError(f"Game directory does not exist: {install_dir}")
        if not BackupManager._has_game_files(install_dir):
            # Restoring a backup without files would empty the game folder.
            raise BackupError(
                f"The folder of {game_name} holds no game files, so there is nothing to back up. "
                "Install the game first."
            )

        now = time.time()
        iso_str = datetime.fromtimestamp(now, tz=timezone.utc).isoformat()
        folder_tag = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y%m%d_%H%M%S")

        parent = Path(backup_parent) if backup_parent is not None else install_dir
        backup_dir = parent / BackupManager.BACKUP_DIR_NAME / f"backup_{folder_tag}"
        counter = 1
        while os.path.lexists(backup_dir):
            backup_dir = backup_dir.with_name(f"backup_{folder_tag}_{counter}")
            counter += 1
        files_backup_dir = backup_dir / "files"
        files_backup_dir.mkdir(parents=True, exist_ok=True)

        logger.info("Creating backup for %s in %s", game_name, backup_dir.name)
        if log_callback:
            log_callback(f"Creating backup for {game_name} in {backup_dir.name}...")

        detected_collisions = sorted(already_there)
        files_manifest: Dict[str, Dict[str, Union[str, int]]] = {}
        links_manifest: Dict[str, str] = {}
        empty_dirs: List[str] = []
        manifest_data = {
            "timestamp": now,
            "iso_timestamp": iso_str,
            "steam_app_id": str(app_id),
            "game_name": game_name,
            # None for non-Steam games or when Steam's app manifest is unreadable.
            BackupManager.BUILD_ID_KEY: BackupManager.read_steam_build_id(game_install_path, app_id),
            "is_clean_original": original,
            "detected_collisions": [],
            "files": files_manifest,
            BackupManager.LINKS_KEY: links_manifest,
            BackupManager.EMPTY_DIRS_KEY: empty_dirs,
        }

        def _restorable(rel: Path) -> str:
            text = rel.as_posix()
            if BackupManager._entry_parts(text) is None:
                raise BackupError(
                    f"'{text}' has a name that a restore could not put back, "
                    "so no backup was made and nothing was changed."
                )
            return text

        to_copy: List[Tuple[str, Path]] = []
        # Recursively scan original files. Only Furokuya's own top-level .backup and
        # moved-aside folders are pruned; a game's nested .backup is a game folder.
        for root, dirs, files in BackupManager.walk_tree(install_dir):
            root_path = Path(root)
            if root_path == install_dir:
                dirs[:] = [
                    d for d in dirs
                    if d not in (BackupManager.BACKUP_DIR_NAME, BackupManager.MOVED_ASIDE_DIR_NAME)
                ]
            elif not dirs and not files:
                empty_dirs.append(_restorable(root_path.relative_to(install_dir)))

            linked_dirs = [d for d in dirs if (root_path / d).is_symlink()]
            for file_name in list(files) + linked_dirs:
                # Skip .patch_applied.json from previous runs if any
                if file_name == BackupManager.TRACKING_FILE_NAME:
                    continue
                if root_path == install_dir and file_name == BackupManager.SWAP_MARKER_NAME:
                    continue

                full_file_path = root_path / file_name
                rel_path = full_file_path.relative_to(install_dir)
                rel_path_str = _restorable(rel_path)
                if full_file_path.is_symlink():
                    # Recorded as a link. Its target may be gone or outside the game.
                    links_manifest[rel_path_str] = os.readlink(full_file_path)
                    continue
                to_copy.append((rel_path_str, full_file_path))

        def _log_progress(line: str) -> None:
            logger.info("%s", line)
            if log_callback:
                log_callback(line)

        copied = file_progress(_log_progress, f"Backup progress for {game_name}", len(to_copy))
        for rel_path_str, full_file_path in to_copy:
            sha256_hash = BackupManager.compute_sha256(full_file_path)
            file_size = full_file_path.stat().st_size

            # Copy to backup location
            dst_backup_file = files_backup_dir / rel_path_str
            dst_backup_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(full_file_path, dst_backup_file)
            if BackupManager.compute_sha256(dst_backup_file) != sha256_hash:
                raise BackupError(
                    f"The backup copy of '{rel_path_str}' does not match the game file, so no backup was "
                    "made and nothing was changed. The file changed meanwhile, or the drive has errors."
                )

            files_manifest[rel_path_str] = {
                "sha256": sha256_hash,
                "size": file_size
            }
            copied(len(files_manifest))

        if detected_collisions:
            manifest_data["is_clean_original"] = False
            manifest_data["detected_collisions"] = detected_collisions
            if log_callback:
                log_callback(UserNote(
                    f"Warning: Pre-existing patch file(s) detected: {BackupManager.name_some(detected_collisions)}. "
                    "The game was already patched when this backup was made, so it does not hold the original "
                    "game. " + BackupManager.ORIGINAL_FILES_ADVICE
                ))

        # Last and in one piece: a folder with a manifest is a finished backup.
        atomic_write_text(backup_dir / BackupManager.MANIFEST_NAME, json.dumps(manifest_data, indent=4))

        file_count = len(files_manifest)
        logger.info("Backup complete for %s: %s files", game_name, file_count)
        if log_callback:
            log_callback(f"Backup complete: {file_count} files cataloged.")

        return backup_dir

    @staticmethod
    def files_lost(stage_root: Path, baseline: Dict[str, tuple], replaced: Set[str]) -> Set[str]:
        """The live files and links that are not in the stage any more as they are: replaced, or deleted by an installer.

        ``baseline`` is the ``fingerprint_tree`` of the live install.
        """
        lost = set(replaced)
        for rel in baseline:
            staged = stage_root / rel
            if not os.path.lexists(staged) or (staged.is_dir() and not staged.is_symlink()):
                lost.add(rel)
        return {
            rel for rel in lost
            if not BackupManager.is_furokuya_entry(rel) and not BackupManager.is_protected_save_path(rel)
        }

    @staticmethod
    def _save_replaced(
        install_dir: Path, folder: Path, manifest: Dict[str, Any], lost: Iterable[str], added: Iterable[str]
    ) -> int:
        """Bring a light backup in the stage up to date with one more patch. Returns the number of files saved now.

        What an earlier patch put into the game is not original and is left out.
        The originals get a second name where the drive allows it, so they take no
        time and no space beyond what they had.
        """
        record = BackupManager.read_file_record(install_dir)
        known = record["added"] | record["replaced"] if record else set()
        known |= BackupManager.recorded_paths(manifest)
        files, links = dict(manifest["files"]), dict(manifest[BackupManager.LINKS_KEY])
        new = sorted(set(lost) - known)
        for rel in new:
            live = install_dir / rel
            if BackupManager._entry_parts(rel) is None:
                raise BackupError(
                    f"'{rel}' has a name that a restore could not put back, so no backup was made and nothing was changed."
                )
            if live.is_symlink():
                links[rel] = os.readlink(live)
                continue
            saved = folder / "files" / rel
            BackupManager._carry_entry(live, saved)
            files[rel] = {"sha256": BackupManager.compute_sha256(saved), "size": saved.stat().st_size}
        updated = {
            **manifest, "files": files, BackupManager.LINKS_KEY: links, BackupManager.ADDED_KEY: sorted(added)
        }
        atomic_write_text(folder / BackupManager.MANIFEST_NAME, json.dumps(updated, indent=4))
        return len(new)

    @staticmethod
    def _create_light_backup(
        steam_path: Path,
        app_id: Union[str, int],
        game_name: str,
        stage_root: Path,
        lost: Iterable[str],
        added: Iterable[str],
        already_there: Iterable[str],
        original: bool,
        log_callback: Optional[Callable[[str], None]],
    ) -> None:
        """Save only the originals of the files this patch replaces or deletes."""
        install_dir = BackupManager.real_install_dir(steam_path)
        now = datetime.now(tz=timezone.utc)
        folder = stage_root / BackupManager.BACKUP_DIR_NAME / f"backup_{now.strftime('%Y%m%d_%H%M%S')}"
        counter = 1
        while os.path.lexists(folder):
            folder = folder.with_name(f"backup_{now.strftime('%Y%m%d_%H%M%S')}_{counter}")
            counter += 1
        (folder / "files").mkdir(parents=True)
        collisions = sorted(already_there)
        empty_dirs = [
            Path(root).relative_to(install_dir).as_posix()
            for root, dirs, files in BackupManager.walk_tree(install_dir)
            if not dirs and not files and Path(root) != install_dir
        ]
        saved = BackupManager._save_replaced(install_dir, folder, {
            "timestamp": now.timestamp(),
            "iso_timestamp": now.isoformat(),
            "steam_app_id": str(app_id),
            "game_name": game_name,
            BackupManager.BUILD_ID_KEY: BackupManager.read_steam_build_id(steam_path, app_id),
            "is_clean_original": original and not collisions,
            "detected_collisions": collisions,
            BackupManager.LIGHT_KEY: True,
            "files": {},
            BackupManager.LINKS_KEY: {},
            BackupManager.EMPTY_DIRS_KEY: [
                rel for rel in empty_dirs
                if not BackupManager.is_furokuya_entry(rel) and BackupManager._entry_parts(rel) is not None
            ],
        }, lost, added)
        if log_callback:
            log_callback(f"Light backup complete: {saved} original file(s) saved.")
            if collisions:
                log_callback(UserNote(
                    f"Warning: Pre-existing patch file(s) detected: {BackupManager.name_some(collisions)}. "
                    "The game was already patched, so this backup does not lead back to the original game. "
                    + BackupManager.ORIGINAL_FILES_ADVICE
                ))

    @staticmethod
    def replace_stage_backup(
        stage_root: Union[str, Path],
        install_dir: Union[str, Path],
        app_id: Union[str, int],
        game_name: str,
        log_callback: Optional[Callable[[str], None]] = None,
        already_there: Iterable[str] = (),
        kind: str = BACKUP_FULL,
        lost: Iterable[str] = (),
        added: Iterable[str] = (),
    ) -> None:
        """Drop any ``.backup`` the patch wrote into the stage, then install the trusted one.

        A symlink is unlinked and not followed, so a patch cannot aim ``.backup`` at
        another directory and have it deleted. An existing live backup is cloned,
        unless Steam updated the game since it was taken (the build ids differ):
        then a fresh backup of the live install is written and the stale one is
        not carried over, because restoring it would mix two game versions.
        Otherwise a new backup of the still-unpatched live install is written here.
        A damaged backup goes to the moved-aside folder; with a patch in the game
        that raises instead (``backup_to_reuse``).
        What the game or the user keeps in the live ``.backup`` is carried over.
        Pass the path Steam uses, not a resolved one: the build id depends on it.
        ``already_there`` is for ``create_backup``. ``kind`` is what to save when
        no backup can be used again. With ``BACKUP_NONE`` a stale one stays where it is.
        ``lost`` are the live files and links that this patch replaces or deletes, and
        ``added`` all files of patches: a light backup needs them, also one that is used again.
        """
        stage_root = Path(stage_root)
        steam_path = Path(install_dir)
        install_dir = BackupManager.real_install_dir(install_dir)
        planted = stage_root / BackupManager.BACKUP_DIR_NAME
        if planted.is_symlink():
            planted.unlink()
        elif planted.is_dir():
            shutil.rmtree(planted)
        elif planted.exists():
            planted.unlink()

        backups = BackupManager._backups(install_dir)
        reused = BackupManager.backup_to_reuse(steam_path)
        if reused is not None:
            damaged = [backup.folder for backup in backups[: [b.folder.name for b in backups].index(reused.name)]]
            BackupManager._clone_tree(
                install_dir / BackupManager.BACKUP_DIR_NAME,
                stage_root / BackupManager.BACKUP_DIR_NAME,
                skip_dir_names={folder.name for folder in damaged},
            )
            BackupManager._set_backups_aside(damaged, stage_root, log_callback)
            manifest = BackupManager._read_backup(reused).manifest
            if BackupManager.is_light(manifest):
                folder = stage_root / BackupManager.BACKUP_DIR_NAME / reused.name
                BackupManager._save_replaced(install_dir, folder, manifest, lost, added)
            return

        chosen, _damaged = BackupManager._choose_backup(steam_path)
        stale = BackupManager.stale_build(chosen.manifest, steam_path) if chosen is not None else None
        reason = "is damaged and cannot be used"
        if stale is None and chosen is not None:
            reason = "is left over from an earlier patch and is not used any more"
        if kind == BACKUP_NONE:
            unusable = [backup.folder for backup in backups] if stale is None else []
            BackupManager._carry_backup_folder(install_dir, stage_root, {folder.name for folder in unusable})
            BackupManager._set_backups_aside(unusable, stage_root, log_callback, reason)
            if stale is not None and log_callback:
                log_callback(UserNote(
                    f"The backup of {game_name} is from an older version of the game, and no new one was saved."
                ))
            return
        if stale is None:
            BackupManager._set_backups_aside(
                [backup.folder for backup in backups], stage_root, log_callback, reason
            )
        else:
            backup_build, installed_build = stale
            logger.warning(
                "Backup of %s is from Steam build %s, installed build is %s; taking a fresh backup",
                game_name, backup_build, installed_build,
            )
            if log_callback:
                log_callback(
                    f"Steam updated {game_name} since the last backup (build {backup_build} "
                    f"-> {installed_build}). Taking a fresh backup of the current files..."
                )

        half_repaired = chosen is not None and stale is not None and BackupManager._older_files_state(
            chosen.manifest, steam_path, stale[1]
        ) == "mixed"
        if half_repaired and log_callback:
            log_callback(UserNote(
                "Warning: an older backup had been restored over this version of the game, and Steam has only "
                "repaired some of the files since. The fresh backup is not the original game. Use Restore via "
                "Steam to get all original files."
            ))
        # Files of a patch that is still in the game are not the originals.
        original = not (half_repaired or BackupManager.has_patch_record(install_dir))
        if not original:
            logger.warning("The fresh backup of %s may include patched or older files", game_name)
            if stale is not None:
                # The new one is no way back to the original files, so the old one is not dropped.
                BackupManager._set_backups_aside(
                    [backup.folder for backup in backups], stage_root, log_callback,
                    "is from an older version of the game",
                )
            if log_callback and not half_repaired:
                log_callback(UserNote(
                    "Warning: an earlier patch is still in the game folder, so the fresh backup may include "
                    "patched files and is not the original game. " + BackupManager.ORIGINAL_FILES_ADVICE
                ))

        moved_note = BackupManager._carry_foreign_backup_entries(install_dir, stage_root)
        if moved_note and log_callback:
            log_callback(UserNote(moved_note))
        if kind == BACKUP_LIGHT:
            BackupManager._create_light_backup(
                steam_path, app_id, game_name, stage_root, lost, added, already_there, original, log_callback
            )
            return
        if log_callback:
            log_callback("Creating backup of original game files and computing SHA256 checksums...")
        BackupManager.create_backup(
            steam_path,
            app_id,
            game_name,
            log_callback=log_callback,
            backup_parent=stage_root,
            already_there=already_there,
            original=original,
        )

    @staticmethod
    def _manifest_destination(root: Path, relative: object) -> Path:
        """Return ``relative`` under ``root``, or raise if it would leave ``root``.

        Empty, absolute, drive-prefixed, and ``..`` paths are rejected before any
        read or write (see ``_entry_parts``). ``resolve`` also rejects a path that
        leaves through a symlink.
        """
        if not isinstance(relative, str) or not relative:
            raise BackupError("Backup manifest path is empty")
        parts = BackupManager._entry_parts(relative)
        if parts is None:
            raise BackupError(f"Backup manifest path escapes the stage: {relative}")
        dest = Path(root).joinpath(*parts)
        root_resolved = Path(root).resolve()
        if not dest.resolve().is_relative_to(root_resolved):
            raise BackupError(f"Backup manifest path escapes the stage: {relative}")
        return dest

    @staticmethod
    def _checked_manifest_files(manifest: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
        """The manifest's file list, or raise when a restore could not trust it.

        A restore swaps in only what the manifest lists. An empty or damaged list
        would leave the game folder empty.
        """
        files = manifest.get("files")
        links = manifest.get(BackupManager.LINKS_KEY) or {}
        empty_dirs = manifest.get(BackupManager.EMPTY_DIRS_KEY) or []
        if (
            not isinstance(files, dict)
            or not all(isinstance(meta, dict) and isinstance(meta.get("sha256"), str) for meta in files.values())
            or not isinstance(links, dict)
            or not all(isinstance(target, str) and target for target in links.values())
            or not isinstance(empty_dirs, list)
        ):
            raise BackupError(
                "Corrupted backup: its file list is damaged. Nothing was changed. " + BackupManager.INSTEAD_ADVICE
            )
        if not files and not links and not BackupManager.is_light(manifest):
            raise BackupError(
                "The backup holds no files, so restoring it would empty the game folder. "
                "Nothing was changed. " + BackupManager.INSTEAD_ADVICE
            )
        return files

    @staticmethod
    def _overlay_live_saves(install_dir: Path, staging: Path) -> None:
        """Put the live install's protected saves onto the staged tree.

        A linked save file or save folder stays a link, also when its target is
        missing right now (an SD card that is not inserted). An empty save folder
        is kept: some games do not create it themselves.
        """
        if not install_dir.exists():
            return
        for root, dirs, files in BackupManager.walk_tree(install_dir):
            root_path = Path(root)
            if root_path == install_dir:
                dirs[:] = [d for d in dirs if not BackupManager.is_furokuya_entry(d)]
            for name in dirs + files:
                full_path = root_path / name
                rel = full_path.relative_to(install_dir)
                if not BackupManager.is_protected_save_path(rel):
                    continue
                if full_path.is_symlink():
                    BackupManager._carry_entry(full_path, staging / rel)
                elif name in dirs:
                    (staging / rel).mkdir(parents=True, exist_ok=True)
                else:
                    BackupManager._place_file(full_path, staging / rel)

    @staticmethod
    def delete_light_backups(install_dir: Path) -> None:
        """Delete the light backups of a game whose original files come from elsewhere."""
        for backup in BackupManager._backups(install_dir):
            if BackupManager.is_light(backup.manifest):
                left = remove_tree(backup.folder)
                if left:
                    logger.warning("Could not delete the light backup %s: %s", backup.folder.name, left)
        with contextlib.suppress(OSError):  # not empty, or not there
            (install_dir / BackupManager.BACKUP_DIR_NAME).rmdir()

    @staticmethod
    def is_light(manifest: Optional[Dict[str, Any]]) -> bool:
        """True for a backup of only the files the patches replaced."""
        return manifest is not None and manifest.get(BackupManager.LIGHT_KEY) is True

    @staticmethod
    def recorded_paths(manifest: Dict[str, Any]) -> set:
        """Paths of the original files and links the backup holds."""
        return set(manifest.get("files") or {}) | set(manifest.get(BackupManager.LINKS_KEY) or {})

    @staticmethod
    def is_unrecorded_link(manifest: Dict[str, Any], path: Path) -> bool:
        """True for a link that an older backup may have left out without a note.

        Those backups did not list links to folders. Such a link can be the game's
        own, and patches do not install links, so it is kept where it is.
        """
        return BackupManager.LINKS_KEY not in manifest and path.is_symlink() and not path.is_file()

    @staticmethod
    def _restore_links_and_folders(staging: Path, manifest: Dict[str, Any]) -> None:
        """Put the game's own links and empty folders back into the staged tree.

        Runs last, so no staged file is written through a link. A folder that is
        already staged at a link's place (it holds saves) is kept. Save paths are
        left as the live install has them.
        """
        for rel in manifest.get(BackupManager.EMPTY_DIRS_KEY) or []:
            if BackupManager.is_protected_save_path(rel):
                continue
            folder = BackupManager._manifest_destination(staging, rel)
            if not os.path.lexists(folder):
                folder.mkdir(parents=True)
        for rel, target in (manifest.get(BackupManager.LINKS_KEY) or {}).items():
            if BackupManager.is_protected_save_path(rel):
                continue
            link = BackupManager._manifest_destination(staging, rel)
            if os.path.lexists(link):
                logger.warning("Kept the current %s instead of the original link", rel)
                continue
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(target)

    @staticmethod
    def _carry_unknown_files(
        install_dir: Path,
        staging: Path,
        manifest: Dict[str, Any],
        added: set,
        aside: Path,
    ) -> List[str]:
        """Move live files that are neither original nor patch-added aside in the stage.

        A file the patch added (from ``added``) is left out, so the swap removes it.
        A protected save is skipped here because ``_overlay_live_saves`` keeps it in
        place. Every other file outside the backup manifest is hardlinked (or copied)
        into ``aside``, a dated ``.furokuya-moved-aside`` folder of the stage, never deleted.
        A file in a game's own nested ``.backup`` folder, a link to a folder or an
        empty folder that an older backup did not list is kept in place.
        Returns the entries moved.
        """
        moved: List[str] = []
        manifest_paths = BackupManager.recorded_paths(manifest)
        for root, dirs, files in BackupManager.walk_tree(install_dir):
            root_path = Path(root)
            if root_path == install_dir:
                dirs[:] = [
                    d for d in dirs
                    if d not in (BackupManager.BACKUP_DIR_NAME, BackupManager.MOVED_ASIDE_DIR_NAME)
                ]
            if not dirs and not files and BackupManager.EMPTY_DIRS_KEY not in manifest:
                (staging / root_path.relative_to(install_dir)).mkdir(parents=True, exist_ok=True)
            linked_dirs = [d for d in dirs if (root_path / d).is_symlink()]
            for name in list(files) + linked_dirs:
                full_path = root_path / name
                rel = full_path.relative_to(install_dir).as_posix()
                if rel in manifest_paths or rel in added:
                    continue
                if BackupManager.is_furokuya_entry(rel) or BackupManager.is_protected_save_path(rel):
                    continue
                kept = staging / rel
                if BackupManager.is_nested_backup_path(rel):
                    if not os.path.lexists(kept):
                        BackupManager._carry_entry(full_path, kept)
                    continue
                if BackupManager.is_unrecorded_link(manifest, full_path) and not os.path.lexists(kept):
                    BackupManager._carry_entry(full_path, kept)
                    continue
                dest = BackupManager._prepare_moved_aside_parent(aside, rel)
                BackupManager._carry_entry(full_path, dest)
                moved.append(rel)
        return moved

    @staticmethod
    def _same_as_backup(live: Path, install_dir: Path, meta: Dict[str, Any], files: Dict[str, Any]) -> bool:
        """True when the live file still has the content the backup recorded."""
        if live.is_symlink():
            # An older backup stored a linked file as a copy. A link to another
            # game file is the original one if both had the same content then,
            # even when a patch has replaced the file it points to.
            try:
                target = live.resolve().relative_to(install_dir.resolve()).as_posix()
            except (OSError, RuntimeError, ValueError):
                target = ""
            if target in files:
                return files[target]["sha256"] == meta["sha256"]
            if not live.is_file():
                return False
        size = meta.get("size")
        if isinstance(size, int) and live.stat().st_size != size:
            return False
        return BackupManager.compute_sha256(live) == meta["sha256"]

    @staticmethod
    def _is_original(live: Path, install_dir: Path, rel: str, manifest: Dict[str, Any]) -> bool:
        """True when the backup holds ``rel`` as it is in the live install now."""
        links = manifest.get(BackupManager.LINKS_KEY) or {}
        files = manifest.get("files") or {}
        if rel in links:
            return live.is_symlink() and os.readlink(live) == links[rel]
        return rel in files and BackupManager._same_as_backup(live, install_dir, files[rel], files)

    @staticmethod
    def keep_files_missing_from_backup(
        game_install_path: Union[str, Path], stage_root: Path, replaced: set, from_patch: set
    ) -> Tuple[List[str], str]:
        """Copy live files a further patch replaces, and no backup holds, into the stage.

        A later patch reuses the backup made before the first one. A file the user
        changed or added since then is in no backup, so its current version goes to
        a dated moved-aside folder. ``from_patch`` are files earlier patches put
        there. Returns the paths kept and the folder; nothing is kept when the
        apply takes a fresh backup, which holds the current files.
        """
        reused = BackupManager.backup_to_reuse(game_install_path) if replaced else None
        if reused is None:
            return [], ""
        manifest = BackupManager._read_backup(reused).manifest
        if BackupManager.is_light(manifest):
            return [], ""  # it saves them itself
        install_dir = BackupManager.real_install_dir(game_install_path)
        aside = BackupManager.new_moved_aside_dir(stage_root)
        kept: List[str] = []
        for rel in sorted(replaced - from_patch):
            live = install_dir / rel
            if BackupManager._is_original(live, install_dir, rel, manifest):
                continue
            BackupManager._carry_entry(live, BackupManager._prepare_moved_aside_parent(aside, rel))
            kept.append(rel)
        return kept, f"{BackupManager.MOVED_ASIDE_DIR_NAME}/{aside.name}"

    @staticmethod
    def _keep_changed_files(
        install_dir: Path,
        staging: Path,
        manifest: Dict[str, Any],
        from_patch: set,
        aside: Path,
    ) -> List[str]:
        """Put a copy of each original file the user changed into ``aside``.

        The restore puts the original back. A live file that differs from it and
        that no patch put there (``from_patch``) was changed by the user or the
        game, so it is kept. Without a patch record nobody can tell who changed
        a file, and every changed file is kept. Returns the paths kept.
        """
        links = manifest.get(BackupManager.LINKS_KEY) or {}
        kept: List[str] = []
        for rel in sorted(BackupManager.recorded_paths(manifest)):
            if rel in from_patch or BackupManager.is_protected_save_path(rel):
                continue
            live = BackupManager.confined_entry(install_dir, rel)
            # Files in a folder that took the place of an original file are not
            # in the manifest; _carry_unknown_files keeps them.
            if live is None or not os.path.lexists(live) or (live.is_dir() and not live.is_symlink()):
                continue
            if BackupManager._is_original(live, install_dir, rel, manifest):
                if live.is_symlink() and rel not in links:
                    staged = BackupManager._manifest_destination(staging, rel)
                    staged.unlink()
                    BackupManager._carry_entry(live, staged)
                continue
            BackupManager._carry_entry(live, BackupManager._prepare_moved_aside_parent(aside, rel))
            kept.append(rel)
        return kept

    @staticmethod
    def _offer_overwritten_saves(
        install_dir: Path, files_backup_dir: Path, manifest: Dict[str, Any], replaced: set, aside: Path
    ) -> List[str]:
        """Copy saves an older Furokuya let a patch overwrite from the backup to ``aside``.

        Such a patch lists the save as replaced. The current save stays in place,
        since the player may have played on with it. Returns the saves copied.
        """
        files = manifest.get("files") or {}
        offered: List[str] = []
        for rel in sorted(replaced & set(files)):
            if not BackupManager.is_protected_save_path(rel):
                continue
            live = BackupManager.confined_entry(install_dir, rel)
            if live is not None and live.is_file() and BackupManager._same_as_backup(
                live, install_dir, files[rel], files
            ):
                continue
            original = BackupManager._manifest_destination(files_backup_dir, rel)
            BackupManager._place_file(original, BackupManager._prepare_moved_aside_parent(aside, rel))
            offered.append(rel)
        return offered

    @staticmethod
    def name_some(paths: List[str], limit: int = 3) -> str:
        """``a, b, c and 4 more`` for a message."""
        shown = ", ".join(paths[:limit])
        more = len(paths) - limit
        return f"{shown} and {more} more" if more > 0 else shown

    @staticmethod
    def _damaged_message(damaged: List[_Backup], install_dir: Path) -> str:
        """Why nothing can be restored, and what is left to do."""
        message = damaged[0].problem
        if "Nothing was changed" not in message:
            message += " Nothing was changed. " + BackupManager.INSTEAD_ADVICE
        known = {backup.folder.name for backup in damaged}
        older = [backup for backup in BackupManager._backups(install_dir) if backup.folder.name not in known]
        if older:
            message += (
                f" An older backup is in {BackupManager.BACKUP_DIR_NAME}/{older[0].folder.name}. Furokuya does not use "
                "it by itself, because it may be of another version of the game. To use it anyway, move the "
                f"damaged folder {damaged[0].folder.name} somewhere else."
            )
        return message

    @staticmethod
    def _stage_light_restore(install_dir: Path, staging: Path, backup: _Backup, ignore_space: bool) -> None:
        """Build the game without the patch: as it is now, minus the files the patch added, plus the saved originals.

        Files the patch did not touch stay as they are. The backup is left out: its
        files are in the game again, and the next patch saves what it replaces then.
        """
        manifest, stored = backup.manifest, backup.folder / "files"
        if not can_hardlink(staging):
            needed = tree_size(install_dir) - tree_size(backup.folder)
            SpaceCheck(install_dir.parent, ignore=ignore_space).require(needed)
        BackupManager._clone_tree(install_dir, staging, skip_dir_names={BackupManager.BACKUP_DIR_NAME})
        BackupManager._carry_backup_folder(install_dir, staging, {backup.folder.name})
        for name in (BackupManager.TRACKING_FILE_NAME, BackupManager.SWAP_MARKER_NAME):
            if os.path.lexists(staging / name):
                (staging / name).unlink()

        record = BackupManager.read_file_record(install_dir)
        added = set(manifest.get(BackupManager.ADDED_KEY) or []) | (record["added"] if record else set())
        for rel in sorted(added):
            entry = BackupManager.confined_entry(staging, rel)
            if entry is None or BackupManager.is_protected_save_path(rel) or BackupManager.is_furokuya_entry(rel):
                continue
            if entry.is_symlink() or entry.is_file():
                entry.unlink()
                BackupManager.prune_empty_parents(staging, entry)

        aside = BackupManager.new_moved_aside_dir(staging)
        for rel in sorted(BackupManager.recorded_paths(manifest)):
            if BackupManager.is_protected_save_path(rel):
                continue
            place = BackupManager._manifest_destination(staging, rel)
            if place.is_dir() and BackupManager._tree_has_files(place):  # the user's, in a folder of the patch
                BackupManager.move_aside(staging, rel, aside)
            elif place.is_symlink() or place.is_file():
                place.unlink()
            elif place.is_dir():
                shutil.rmtree(place)
            meta = (manifest.get("files") or {}).get(rel)
            if meta is None:
                continue  # a link, see below
            BackupManager._put_live_entry(BackupManager._manifest_destination(stored, rel), staging, Path(rel))
            if BackupManager.compute_sha256(place) != meta["sha256"]:
                raise BackupError(f"Rollback failed: restored checksum mismatch for '{rel}'.")
        BackupManager._restore_links_and_folders(staging, manifest)

    @staticmethod
    def _stage_full_restore(
        install_dir: Path,
        staging: Path,
        backup: _Backup,
        newer_build: Optional[str],
        ignore_space: bool,
        log_callback: Optional[Callable[[str], None]],
        held: HeldNotes,
    ) -> None:
        """Build the game from a backup of all its files. ``newer_build`` is the installed one if the backup is older."""
        latest_dir, manifest = backup.folder, backup.manifest
        files_backup_dir, manifest_files = latest_dir / "files", manifest["files"]
        needed = sum((files_backup_dir / rel).stat().st_size for rel in manifest_files)
        if not can_hardlink(staging):  # then what Furokuya and the user keep in the game folder is copied too
            needed += tree_size(install_dir / BackupManager.BACKUP_DIR_NAME)
            needed += tree_size(install_dir / BackupManager.MOVED_ASIDE_DIR_NAME)
        SpaceCheck(install_dir.parent, ignore=ignore_space).require(needed)
        if log_callback:
            log_callback("Verifying restored file integrity...")

        for rel_path_str, meta in manifest_files.items():
            staged_file = BackupManager._manifest_destination(staging, rel_path_str)
            if BackupManager.is_protected_save_path(rel_path_str):
                continue
            backup_file = BackupManager._manifest_destination(files_backup_dir, rel_path_str)
            BackupManager._place_file(backup_file, staged_file)
            if not staged_file.exists():
                raise BackupError(f"Rollback failed: restored file '{rel_path_str}' missing.")
            restored_hash = BackupManager.compute_sha256(staged_file)
            if restored_hash != meta["sha256"]:
                raise BackupError(f"Rollback failed: restored checksum mismatch for '{rel_path_str}'.")

        BackupManager._overlay_live_saves(install_dir, staging)
        backup_root = install_dir / BackupManager.BACKUP_DIR_NAME
        if backup_root.exists():
            BackupManager._clone_tree(backup_root, staging / BackupManager.BACKUP_DIR_NAME)
        moved_root = install_dir / BackupManager.MOVED_ASIDE_DIR_NAME
        if moved_root.is_dir() and not moved_root.is_symlink():
            BackupManager._clone_tree(moved_root, staging / BackupManager.MOVED_ASIDE_DIR_NAME)

        # Only files the patch recorded as added are dropped. Without a record
        # (a patch applied by an older Furokuya) nothing unknown is dropped.
        record = BackupManager.read_file_record(install_dir)
        added = record["added"] if record else set()
        from_patch = added | record["replaced"] if record else set()
        aside = BackupManager.new_moved_aside_dir(staging)
        aside_name = f"{BackupManager.MOVED_ASIDE_DIR_NAME}/{aside.name}"
        changed = BackupManager._keep_changed_files(install_dir, staging, manifest, from_patch, aside)
        moved = BackupManager._carry_unknown_files(install_dir, staging, manifest, added, aside)
        offered = BackupManager._offer_overwritten_saves(
            install_dir, files_backup_dir, manifest, record["replaced"] if record else set(), aside
        )
        if offered:
            held(UserNote(
                f"The patch had overwritten {len(offered)} of your saves: "
                f"{BackupManager.name_some(offered)}. The current saves stay in place, and your "
                f"saves from before the patch are in {aside_name} in the game folder."
            ))
        if changed:
            held(UserNote(
                f"{len(changed)} original file(s) had been changed after the backup: "
                f"{BackupManager.name_some(changed)}. The originals are back, and the changed "
                f"versions are in {aside_name} in the game folder."
            ))
        if moved:
            held(UserNote(
                f"Moved {len(moved)} file(s) that were not part of the patch or the original "
                f"game to {aside_name}."
            ))

        BackupManager._restore_links_and_folders(staging, manifest)
        if newer_build is not None:
            note = BackupManager._older_files_note(
                install_dir, manifest, changed, moved, record["replaced"] if record else set(), newer_build
            )
            atomic_write_text(
                staging / BackupManager.BACKUP_DIR_NAME / latest_dir.name / BackupManager.MANIFEST_NAME,
                json.dumps({**manifest, BackupManager.RESTORED_OVER_KEY: note}, indent=4),
            )

    @staticmethod
    def restore_backup(
        game_install_path: Union[str, Path],
        log_callback: Optional[Callable[[str], None]] = None,
        allow_build_mismatch: bool = False,
        ignore_space: bool = False,
        before_swap: Optional[Callable[[], Any]] = None,
    ) -> bool:
        """
        Restores original game files from the latest backup.

        If Steam updated the game since the backup was taken (the build id in the
        manifest differs from the installed one), the restore is refused with
        ``BackupBuildMismatchError`` before anything changes: Restore via Steam is
        the safe way back. ``allow_build_mismatch=True`` restores anyway; pass it
        only after the user confirmed.

        The next tree is built in a sibling directory, checked, then swapped in
        with two renames. Save files are copied from the live tree and are not
        replaced by backup bytes or resurrected if the user deleted them.

        Files the patch replaced come back from the backup. Files the patch added
        (recorded in ``.patch_applied.json`` at apply time) are removed. An
        original file that something else changed also comes back, and the changed
        version is moved to a dated ``.furokuya-moved-aside`` folder. Any other
        file outside the backup is moved to a dated ``.furokuya-moved-aside`` folder in
        the install, never deleted. A light backup changes only what the patches
        changed (``_stage_light_restore``), and never goes over a newer build. If
        the game is running or the install changes while the restore is prepared,
        it stops and leaves everything as it is.

        Every original file is copied, so ``NotEnoughSpaceError`` stops it when the
        drive is too full for them. ``ignore_space=True`` tries anyway; pass it
        only after the user confirmed. ``before_swap`` runs before the restored
        tree is written to the drive and again right before it goes in, and may
        raise to stop.
        """
        install_dir = BackupManager.real_install_dir(game_install_path)
        BackupManager.require_game_closed(install_dir)
        tell_user(log_callback, BackupManager.recover_interrupted_swap(install_dir))
        if install_dir.exists():
            tell_user(log_callback, BackupManager.sweep_abandoned_stages(install_dir))
        chosen, damaged = BackupManager._choose_backup(game_install_path)
        if chosen is None:
            if not damaged:
                raise BackupError("No valid backup found to restore.")
            raise BackupDamagedError(BackupManager._damaged_message(damaged, install_dir))
        latest_dir, manifest = chosen.folder, chosen.manifest

        stale = BackupManager.stale_build(manifest, game_install_path)
        if stale is not None:
            backup_build, installed_build = stale
            light = BackupManager.is_light(manifest)
            if light or not allow_build_mismatch:
                raise BackupBuildMismatchError(
                    f"Steam updated this game after the backup was taken (backup build "
                    f"{backup_build}, installed build {installed_build}). Restoring the backup "
                    f"would put old files over the new version. Use Restore via Steam instead"
                    + ("." if light else ", or confirm to restore the backup anyway."),
                    backup_build,
                    installed_build,
                    can_overrule=not light,
                )
            logger.warning(
                "Restoring a backup from Steam build %s over installed build %s (confirmed)",
                backup_build, installed_build,
            )
            if log_callback:
                log_callback(
                    f"Warning: restoring a backup from Steam build {backup_build} over build "
                    f"{installed_build}, as confirmed."
                )

        if log_callback:
            log_callback(f"Verifying backup integrity from {latest_dir.name}...")

        files_backup_dir = latest_dir / "files"
        manifest_files = BackupManager._checked_manifest_files(manifest)

        # Read-only integrity check. Nothing in the live install is renamed yet.
        # Reject a path before joining it, so a ``..`` entry is not hashed or written.
        for rel_path_str, meta in manifest_files.items():
            backup_file = BackupManager._manifest_destination(files_backup_dir, rel_path_str)
            current_hash = BackupManager.compute_sha256(backup_file)
            if current_hash != meta["sha256"]:
                raise BackupDamagedError(
                    f"Corrupted backup: checksum mismatch for '{rel_path_str}'. "
                    "Nothing was changed. " + BackupManager.INSTEAD_ADVICE
                )

        if log_callback:
            log_callback("Restoring original files and purging patch files...")

        staging = None
        swapped = False
        after: List[str] = []  # about copies of the game that were kept or are left
        held = HeldNotes(log_callback)
        try:
            # A save written from here on is not in the stage; see the check
            # before the swap.
            live_baseline = BackupManager.fingerprint_tree(install_dir)
            staging = BackupManager.make_staging_dir(install_dir)
            if BackupManager.is_light(manifest):
                BackupManager._stage_light_restore(install_dir, staging, chosen, ignore_space)
            else:
                BackupManager._stage_full_restore(
                    install_dir, staging, chosen, stale[1] if stale else None, ignore_space, log_callback, held
                )

            def last_checks() -> None:
                if BackupManager.fingerprint_tree(install_dir) != live_baseline:
                    raise BackupError(
                        "The game folder changed while the restore was being prepared, for example "
                        "by a new save. Nothing was restored. Close the game and try again."
                    )
                BackupManager.require_game_closed(install_dir)
                if before_swap is not None:
                    before_swap()

            last_checks()
            after += BackupManager.commit_directory_swap(staging, install_dir, last_checks) or []
            swapped = True
            held.release()
        finally:
            if staging is not None and not swapped:
                after += BackupManager.remove_stage(staging)
            # A finished swap, or a second rename that was rolled back, leaves the
            # install in place. A crash between the renames leaves .furokuya-old for
            # the next recover_interrupted_swap call and must not be deleted here.
            if install_dir.exists():
                BackupManager.recover_interrupted_swap(install_dir)
            tell_user(log_callback, after)

        if log_callback:
            if manifest.get("is_clean_original", True) is True:
                log_callback("Rollback successful! Original game restored.")
            else:
                log_callback(UserNote(
                    "The game is as it was when the backup was made, but it already held patched files then. "
                    + BackupManager.ORIGINAL_FILES_ADVICE
                ))

        return True
