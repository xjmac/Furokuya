"""Atomic file replacement and bounded backups for files VNPM rewrites.

Every writer gets its own temp file (``mkstemp`` in the target's directory),
so two writers never share a partial file. The temp file is fsynced, given the
original file's mode (0644 for a new file), renamed over the target, and the
directory is fsynced so the rename survives a power loss.

A path that is a symlink keeps being one: the file it leads to is replaced,
through a temp file beside that file.
"""

from __future__ import annotations

import errno
import os
import re
import shutil
import stat
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, List, Optional, Tuple

__all__ = [
    "DEFAULT_FILE_MODE",
    "atomic_write_bytes",
    "atomic_write_text",
    "bounded_backup",
    "fsync_dir",
    "list_backups",
    "make_backup",
    "prune_backups",
    "write_target",
]

DEFAULT_FILE_MODE = 0o644
PARTIAL_SUFFIX = ".vnpm-partial"
_STAMP_FORMAT = "%Y%m%d-%H%M%S-%f"


def fsync_dir(directory: Path) -> None:
    """Flush a directory entry change (best effort; some filesystems refuse)."""
    try:
        fd = os.open(str(directory), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _target_mode(path: Path, mode: Optional[int]) -> int:
    if mode is not None:
        return mode
    try:
        return stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return DEFAULT_FILE_MODE


def write_target(path: Path) -> Path:
    """The file a write to ``path`` really changes: the end of its symlinks, or ``path`` itself.

    A link to a file that does not exist yet leads to that new file. Raises
    OSError for links that go in a circle, and for a link into a folder that
    does not exist: that is often a drive that is not mounted.
    """
    path = Path(path)
    if not path.is_symlink():
        return path
    target = Path(os.path.realpath(path))
    if target.is_symlink():
        raise OSError(errno.ELOOP, "The symlink leads back to itself", str(path))
    if not target.parent.is_dir():
        raise FileNotFoundError(errno.ENOENT, "The symlink leads into a missing folder", str(path))
    return target


def atomic_write_bytes(
    path: Path,
    data: bytes,
    *,
    mode: Optional[int] = None,
    follow_symlinks: bool = True,
    before_replace: Optional[Callable[[], None]] = None,
) -> None:
    """Replace ``path`` with ``data`` through a unique same-directory temp file.

    ``mode`` defaults to the current file's mode, or 0644 for a new file.
    ``follow_symlinks=False`` replaces a symlink itself and leaves the file it
    leads to alone (for art: the link may point at the user's own picture).
    ``before_replace`` runs as the last thing before the rename and raises to
    stop the write. On any error the temp file is removed and the original is left unchanged.
    """
    path = write_target(path) if follow_symlinks else Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    file_mode = _target_mode(path, mode)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=PARTIAL_SUFFIX, dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, file_mode)
        if before_replace is not None:
            before_replace()
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    fsync_dir(path.parent)


def atomic_write_text(
    path: Path,
    text: str,
    *,
    encoding: str = "utf-8",
    errors: str = "strict",
    mode: Optional[int] = None,
    before_replace: Optional[Callable[[], None]] = None,
) -> None:
    atomic_write_bytes(path, text.encode(encoding, errors), mode=mode, before_replace=before_replace)


def _backup_age(name: str, stamp: str, utc: str, extra: Optional[str]) -> Tuple[datetime, int, str]:
    """Sort key of a backup, oldest first. Names without ``Z`` are from older versions and in local time."""
    made = datetime.strptime(stamp, _STAMP_FORMAT)
    made = made.replace(tzinfo=timezone.utc) if utc else made.astimezone(timezone.utc)
    return made, int(extra or 0), name


def list_backups(path: Path) -> List[Path]:
    """The ``<name>.vnpm-<stamp>.bak`` copies of ``path``, oldest first. Other names are not VNPM's."""
    path = Path(path)
    pattern = re.compile(re.escape(path.name) + r"\.vnpm-(\d{8}-\d{6}-\d{6})(Z?)(?:-(\d+))?\.bak")
    found = []
    for item in path.parent.iterdir():
        match = pattern.fullmatch(item.name)
        if match is None:
            continue
        try:
            found.append((_backup_age(item.name, *match.groups()), item))
        except (ValueError, OverflowError):
            continue  # not a date
    return [item for _age, item in sorted(found)]


def prune_backups(path: Path, keep: int, *, newest: Optional[Path] = None) -> None:
    """Delete all but the newest ``keep`` backups of ``path``.

    ``newest`` is the backup just made. It stays whatever the clock says, for
    example after the clock was set back.
    """
    if keep <= 0:
        return
    olds = [item for item in list_backups(path) if item != newest]
    if newest is not None:
        keep -= 1
    for old in olds[: max(0, len(olds) - keep)]:
        try:
            old.unlink()
        except OSError:
            pass


def make_backup(path: Path) -> Optional[Path]:
    """Copy ``path`` to ``<name>.vnpm-<UTC stamp>.bak`` beside it. Deletes no older backup.

    Returns the backup path, or None when ``path`` is not a file. Raises
    OSError when the copy fails, and leaves no partial copy then.
    """
    path = Path(path)
    if not path.is_file():
        return None
    stamp = datetime.now(timezone.utc).strftime(_STAMP_FORMAT) + "Z"
    backup = path.with_name(f"{path.name}.vnpm-{stamp}.bak")
    extra = 1
    while backup.exists():
        backup = path.with_name(f"{path.name}.vnpm-{stamp}-{extra}.bak")
        extra += 1
    try:
        shutil.copy2(path, backup)
    except BaseException:
        try:
            backup.unlink()
        except OSError:
            pass
        raise
    return backup


def bounded_backup(path: Path, *, keep: int) -> Optional[Path]:
    """``make_backup``, then keep only the newest ``keep`` backups (the new one always stays)."""
    backup = make_backup(path)
    if backup is not None:
        prune_backups(path, keep, newest=backup)
    return backup
