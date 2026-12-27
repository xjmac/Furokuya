"""One way to change ``localconfig.vdf`` and ``shortcuts.vdf`` for every Furokuya writer.

``edit_steam_file`` reads the file, lets the caller change it, makes a backup
and puts the new file in place, all under one lock. As the last thing before
the rename it checks again that Steam is not running and that the file is
still the one that was read. A moment remains between that check and the
rename; nothing outside Steam can close it.
"""

from __future__ import annotations

import fcntl
import os
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator, NamedTuple, Optional, Set

from . import steam_guard
from .exceptions import SteamFileError, SteamRunningError
from .safe_write import atomic_write_bytes, make_backup, prune_backups

__all__ = ["BACKUP_KEEP", "FILE_CHANGED_MESSAGE", "LOCK_FILE_NAME", "SteamEdit", "edit_steam_file", "lossy_file_error",
           "steam_write_lock"]

# localconfig.vdf can be several MB; keep only this many backups per file.
BACKUP_KEEP = 5
# How often a file that another program changed meanwhile is read again.
EDIT_ATTEMPTS = 5
FILE_CHANGED_MESSAGE = (
    "Another program kept changing this Steam config file, so Furokuya left it alone. Try again in a moment."
)

# The name from when only shortcuts.vdf was locked. It stays, so an older Furokuya
# that still runs after an update shares the lock.
LOCK_FILE_NAME = "shortcuts-vdf.lock"

_thread_lock = threading.RLock()
_held: Set[Path] = set()  # lock files this process holds; guarded by _thread_lock


def _lock_dir() -> Path:
    from .luna import furokuya_share_dir

    return furokuya_share_dir()


def _open_locked(path: Path) -> int:
    """Lock ``path`` and return its descriptor."""
    while True:
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            mine = os.fstat(fd)
            try:
                current = os.stat(path)
            except FileNotFoundError:
                current = None
        except BaseException:
            os.close(fd)
            raise
        if current is not None and (current.st_dev, current.st_ino) == (mine.st_dev, mine.st_ino):
            return fd
        # Deleted while this process waited (the uninstaller removes the whole
        # folder): others lock a new file by now, so this lock means nothing.
        os.close(fd)


@contextmanager
def steam_write_lock(lock_dir: Optional[Path] = None) -> Iterator[None]:
    """One read-change-write of a Steam config file at a time, across threads and Furokuya processes.

    A thread that has the lock may take it again. Raises SteamFileError when
    the lock file cannot be created: without it another Furokuya process could
    write the same file at the same time and one of the changes would be lost.
    """
    path = Path(lock_dir if lock_dir is not None else _lock_dir()) / LOCK_FILE_NAME
    with _thread_lock:
        if path in _held:
            # flock works per open file, so locking again would wait for itself.
            yield
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = _open_locked(path)
        except OSError as exc:
            raise SteamFileError(
                f"Furokuya could not lock Steam's config files with {path} ({exc}), so nothing was changed."
            ) from exc
        _held.add(path)
        try:
            yield
        finally:
            _held.discard(path)
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)


def lossy_file_error(path: Path) -> SteamFileError:
    """For a file whose unchanged content would not survive being written back."""
    return SteamFileError(
        f"{path} holds something Furokuya cannot write back as it is (for example text that is not UTF-8, or the same "
        "entry twice), so Furokuya left the file alone. Make this change in Steam instead."
    )


class SteamEdit(NamedTuple):
    """What ``edit_steam_file`` did. ``backup`` is None when there was no file before."""

    written: bool = False
    backup: Optional[Path] = None


class _FileChanged(Exception):
    """The file is no longer the one that was read."""


def _read(path: Path) -> Optional[bytes]:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def edit_steam_file(
    path: Path,
    change: Callable[[Optional[bytes]], Optional[bytes]],
    *,
    steam_root: Optional[Path] = None,
    write: Callable[..., None] = atomic_write_bytes,
) -> SteamEdit:
    """Replace a Steam config file with what ``change`` makes of its content.

    ``change`` gets the bytes (None when there is no file) and returns the new
    ones, or None to leave the file alone. It runs again with the new content
    when another program wrote the file meanwhile. Raises SteamRunningError
    when Steam runs, SteamFileError when the file cannot be locked or keeps
    changing, and OSError when it cannot be read or written. The file is as it
    was then, and no backup of it stays behind.
    """
    path = Path(path)
    with steam_write_lock():
        for _attempt in range(EDIT_ATTEMPTS):
            original = _read(path)
            updated = change(original)
            if updated is None:
                return SteamEdit()

            def check() -> None:
                # Steam first: when it has just exited, its last save is found by the comparison.
                if steam_guard.is_steam_running(steam_root=steam_root):
                    raise SteamRunningError(steam_guard.STEAM_RUNNING_MESSAGE)
                if _read(path) != original:
                    raise _FileChanged

            backup: Optional[Path] = None
            try:
                check()
                backup = make_backup(path)
                write(path, updated, before_replace=check)
            except BaseException as exc:
                if backup is not None:
                    backup.unlink(missing_ok=True)
                if isinstance(exc, _FileChanged):
                    continue
                raise
            if backup is not None:
                prune_backups(path, BACKUP_KEEP, newest=backup)
            return SteamEdit(True, backup)
    raise SteamFileError(FILE_CHANGED_MESSAGE)
