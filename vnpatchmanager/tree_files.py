"""Work on whole folder trees that ``shutil`` does not do safely enough for a game install."""

import contextlib
import ctypes
import errno
import os
import shutil
import stat
from pathlib import Path
from typing import List

_SHOWN = 3
# What a filesystem answers that cannot flush a folder. Its files are flushed all the same.
_NO_FOLDER_FLUSH = frozenset({errno.EINVAL, errno.ENOTSUP, errno.ENOSYS, errno.EBADF})


def _sync_filesystem(folder: Path) -> None:
    """Flush the filesystem of ``folder`` in one go (``syncfs``), where the C library can.

    One call is much faster than thousands of single ones on a slow card, and
    those have nothing left to do afterwards. They still follow: before Linux 5.8
    ``syncfs`` hides write errors, and some FUSE drives ignore it.
    """
    syncfs = getattr(ctypes.CDLL(None, use_errno=True), "syncfs", None)
    if syncfs is None:
        return
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        if syncfs(fd) != 0 and ctypes.get_errno() != errno.ENOSYS:
            raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()), str(folder))
    finally:
        os.close(fd)


def flush_folder(folder: Path) -> None:
    """Make the names in ``folder`` survive a power loss. Raises ``OSError`` when the drive reports an error."""
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    except OSError as exc:
        if exc.errno not in _NO_FOLDER_FLUSH:
            raise
    finally:
        os.close(fd)


def flush_tree(tree: Path, live: Path) -> None:
    """Make everything in ``tree`` survive a power loss. Raises ``OSError`` when that fails.

    ``tree`` takes the place of ``live``. A file that is hardlinked with the one
    at the same place there was not written, so it is left out: a game of many
    thousand files with a small patch needs only a few flushes.
    """

    def fail(exc: OSError) -> None:
        raise exc

    _sync_filesystem(tree)
    for root, _dirs, files in os.walk(tree, followlinks=False, onerror=fail):
        here = Path(root)
        there = live / here.relative_to(tree)
        for name in files:
            info = os.lstat(here / name)
            if not stat.S_ISREG(info.st_mode):
                continue
            with contextlib.suppress(OSError):
                if os.path.samestat(info, os.lstat(there / name)):
                    continue
            fd = os.open(here / name, os.O_RDONLY | os.O_NOFOLLOW)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        flush_folder(here)


def copy_folder_modes(live: Path, tree: Path) -> None:
    """Give the folders of ``tree`` the permissions that the same folders have in ``live``.

    ``tree`` is about to take the place of ``live``, so its own folder always
    stays writable for the owner. A folder that only ``tree`` has keeps what it
    has. A drive without Unix permissions may refuse; that is no reason to stop.
    """
    for root, _dirs, _files in os.walk(tree, topdown=False, followlinks=False):
        there = live / Path(root).relative_to(tree)
        with contextlib.suppress(OSError):
            info = os.lstat(there)
            if not stat.S_ISDIR(info.st_mode):
                continue
            mode = stat.S_IMODE(info.st_mode) | (0o700 if there == live else 0)
            if mode != stat.S_IMODE(os.lstat(root).st_mode):
                os.chmod(root, mode)


def _make_folders_writable(folder: Path) -> None:
    """Let the owner delete what is in ``folder``. Links are not followed.

    Files keep their mode: it does not matter for deleting them, and a file can
    be hardlinked into the game that is in use.
    """
    waiting = [str(folder)]
    while waiting:
        path = waiting.pop()
        try:
            mode = stat.S_IMODE(os.lstat(path).st_mode)
            if mode & 0o700 != 0o700:
                os.chmod(path, mode | 0o700)
            with os.scandir(path) as entries:
                waiting += [entry.path for entry in entries if entry.is_dir(follow_symlinks=False)]
        except OSError:
            continue  # what cannot be deleted because of it is named in the end


def _left_in(folder: Path) -> List[str]:
    """What is still in ``folder``: files, links and folders without anything in them."""
    left: List[str] = []
    for root, dirs, files in os.walk(folder, followlinks=False):
        here = Path(root)
        names = files + [name for name in dirs if (here / name).is_symlink()]
        left += [(here / name).relative_to(folder).as_posix() for name in names]
        if not dirs and not files and here != folder:
            left.append(here.relative_to(folder).as_posix() + "/")
    return sorted(left)


def remove_tree(folder: Path) -> str:
    """Delete ``folder``, a link or a file, as far as possible. A link is not followed.

    Returns "" when it is gone, else what is left of it and why, for a message.
    """
    folder = Path(folder)
    why = ""
    try:
        if folder.is_symlink() or not folder.is_dir():
            folder.unlink(missing_ok=True)
            return ""
        _make_folders_writable(folder)
        shutil.rmtree(folder)
    except OSError as exc:
        why = exc.strerror or str(exc)
        if folder.is_dir() and not folder.is_symlink():
            with contextlib.suppress(OSError):
                shutil.rmtree(folder, ignore_errors=True)  # the rest of it
    if not os.path.lexists(folder):
        return ""
    left = _left_in(folder) or ["the folder itself"]
    more = f" and {len(left) - _SHOWN} more" if len(left) > _SHOWN else ""
    return f"{', '.join(left[:_SHOWN])}{more}" + (f": {why}" if why else "")
