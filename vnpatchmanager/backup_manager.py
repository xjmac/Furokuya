import os
import json
import shutil
import hashlib
import tempfile
import time
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Optional, Tuple, Union
from .exceptions import BackupBuildMismatchError, BackupError

logger = logging.getLogger(__name__)

class BackupManager:
    """Manages creation, verification, and atomic rollback of game backups."""

    BACKUP_DIR_NAME = ".backup"
    MANIFEST_NAME = "manifest.json"
    TRACKING_FILE_NAME = ".patch_applied.json"
    # Files a restore cannot account for are moved here, under a dated folder,
    # instead of being deleted.
    MOVED_ASIDE_DIR_NAME = ".vnpm-moved-aside"
    _SAVE_DIR_NAMES = frozenset({"save", "saves", "savedata"})
    _OLD_SUFFIX = ".vnpm-old"
    _KEPT_OLD_SUFFIX = ".vnpm-old-kept-"
    _STAGE_PREFIX = ".vnpm-stage-"
    # Written into a stage just before it is swapped in. Its presence in the
    # install proves the swap finished, so a leftover .vnpm-old is safe to delete.
    SWAP_MARKER_NAME = ".vnpm-swap-complete"
    # The manifest key holding the Steam build id the backup was taken from.
    BUILD_ID_KEY = "steam_build_id"
    _BACKUP_PROGRESS_INTERVAL = 100
    # Archives and the trees they unpack. A restored game backup is not capped.
    MAX_BOUND_FILES = 100_000
    MAX_BOUND_BYTES = 32 * 1024 ** 3

    @staticmethod
    def is_protected_save_path(relative_path: Union[str, Path]) -> bool:
        """Return True for user save files that rollback keeps in place.

        Rollback never deletes or overwrites these. Other files the patch did not
        add are moved aside, not deleted.

        A path is protected when any component is ``save``, ``saves``, or ``savedata``,
        or when the filename ends with ``.save``. Matching is case-insensitive.
        """
        text = str(relative_path).replace("\\", "/")
        rel = Path(text)
        if rel.name.lower().endswith(".save"):
            return True
        return any(part.lower() in BackupManager._SAVE_DIR_NAMES for part in rel.parts)

    @staticmethod
    def _old_tree_path(install_dir: Path) -> Path:
        return install_dir.parent / f".{install_dir.name}{BackupManager._OLD_SUFFIX}"

    @staticmethod
    def is_vnpm_entry(relative_path: Union[str, Path]) -> bool:
        """True for VNPM's own top-level entries: the backup store, the tracking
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
    def is_nested_backup_path(relative_path: Union[str, Path]) -> bool:
        """True for a path inside (or naming) a game's own ``.backup`` folder below the root.

        Only ``<install>/.backup`` belongs to VNPM. Backups taken by older VNPM
        versions skipped nested ``.backup`` folders, so their manifests do not
        list these files; restore keeps them in place instead of moving them aside.
        """
        parts = Path(str(relative_path).replace("\\", "/")).parts
        return len(parts) > 1 and BackupManager.BACKUP_DIR_NAME in parts[1:]

    @staticmethod
    def read_file_record(install_dir: Union[str, Path]) -> Optional[Dict[str, Any]]:
        """Return the files the applied patch added and replaced, or None.

        The lists come from ``.patch_applied.json``. A patch applied by an older
        VNPM has no lists, and None is returned. ``complete`` is False when the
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
    def confined_entry(root: Union[str, Path], relative: object) -> Optional[Path]:
        """Return ``relative`` under ``root``, or None if it could leave ``root``.

        Unlike ``_manifest_destination`` the last component is not resolved, so a
        symlink can be removed or moved without following it.
        """
        if not isinstance(relative, str) or not relative.strip():
            return None
        normalized = relative.replace("\\", "/").strip()
        drive_prefix = len(normalized) >= 2 and normalized[0].isalpha() and normalized[1] == ":"
        if normalized.startswith("/") or drive_prefix:
            return None
        parts = [part for part in normalized.split("/") if part not in ("", ".")]
        if not parts or any(part == ".." for part in parts):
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
        """Return an unused dated folder under ``root/.vnpm-moved-aside``. Not created."""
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
    def _tree_has_files(root: Path) -> bool:
        """True when ``root`` holds any file or symlink. Empty folders do not count."""
        for _dirpath, dirs, files in os.walk(root, followlinks=False):
            if files:
                return True
            if any((Path(_dirpath) / d).is_symlink() for d in dirs):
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
    def recover_interrupted_swap(install_dir: Union[str, Path]) -> None:
        """Finish or undo a directory swap that stopped between the two renames.

        ``.vnpm-old`` can be the only full copy of the game, so it is deleted only
        when the install proves the swap finished (it holds the swap marker):

        - install missing: the previous tree is renamed back;
        - install holds the marker: the swap finished, the leftover is removed;
        - install holds no files (for example Steam recreated an empty folder
          after a crash): the empty folder is removed and the previous tree is
          renamed back;
        - otherwise it cannot tell which copy is right, so neither is deleted:
          the previous tree is renamed to ``.{name}.vnpm-old-kept-<time>``.

        The previous tree is never renamed over an install that holds files.
        """
        install_dir = Path(install_dir)
        old = BackupManager._old_tree_path(install_dir)
        if not (old.exists() or old.is_symlink()):
            if install_dir.is_dir():
                BackupManager._clear_swap_marker(install_dir)
            return
        if not install_dir.exists() and not install_dir.is_symlink():
            logger.warning("Recovering interrupted install swap for %s", install_dir)
            os.replace(old, install_dir)
            return
        marker = install_dir / BackupManager.SWAP_MARKER_NAME
        if install_dir.is_dir() and not install_dir.is_symlink() and marker.is_file() and not marker.is_symlink():
            if old.is_symlink() or not old.is_dir():
                old.unlink()
            else:
                shutil.rmtree(old, ignore_errors=True)
            if not (old.exists() or old.is_symlink()):
                BackupManager._clear_swap_marker(install_dir)
            return
        if (
            install_dir.is_dir()
            and not install_dir.is_symlink()
            and not BackupManager._tree_has_files(install_dir)
        ):
            logger.warning(
                "Install folder %s is empty but a previous full copy exists; putting it back",
                install_dir.name,
            )
            shutil.rmtree(install_dir)
            os.replace(old, install_dir)
            return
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

    @staticmethod
    def read_steam_build_id(install_dir: Union[str, Path], app_id: object) -> Optional[str]:
        """Return the Steam build id of the installed game, or None if unknown.

        It is read from ``appmanifest_<app_id>.acf`` in the library that holds
        ``steamapps/common/<install>``. Non-Steam games have none.
        """
        app = str(app_id or "").strip()
        if not app.isdigit():
            return None
        install_dir = Path(install_dir)
        if install_dir.parent.name != "common":
            return None
        acf = install_dir.parent.parent / f"appmanifest_{app}.acf"
        try:
            import vdf

            with open(acf, "r", encoding="utf-8", errors="replace") as handle:
                data = vdf.load(handle)
        except Exception:
            return None
        state = data.get("AppState") if isinstance(data, dict) else None
        if not isinstance(state, dict):
            return None
        build = str(state.get("buildid") or "").strip()
        if not build or build == "0":
            return None
        return build

    @staticmethod
    def stale_build(manifest: Optional[Dict[str, Any]], install_dir: Union[str, Path]) -> Optional[Tuple[str, str]]:
        """Return (backup build, installed build) when Steam updated the game since
        the backup was taken. None when they match or either one is unknown."""
        if not manifest:
            return None
        stored = str(manifest.get(BackupManager.BUILD_ID_KEY) or "").strip()
        if not stored:
            return None
        current = BackupManager.read_steam_build_id(install_dir, manifest.get("steam_app_id"))
        if current is None or current == stored:
            return None
        return stored, current

    @staticmethod
    def sweep_abandoned_stages(install_dir: Union[str, Path]) -> None:
        """Delete leftover ``.{install}.vnpm-stage-*`` siblings of this install.

        A symlink is unlinked and not followed. ``.vnpm-old`` is left for
        ``recover_interrupted_swap``. Other installs in the same parent stay.
        """
        install_dir = Path(install_dir)
        parent = install_dir.parent
        prefix = f".{install_dir.name}{BackupManager._STAGE_PREFIX}"
        try:
            children = list(parent.iterdir())
        except OSError as exc:
            logger.warning("Cannot list staging siblings of %s: %s", install_dir.name, exc)
            return
        for child in children:
            if not child.name.startswith(prefix):
                continue
            try:
                if child.is_symlink():
                    child.unlink()
                elif child.is_dir():
                    shutil.rmtree(child)
                elif child.exists():
                    child.unlink()
                else:
                    continue
            except OSError as exc:
                logger.warning("Failed to remove abandoned stage %s: %s", child.name, exc)
                continue
            logger.info("Removed abandoned stage %s", child.name)

    @staticmethod
    def make_staging_dir(install_dir: Union[str, Path]) -> Path:
        """Create a sibling staging directory on the same filesystem as the install."""
        install_dir = Path(install_dir)
        return Path(tempfile.mkdtemp(
            prefix=f".{install_dir.name}{BackupManager._STAGE_PREFIX}",
            dir=str(install_dir.parent),
        ))

    @staticmethod
    def commit_directory_swap(staging: Union[str, Path], install_dir: Union[str, Path]) -> None:
        """Replace ``install_dir`` with ``staging`` via two same-filesystem renames.

        On failure of the second rename, the previous tree is moved back when that
        rename itself succeeds. A crash that skips that rollback leaves the complete
        previous tree at ``.vnpm-old``. The stage carries the swap marker, so a
        crash after the second rename is told apart from one before it.
        """
        install_dir = Path(install_dir)
        staging = Path(staging)
        BackupManager.recover_interrupted_swap(install_dir)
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
            if old.is_symlink() or not old.is_dir():
                old.unlink()
            else:
                shutil.rmtree(old)
        BackupManager._clear_swap_marker(install_dir)
        marker = staging / BackupManager.SWAP_MARKER_NAME
        if marker.is_symlink() or marker.is_dir():
            raise BackupError("The staged tree holds an unexpected swap marker entry.")
        marker.write_text("", encoding="utf-8")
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
        shutil.rmtree(old, ignore_errors=True)
        # Keep the marker while any of the old tree is left, so the next
        # recovery knows it may delete the rest.
        if not (old.exists() or old.is_symlink()):
            BackupManager._clear_swap_marker(install_dir)

    @staticmethod
    def _place_file(src: Path, dest: Path) -> None:
        """Copy ``src`` onto ``dest`` through a same-directory temp name and ``os.replace``.

        ``os.replace`` swaps the directory entry, so a hardlinked ``dest`` is not
        written through. A crash during the copy leaves the previous ``dest`` in place.
        If the copy produces no file, ``dest`` is left unchanged and the caller checks.
        """
        src = Path(src)
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.is_symlink():
            dest.unlink()
        elif dest.is_dir():
            shutil.rmtree(dest)
        partial = dest.with_name(dest.name + ".vnpm-partial")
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
    ) -> None:
        """Reproduce ``src`` at ``dest``, hardlinking files when the filesystem allows.

        Directory symlinks are not followed. File symlinks are recreated. ``OSError``
        from ``os.link`` (exFAT, FAT, cross-device) falls back to ``_place_file``.

        With ``link_files=False`` every regular file is a real copy. Use it when a
        third-party program (a Proton installer) will write into ``dest``: such a
        program may rewrite a file in place, which would change a hardlinked
        source file too.

        ``skip_dir_names`` are skipped only directly under ``src`` (VNPM's own
        ``<install>/.backup``); a folder of the same name deeper in the tree is
        the game's own and is cloned.
        """
        src = Path(src)
        dest = Path(dest)
        if not src.exists() and not src.is_symlink():
            return
        if src.is_symlink():
            dest.parent.mkdir(parents=True, exist_ok=True)
            if not dest.exists() and not dest.is_symlink():
                dest.symlink_to(os.readlink(src))
            return
        if not src.is_dir():
            BackupManager._place_file(src, dest)
            return

        skip = set(skip_dir_names or ())
        dest.mkdir(parents=True, exist_ok=True)
        for root, dirs, files in os.walk(src, followlinks=False):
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
    def has_backup(game_install_path: Union[str, Path]) -> bool:
        """Checks if a valid backup with manifest exists in the game's .backup directory."""
        backup_root = Path(game_install_path) / BackupManager.BACKUP_DIR_NAME
        if not backup_root.exists() or not backup_root.is_dir():
            return False
        for item in backup_root.iterdir():
            if item.is_dir() and (item / BackupManager.MANIFEST_NAME).exists():
                return True
        return False

    @staticmethod
    def get_latest_backup(game_install_path: Union[str, Path]) -> Tuple[Optional[Path], Optional[Dict[str, Any]]]:
        """Returns the path to the newest backup directory and its parsed manifest."""
        backup_root = Path(game_install_path) / BackupManager.BACKUP_DIR_NAME
        if not backup_root.exists() or not backup_root.is_dir():
            return None, None

        valid_backups = []
        for item in backup_root.iterdir():
            if item.is_dir():
                manifest_file = item / BackupManager.MANIFEST_NAME
                if manifest_file.exists():
                    try:
                        with open(manifest_file, "r") as f:
                            manifest = json.load(f)
                            ts = manifest.get("timestamp", 0)
                            valid_backups.append((ts, item, manifest))
                    except Exception as e:
                        logger.warning(f"Error reading manifest in {item}: {e}")

        if not valid_backups:
            return None, None

        # Sort by timestamp descending
        valid_backups.sort(key=lambda x: x[0], reverse=True)
        _, latest_dir, latest_manifest = valid_backups[0]
        return latest_dir, latest_manifest

    @staticmethod
    def has_clean_backup(game_install_path: Union[str, Path]) -> bool:
        """Returns True if the newest backup is marked clean and free of pre-existing patch files."""
        _, manifest = BackupManager.get_latest_backup(game_install_path)
        if not manifest:
            return False
        return manifest.get("is_clean_original", True) is True

    @staticmethod
    def create_backup(
        game_install_path: Union[str, Path],
        app_id: Union[str, int],
        game_name: str,
        patch_source_dir: Optional[Union[str, Path]] = None,
        log_callback: Optional[Callable[[str], None]] = None,
        backup_parent: Optional[Union[str, Path]] = None,
    ) -> Path:
        """
        Computes SHA256 checksums of all original game files, stores them in
        .backup/<timestamp>/ with a manifest.json. Pass ``backup_parent`` to write
        that directory under a staging tree instead of the live install.
        Checks for patch file hash collisions to detect pre-patched games.
        """
        install_dir = Path(game_install_path)
        if not install_dir.exists():
            raise BackupError(f"Game directory does not exist: {install_dir}")

        now = time.time()
        iso_str = datetime.fromtimestamp(now, tz=timezone.utc).isoformat()
        folder_tag = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y%m%d_%H%M%S")

        parent = Path(backup_parent) if backup_parent is not None else install_dir
        backup_dir = parent / BackupManager.BACKUP_DIR_NAME / f"backup_{folder_tag}"
        files_backup_dir = backup_dir / "files"
        files_backup_dir.mkdir(parents=True, exist_ok=True)

        logger.info("Creating backup for %s in %s", game_name, backup_dir.name)
        if log_callback:
            log_callback(f"Creating backup for {game_name} in {backup_dir.name}...")

        # Pre-scan patch directory to collect known patch hashes
        patch_hashes = set()
        if patch_source_dir and Path(patch_source_dir).exists():
            p_source = Path(patch_source_dir)
            for p_root, _, p_files in os.walk(p_source):
                for p_file in p_files:
                    p_full = Path(p_root) / p_file
                    try:
                        patch_hashes.add(BackupManager.compute_sha256(p_full))
                    except (OSError, PermissionError) as e:
                        logger.warning(f"Cannot hash patch file {p_full}: {e}")

        detected_collisions = []
        files_manifest: Dict[str, Dict[str, Union[str, int]]] = {}
        manifest_data = {
            "timestamp": now,
            "iso_timestamp": iso_str,
            "steam_app_id": str(app_id),
            "game_name": game_name,
            # None for non-Steam games or when Steam's app manifest is unreadable.
            BackupManager.BUILD_ID_KEY: BackupManager.read_steam_build_id(install_dir, app_id),
            "is_clean_original": True,
            "detected_collisions": [],
            "files": files_manifest,
        }

        # Recursively scan original files. Only VNPM's own top-level .backup and
        # moved-aside folders are pruned; a game's nested .backup is a game folder.
        for root, dirs, files in os.walk(install_dir):
            root_path = Path(root)
            if root_path == install_dir:
                dirs[:] = [
                    d for d in dirs
                    if d not in (BackupManager.BACKUP_DIR_NAME, BackupManager.MOVED_ASIDE_DIR_NAME)
                ]

            for file_name in files:
                # Skip .patch_applied.json from previous runs if any
                if file_name == BackupManager.TRACKING_FILE_NAME:
                    continue
                if root_path == install_dir and file_name == BackupManager.SWAP_MARKER_NAME:
                    continue

                full_file_path = root_path / file_name
                rel_path = full_file_path.relative_to(install_dir)
                rel_path_str = str(rel_path)

                sha256_hash = BackupManager.compute_sha256(full_file_path)
                file_size = full_file_path.stat().st_size

                if patch_hashes and sha256_hash in patch_hashes:
                    detected_collisions.append(rel_path_str)

                # Copy to backup location
                dst_backup_file = files_backup_dir / rel_path
                dst_backup_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(full_file_path, dst_backup_file)

                files_manifest[rel_path_str] = {
                    "sha256": sha256_hash,
                    "size": file_size
                }
                copied = len(files_manifest)
                if copied % BackupManager._BACKUP_PROGRESS_INTERVAL == 0:
                    logger.info("Backup progress for %s: %s files", game_name, copied)
                    if log_callback:
                        log_callback(f"Backup progress for {game_name}: {copied} files")

        if detected_collisions:
            manifest_data["is_clean_original"] = False
            manifest_data["detected_collisions"] = detected_collisions
            if log_callback:
                log_callback(f"Warning: Pre-existing patch file(s) detected: {', '.join(detected_collisions[:3])}")

        manifest_file = backup_dir / BackupManager.MANIFEST_NAME
        with open(manifest_file, "w") as f:
            json.dump(manifest_data, f, indent=4)

        file_count = len(files_manifest)
        logger.info("Backup complete for %s: %s files", game_name, file_count)
        if log_callback:
            log_callback(f"Backup complete: {file_count} files cataloged.")

        return backup_dir

    @staticmethod
    def replace_stage_backup(
        stage_root: Union[str, Path],
        install_dir: Union[str, Path],
        app_id: Union[str, int],
        game_name: str,
        patch_source_dir: Optional[Union[str, Path]] = None,
        log_callback: Optional[Callable[[str], None]] = None,
    ) -> None:
        """Drop any ``.backup`` the patch wrote into the stage, then install the trusted one.

        A symlink is unlinked and not followed, so a patch cannot aim ``.backup`` at
        another directory and have it deleted. An existing live backup is cloned,
        unless Steam updated the game since it was taken (the build ids differ):
        then a fresh backup of the live install is written and the stale one is
        not carried over, because restoring it would mix two game versions.
        Otherwise a new backup of the still-unpatched live install is written here.
        """
        stage_root = Path(stage_root)
        install_dir = Path(install_dir)
        planted = stage_root / BackupManager.BACKUP_DIR_NAME
        if planted.is_symlink():
            planted.unlink()
        elif planted.is_dir():
            shutil.rmtree(planted)
        elif planted.exists():
            planted.unlink()

        if BackupManager.has_backup(install_dir):
            _, manifest = BackupManager.get_latest_backup(install_dir)
            stale = BackupManager.stale_build(manifest, install_dir)
            if stale is None:
                BackupManager._clone_tree(
                    install_dir / BackupManager.BACKUP_DIR_NAME,
                    stage_root / BackupManager.BACKUP_DIR_NAME,
                )
                return
            backup_build, installed_build = stale
            logger.warning(
                "Backup of %s is from Steam build %s, installed build is %s; taking a fresh backup",
                game_name, backup_build, installed_build,
            )
            still_patched = BackupManager.read_file_record(install_dir) is not None or (
                install_dir / BackupManager.TRACKING_FILE_NAME
            ).exists()
            if still_patched:
                logger.warning("An earlier patch is still in %s; the fresh backup may include it", game_name)
            if log_callback:
                log_callback(
                    f"Steam updated {game_name} since the last backup (build {backup_build} "
                    f"-> {installed_build}). Taking a fresh backup of the current files..."
                )
                if still_patched:
                    log_callback(
                        "Warning: an earlier patch is still in the game folder, so the fresh "
                        "backup may include patched files. Use Restore via Steam to get clean files."
                    )

        if log_callback:
            log_callback("Creating backup of original game files and computing SHA256 checksums...")
        BackupManager.create_backup(
            install_dir,
            app_id,
            game_name,
            patch_source_dir=patch_source_dir,
            log_callback=log_callback,
            backup_parent=stage_root,
        )

    @staticmethod
    def _manifest_destination(root: Path, relative: object) -> Path:
        """Return ``relative`` under ``root``, or raise if it would leave ``root``.

        Empty, absolute, drive-prefixed, and ``..`` paths are rejected before any
        read or write. ``resolve`` also rejects a path that leaves through a symlink.
        """
        if not isinstance(relative, str) or not relative.strip():
            raise BackupError("Backup manifest path is empty")
        normalized = relative.replace("\\", "/").strip()
        drive_prefix = len(normalized) >= 2 and normalized[0].isalpha() and normalized[1] == ":"
        if normalized.startswith("/") or drive_prefix:
            raise BackupError(f"Backup manifest path escapes the stage: {relative}")
        parts = [part for part in normalized.split("/") if part not in ("", ".")]
        if not parts or any(part == ".." for part in parts):
            raise BackupError(f"Backup manifest path escapes the stage: {relative}")
        dest = Path(root).joinpath(*parts)
        root_resolved = Path(root).resolve()
        if not dest.resolve().is_relative_to(root_resolved):
            raise BackupError(f"Backup manifest path escapes the stage: {relative}")
        return dest

    @staticmethod
    def _overlay_live_saves(install_dir: Path, staging: Path) -> None:
        """Copy protected save files from the live install onto the staged tree."""
        if not install_dir.exists():
            return
        for root, dirs, files in os.walk(install_dir, followlinks=False):
            root_path = Path(root)
            if root_path == install_dir:
                dirs[:] = [d for d in dirs if d != BackupManager.BACKUP_DIR_NAME]
            for file_name in files:
                full_path = root_path / file_name
                rel = full_path.relative_to(install_dir)
                if not BackupManager.is_protected_save_path(rel):
                    continue
                BackupManager._place_file(full_path, staging / rel)

    @staticmethod
    def _carry_unknown_files(
        install_dir: Path,
        staging: Path,
        manifest_paths: set,
        added: set,
    ) -> Tuple[int, Optional[Path]]:
        """Move live files that are neither original nor patch-added aside in the stage.

        A file the patch added (from ``added``) is left out, so the swap removes it.
        A protected save is skipped here because ``_overlay_live_saves`` keeps it in
        place. Every other file outside the backup manifest is hardlinked (or copied)
        into a dated ``.vnpm-moved-aside`` folder of the stage, never deleted.
        A file in a game's own nested ``.backup`` folder that the backup does not
        list (older backups skipped those folders) is kept in place.
        Returns the number of entries moved and the folder used.
        """
        aside: Optional[Path] = None
        moved = 0
        for root, dirs, files in os.walk(install_dir, followlinks=False):
            root_path = Path(root)
            if root_path == install_dir:
                dirs[:] = [
                    d for d in dirs
                    if d not in (BackupManager.BACKUP_DIR_NAME, BackupManager.MOVED_ASIDE_DIR_NAME)
                ]
            linked_dirs = [d for d in dirs if (root_path / d).is_symlink()]
            for name in list(files) + linked_dirs:
                full_path = root_path / name
                rel = full_path.relative_to(install_dir).as_posix()
                if rel in manifest_paths or rel in added:
                    continue
                if BackupManager.is_vnpm_entry(rel) or BackupManager.is_protected_save_path(rel):
                    continue
                if BackupManager.is_nested_backup_path(rel):
                    kept = staging / rel
                    if not (kept.exists() or kept.is_symlink()):
                        BackupManager._carry_entry(full_path, kept)
                    continue
                if aside is None:
                    aside = BackupManager.new_moved_aside_dir(staging)
                dest = BackupManager._prepare_moved_aside_parent(aside, rel)
                BackupManager._carry_entry(full_path, dest)
                moved += 1
        return moved, aside

    @staticmethod
    def restore_backup(
        game_install_path: Union[str, Path],
        log_callback: Optional[Callable[[str], None]] = None,
        allow_build_mismatch: bool = False,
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
        (recorded in ``.patch_applied.json`` at apply time) are removed. Any other
        file outside the backup is moved to a dated ``.vnpm-moved-aside`` folder in
        the install, never deleted.
        """
        install_dir = Path(game_install_path)
        BackupManager.recover_interrupted_swap(install_dir)
        if install_dir.exists():
            BackupManager.sweep_abandoned_stages(install_dir)
        latest_dir, manifest = BackupManager.get_latest_backup(install_dir)

        if not latest_dir or not manifest:
            raise BackupError("No valid backup found to restore.")

        stale = BackupManager.stale_build(manifest, install_dir)
        if stale is not None:
            backup_build, installed_build = stale
            if not allow_build_mismatch:
                raise BackupBuildMismatchError(
                    f"Steam updated this game after the backup was taken (backup build "
                    f"{backup_build}, installed build {installed_build}). Restoring the backup "
                    f"would put old files over the new version. Use Restore via Steam instead, "
                    f"or confirm to restore the backup anyway.",
                    backup_build,
                    installed_build,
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
        manifest_files = manifest.get("files", {})

        # Read-only integrity check. Nothing in the live install is renamed yet.
        # Reject a path before joining it, so a ``..`` entry is not hashed or written.
        for rel_path_str, meta in manifest_files.items():
            backup_file = BackupManager._manifest_destination(files_backup_dir, rel_path_str)
            if not backup_file.exists():
                raise BackupError(f"Corrupted backup: missing file '{rel_path_str}' in backup storage.")
            current_hash = BackupManager.compute_sha256(backup_file)
            if current_hash != meta["sha256"]:
                raise BackupError(f"Corrupted backup: checksum mismatch for '{rel_path_str}'.")

        if log_callback:
            log_callback("Restoring original files and purging patch files...")

        staging = None
        swapped = False
        try:
            staging = BackupManager.make_staging_dir(install_dir)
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
            # (a patch applied by an older VNPM) nothing unknown is dropped.
            record = BackupManager.read_file_record(install_dir)
            added = record["added"] if record else set()
            moved, aside = BackupManager._carry_unknown_files(
                install_dir, staging, set(manifest_files), added
            )
            if moved and aside is not None and log_callback:
                log_callback(
                    f"Moved {moved} file(s) that were not part of the patch or the original "
                    f"game to {BackupManager.MOVED_ASIDE_DIR_NAME}/{aside.name}."
                )

            BackupManager.commit_directory_swap(staging, install_dir)
            swapped = True
        finally:
            if staging is not None and staging.exists() and not swapped:
                shutil.rmtree(staging, ignore_errors=True)
            # A finished swap, or a second rename that was rolled back, leaves the
            # install in place. A crash between the renames leaves .vnpm-old for
            # the next recover_interrupted_swap call and must not be deleted here.
            if install_dir.exists():
                BackupManager.recover_interrupted_swap(install_dir)

        if log_callback:
            log_callback("Rollback successful! Original game restored.")

        return True
