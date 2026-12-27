"""An exclusive lock between Furokuya processes that is not waited for without end."""

from __future__ import annotations

import errno
import fcntl
import logging
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

__all__ = ["file_lock"]

logger = logging.getLogger(__name__)

_RETRY_SECONDS = 0.05


@contextmanager
def file_lock(path: Path, seconds: float) -> Iterator[bool]:
    """Lock ``path``, a file that is created or a folder. Yields False when someone else held it for ``seconds``.

    Yields True where locks do not work: there is nothing to wait for. A second
    lock on the same path waits for the first one also within a process.
    """
    fd = _open(path)
    try:
        yield fd is None or _lock(fd, path, seconds)
    finally:
        if fd is not None:
            os.close(fd)  # this also ends the lock


def _open(path: Path) -> Optional[int]:
    try:
        if path.is_dir():
            return os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        return os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    except OSError as exc:
        logger.debug("No file lock for %s: %s", path, exc)
        return None


def _lock(fd: int, path: Path, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError as exc:
            if exc.errno not in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EINTR):
                logger.debug("No file lock for %s: %s", path, exc)
                return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(_RETRY_SECONDS)
