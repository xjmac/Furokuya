"""A share that stops answering ends the job after a while, however long the copy as a whole may take."""

import shutil
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from tests._clock import Clock
from tests._games import make_game, snapshot
from tests.test_apply_source_staging import _FakeShare, _smb_apply
from vnpatchmanager import patch_repository
from vnpatchmanager.exceptions import NetworkError

SERVER = "nas.example"
LIMIT = 0.3


class SleepyShare(_FakeShare):
    """Hands out every file in pieces and falls asleep in the middle of ``asleep_at``.

    ``pause`` is the time on ``clock`` after each piece.
    """

    clock: Clock

    def __init__(self, root: Path, asleep_at: str = "", pause: float = 0.0) -> None:
        super().__init__(root)
        self.asleep_at = asleep_at
        self.pause = pause
        self.cut = threading.Event()

    def answer(self, name: str) -> None:
        if name == self.asleep_at:
            self.clock.pass_limit(LIMIT)
            self.cut.wait(20)
            raise OSError("the connection was cut")

    def stat(self, unc, *args, **kwargs):
        self.answer("stat")
        return super().stat(unc)

    def copyfile(self, src, dst, *args, **kwargs):
        self.copied.append(src)
        with open(self.local(src), "rb") as source, open(dst, "wb", buffering=0) as target:
            while piece := source.read(4):
                target.write(piece)
                self.answer(self.local(src).name)
                if self.pause:
                    self.clock.advance(self.pause)

    def copytree(self, src, dst, *args, copy_function=None, **kwargs):
        assert copy_function is not None
        self.listed.append(src)
        self.answer("listing")
        Path(dst).mkdir()
        for item in sorted(self.local(src).iterdir()):
            copy_function(f"{src}\\{item.name}", f"{dst}/{item.name}")


@pytest.fixture
def clock(monkeypatch):
    """The time limits of a share count on this clock."""
    clock = Clock()
    monkeypatch.setattr(patch_repository, "time", clock)
    monkeypatch.setattr(SleepyShare, "clock", clock, raising=False)
    return clock


@pytest.fixture
def pool(monkeypatch, clock):
    """The connections smbclient keeps, and what VNPM remembers about the server."""
    connections: dict = {}
    monkeypatch.setattr("smbclient._pool._SMB_CONNECTIONS", connections)
    monkeypatch.setattr(patch_repository, "SMB_STALL_TIMEOUT", LIMIT)
    for name, empty in (("_smb_failed", set()), ("_smb_last_used", {})):
        monkeypatch.setattr(patch_repository, name, empty)
    return connections


def connect(pool: dict, share: SleepyShare) -> list:
    closed: list = []

    def disconnect(close=True, timeout=None):
        closed.append(close)
        share.cut.set()

    pool[f"{SERVER}:445"] = SimpleNamespace(disconnect=disconnect)
    return closed


def share_with(tmp_path: Path, **options) -> SleepyShare:
    root = tmp_path / "share"
    (root / "data").mkdir(parents=True)
    for name in ("a.bin", "b.bin", "c.bin"):
        (root / "data" / name).write_bytes(name.encode() * 4)
    return SleepyShare(root, **options)


def copy(tmp_path: Path, share: SleepyShare, game: Path, source: str) -> bool:
    action = {"type": "copy_file", "source": source, "destination": "{game_dir}/new/"}
    with patch("smbclient.shutil.copy2", side_effect=share.copyfile):
        return _smb_apply(tmp_path, share, game, [action])


@pytest.mark.parametrize("source, asleep_at", [
    ("data/b.bin", "b.bin"), ("data", "b.bin"), ("data", "listing"), (".", "b.bin"), ("data", "stat"),
])
def test_a_share_that_falls_asleep_ends_the_job(tmp_path, pool, clock, source, asleep_at):
    game = make_game(tmp_path)
    before = snapshot(game)
    share = share_with(tmp_path, asleep_at=asleep_at)
    closed = connect(pool, share)
    started, asleep = time.monotonic(), clock.now
    with pytest.raises(NetworkError, match="The SMB share did not answer for 0.3 seconds"):
        copy(tmp_path, share, game, source)
    assert clock.now - asleep > LIMIT
    assert time.monotonic() - started < 5
    assert closed == [False]  # cut, without waiting for a goodbye
    assert pool == {}
    assert SERVER in patch_repository._smb_failed  # so the next session starts on a fresh connection
    assert snapshot(game) == before
    assert not any(name.endswith("c.bin") for name in share.copied)


def test_a_slow_copy_may_take_longer_than_the_limit(tmp_path, pool, clock):
    game = make_game(tmp_path)
    share = share_with(tmp_path, pause=0.06)
    connect(pool, share)
    started = clock.now
    assert copy(tmp_path, share, game, "data") is True
    assert clock.now - started > LIMIT * 2
    assert {p.name: p.read_bytes() for p in (game / "new").iterdir()} == {
        p.name: p.read_bytes() for p in (share.local_root / "data").iterdir()
    }


def test_a_login_that_is_not_answered_ends(pool, clock):
    share = SimpleNamespace(cut=threading.Event())
    connect(pool, share)
    started = clock.now

    def no_answer(*_args, **_options):
        clock.pass_limit(LIMIT)
        share.cut.wait(20)

    with patch("smbclient.register_session", side_effect=no_answer):
        with pytest.raises(NetworkError):
            patch_repository.register_smb_session({"smb_server": SERVER})
    assert clock.now - started > LIMIT


def test_the_reset_of_a_dead_connection_does_not_wait_for_the_server(pool):
    share = SimpleNamespace(cut=threading.Event())
    closed = connect(pool, share)
    patch_repository.mark_smb_session_failed(SERVER)
    order: list = []
    with patch("smbclient.register_session", side_effect=lambda *_a, **_k: order.append("login")), \
         patch("smbclient.reset_connection_cache", side_effect=lambda **_k: order.append(("reset", list(closed)))):
        patch_repository.register_smb_session({"smb_server": SERVER})
    assert order == [("reset", [False]), "login"]
    assert SERVER not in patch_repository._smb_failed


def test_errors_of_the_share_are_passed_on(pool):
    with pytest.raises(FileNotFoundError):
        patch_repository.call_smb(SERVER, shutil.copyfile, "/nonexistent/a", "/nonexistent/b")
    assert patch_repository.call_smb(SERVER, lambda: 7) == 7
