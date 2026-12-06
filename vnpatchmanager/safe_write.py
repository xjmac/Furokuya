"""Atomic file replacement and bounded backups for files VNPM rewrites.

Every writer gets its own temp file (``mkstemp`` in the target's directory),
so two writers never share a partial file. The temp file is fsynced, given the
original file's mode (0644 for a new file), renamed over the target, and the
directory is fsynced so the rename survives a power loss.
"""

from __future__ import annotations

import os
import shutil
import stat
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Optional

__all__ = [
    "DEFAULT_FILE_MODE",
    "atomic_write_bytes",
    "atomic_write_text",
    "bounded_backup",
    "fsync_dir",
    "prune_backups",
]

DEFAULT_FILE_MODE = 0o644
PARTIAL_SUFFIX = ".vnpm-partial"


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


def atomic_write_bytes(path: Path, data: bytes, *, mode: Optional[int] = None) -> None:
    """Replace ``path`` with ``data`` through a unique same-directory temp file.

    ``mode`` defaults to the current file's mode, or 0644 for a new file.
    On any error the temp file is removed and the original is left unchanged.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    file_mode = _target_mode(path, mode)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=PARTIAL_SUFFIX, dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, file_mode)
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
    mode: Optional[int] = None,
) -> None:
    atomic_write_bytes(path, text.encode(encoding), mode=mode)


def prune_backups(path: Path, keep: int, *, backup_dir: Optional[Path] = None) -> None:
    """Delete all but the newest ``keep`` ``<name>.vnpm-*.bak`` copies of ``path``."""
    path = Path(path)
    directory = Path(backup_dir) if backup_dir is not None else path.parent
    olds = sorted(directory.glob(f"{path.name}.vnpm-*.bak"))
    if keep <= 0:
        return
    for old in olds[:-keep]:
        try:
            old.unlink()
        except OSError:
            pass


def bounded_backup(
    path: Path,
    *,
    keep: int,
    backup_dir: Optional[Path] = None,
    move: bool = False,
) -> Optional[Path]:
    """Copy (or move) ``path`` to ``<name>.vnpm-<stamp>.bak`` and keep only the newest ``keep``.

    The backup goes next to ``path`` unless ``backup_dir`` is given. Returns the
    backup path, or None when ``path`` is not a file. Raises OSError when the
    copy fails, so the caller can skip its write.
    """
    path = Path(path)
    if not path.is_file():
        return None
    directory = Path(backup_dir) if backup_dir is not None else path.parent
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backup = directory / f"{path.name}.vnpm-{stamp}.bak"
    extra = 1
    while backup.exists():
        backup = directory / f"{path.name}.vnpm-{stamp}-{extra}.bak"
        extra += 1
    if move:
        shutil.move(str(path), str(backup))
    else:
        shutil.copy2(path, backup)
    prune_backups(path, keep, backup_dir=directory)
    return backup
