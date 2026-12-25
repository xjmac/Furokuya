"""Exclusive per-install lock shared by the desktop window and the daemon."""

import hashlib
import logging
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Optional

import fcntl

from .utils import ensure_private_cache_dir

logger = logging.getLogger(__name__)

LOCK_DIR = Path.home() / ".cache" / "vnpatchmanager" / "locks"


# How often a lock file that was deleted meanwhile is made again.
_MAX_REOPENS = 20


class InstallLockTimeout(TimeoutError):
    """Another holder kept the install lock past the caller's time limit."""


class InstallLockCancelled(Exception):
    """The caller gave up while waiting for the install lock."""


def _acquire(
    fd: int,
    deadline: Optional[float],
    on_wait: Optional[Callable[[], None]],
    should_cancel: Optional[Callable[[], bool]],
    poll_interval: float,
) -> None:
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return
    except BlockingIOError:
        pass
    if on_wait is not None:
        on_wait()
    if deadline is None and should_cancel is None:
        fcntl.flock(fd, fcntl.LOCK_EX)
        return
    while True:
        if should_cancel is not None and should_cancel():
            raise InstallLockCancelled("gave up waiting for the install lock")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            pass
        wait = poll_interval
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise InstallLockTimeout("install lock still held after the time limit")
            wait = min(wait, remaining)
        time.sleep(wait)


def _names_this_file(lock_path: Path, fd: int) -> bool:
    try:
        return os.path.samestat(os.fstat(fd), os.stat(lock_path))
    except OSError:
        return False


def _locked_file(
    lock_path: Path,
    timeout: Optional[float],
    on_wait: Optional[Callable[[], None]],
    should_cancel: Optional[Callable[[], bool]],
    poll_interval: float,
) -> int:
    """Open and lock ``lock_path``; returns the file descriptor.

    Something may delete the file (a cache cleaner, an uninstall) while it is
    waited for. The next one to come would make a new file and lock that, so the
    lock counts only while the path still names the file that was locked.
    """
    deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
    said_waiting = False

    def waiting() -> None:
        nonlocal said_waiting
        if on_wait is not None and not said_waiting:
            said_waiting = True
            on_wait()

    for attempt in range(_MAX_REOPENS + 1):
        ensure_private_cache_dir(lock_path.parent.parent)
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        except FileNotFoundError:
            continue  # the folder went as well
        try:
            os.fchmod(fd, 0o600)
            _acquire(fd, deadline, waiting, should_cancel, poll_interval)
            if _names_this_file(lock_path, fd):
                return fd
            if attempt == _MAX_REOPENS:
                # A drive that gives a file a new number each time. There is nothing better to compare.
                logger.warning("Cannot tell whether the lock file %s was replaced", lock_path.name)
                return fd
        except BaseException:
            os.close(fd)
            raise
        os.close(fd)
    raise OSError(f"The lock file {lock_path.name} is deleted again and again")


@contextmanager
def install_lock(
    install_path: Path,
    timeout: Optional[float] = None,
    on_wait: Optional[Callable[[], None]] = None,
    should_cancel: Optional[Callable[[], bool]] = None,
    poll_interval: float = 0.1,
):
    """Exclusive fcntl.flock on ~/.cache/vnpatchmanager/locks/<sha256>.lock.

    The hash is of Path(install_path).resolve(). Linux only, which is the
    supported platform.

    With no ``timeout`` and no ``should_cancel`` the caller blocks until the
    holder exits. Otherwise the lock is polled without blocking:
    ``InstallLockTimeout`` after ``timeout`` seconds, ``InstallLockCancelled``
    as soon as ``should_cancel()`` is true. ``on_wait`` runs once when the lock
    is busy at the first try, so the caller can say it is waiting.
    """
    # A file name that is not valid UTF-8 is hashed by its bytes.
    digest = hashlib.sha256(os.fsencode(Path(install_path).resolve())).hexdigest()
    fd = _locked_file(LOCK_DIR / f"{digest}.lock", timeout, on_wait, should_cancel, poll_interval)
    try:
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
