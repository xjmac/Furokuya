"""Exclusive per-install lock shared by the desktop window and the daemon."""

import hashlib
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Optional

import fcntl

from .utils import ensure_private_cache_dir

LOCK_DIR = Path.home() / ".cache" / "vnpatchmanager" / "locks"


class InstallLockTimeout(TimeoutError):
    """Another holder kept the install lock past the caller's time limit."""


class InstallLockCancelled(Exception):
    """The caller gave up while waiting for the install lock."""


def _acquire(
    fd: int,
    timeout: Optional[float],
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
    if timeout is None and should_cancel is None:
        fcntl.flock(fd, fcntl.LOCK_EX)
        return
    deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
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
                raise InstallLockTimeout(f"install lock still held after {timeout} seconds")
            wait = min(wait, remaining)
        time.sleep(wait)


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
    resolved = str(Path(install_path).resolve())
    digest = hashlib.sha256(resolved.encode()).hexdigest()
    ensure_private_cache_dir(LOCK_DIR.parent)
    LOCK_DIR.mkdir(parents=True, exist_ok=True)
    lock_path = LOCK_DIR / f"{digest}.lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        os.fchmod(fd, 0o600)
        _acquire(fd, timeout, on_wait, should_cancel, poll_interval)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)
