"""The lock of one game: a lock file that is deleted while others wait for it, unusual names, links."""

import hashlib
import os
import shutil
import threading
import time
from pathlib import Path

import pytest

from vnpatchmanager import install_lock as module
from vnpatchmanager.install_lock import InstallLockCancelled, InstallLockTimeout, install_lock


class _Holder:
    """Holds the lock in a thread until told to let go. Each open file has a lock of its own."""

    def __init__(self, install: Path, **kwargs):
        self.inside, self.release = threading.Event(), threading.Event()
        self._thread = threading.Thread(target=self._run, args=(install, kwargs), daemon=True)
        self._thread.start()

    def _run(self, install, kwargs):
        with install_lock(install, **kwargs):
            self.inside.set()
            self.release.wait(10)

    def stop(self):
        self.release.set()
        self._thread.join(10)


@pytest.fixture
def holders(tmp_path):
    started = []

    def start(**kwargs):
        started.append(_Holder(tmp_path / "Sample VN", **kwargs))
        return started[-1]

    yield start
    for holder in started:
        holder.stop()


def _lock_file() -> Path:
    (path,) = module.LOCK_DIR.glob("*.lock")
    return path


@pytest.mark.parametrize("kwargs", [{}, {"timeout": 10}, {"should_cancel": lambda: False}])
@pytest.mark.parametrize("what", ["file", "folder"])
def test_the_lock_of_a_deleted_file_does_not_count(tmp_path, holders, kwargs, what):
    first = holders()
    assert first.inside.wait(5)
    waits = threading.Event()
    waiting = holders(on_wait=waits.set, poll_interval=0.01, **kwargs)
    assert waits.wait(5)
    if what == "file":
        _lock_file().unlink()
    else:
        shutil.rmtree(module.LOCK_DIR.parent)
    newcomer = holders()  # finds no file and makes a new one: this is the lock from now on
    assert newcomer.inside.wait(5)
    first.release.set()
    assert not waiting.inside.wait(0.3)
    newcomer.release.set()
    assert waiting.inside.wait(5)


def test_the_time_limit_and_the_cancel_hold_after_a_retry(tmp_path, holders):
    first = holders()
    assert first.inside.wait(5)
    newcomers, waits = [], []

    def replaced():
        waits.append(1)
        _lock_file().unlink()
        newcomers.append(holders())
        assert newcomers[-1].inside.wait(5)
        first.stop()

    start = time.monotonic()
    with pytest.raises(InstallLockTimeout):
        with install_lock(tmp_path / "Sample VN", timeout=0.4, on_wait=replaced, poll_interval=0.01):
            pytest.fail("two holders")
    assert 0.3 < time.monotonic() - start < 3
    assert waits == [1]
    with pytest.raises(InstallLockCancelled):
        with install_lock(tmp_path / "Sample VN", timeout=5, should_cancel=lambda: True):
            pytest.fail("two holders")


def test_a_name_that_is_not_utf8_can_be_locked(tmp_path):
    folder = Path(os.fsdecode(os.fsencode(tmp_path) + b"/Spiel \xff"))
    with install_lock(folder):
        with pytest.raises(InstallLockTimeout):
            with install_lock(folder, timeout=0):
                pytest.fail("two holders")


def test_the_lock_file_keeps_its_name(tmp_path):
    """The daemon and the window of an update may run side by side for a while."""
    folder = tmp_path / "サンプル VN"
    with install_lock(folder):
        assert _lock_file().name == hashlib.sha256(str(folder.resolve()).encode()).hexdigest() + ".lock"


def test_both_ways_to_a_linked_game_are_one_lock(tmp_path):
    real = tmp_path / "drive" / "Sample VN"
    real.mkdir(parents=True)
    link = tmp_path / "Sample VN"
    link.symlink_to(real)
    with install_lock(link):
        with pytest.raises(InstallLockTimeout):
            with install_lock(real, timeout=0):
                pytest.fail("two holders")


def test_a_drive_that_renumbers_files_does_not_block_vnpm(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(module, "_names_this_file", lambda *_a: False)
    with install_lock(tmp_path / "Sample VN", timeout=1):
        assert "Cannot tell whether the lock file" in caplog.text
