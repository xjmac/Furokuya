"""A share that freezes, or drops the connection, ends the scan soon and once."""

import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from tests.test_smb_stall import SERVER, clock, connect, pool  # noqa: F401  (clock and pool are fixtures)
from vnpatchmanager import patch_repository
from vnpatchmanager.patch_repository import PatchRepository

SECRET = "-".join(["sample", "share", "credential"])
CONFIG = {"mode": "smb", "smb_server": SERVER, "smb_share": "VNShare", "smb_username": "vnuser", "smb_password": SECRET}
LIMIT = 0.2
FOLDERS = {f"Folder {number}" for number in range(5)}


@pytest.fixture
def repo(pool, monkeypatch):  # noqa: F811
    monkeypatch.setattr(patch_repository, "_smb_in_use", 0)
    monkeypatch.setattr(patch_repository, "SMB_SCAN_STALL_TIMEOUT", LIMIT)
    # A scan must not take the longer limit of a copy.
    monkeypatch.setattr(patch_repository, "SMB_STALL_TIMEOUT", 30)
    return PatchRepository(SimpleNamespace(config=dict(CONFIG)))


class Share:
    """Lists some folders, and does ``act`` when one of them is opened."""

    def __init__(self, act=lambda: None):
        self.act = act
        self.cut = threading.Event()
        self.opened: list = []

    def listdir(self, path):
        name = path.rpartition("\\")[2]
        if name in FOLDERS:
            self.opened.append(name)
            self.act()
            return []
        return sorted(FOLDERS)

    def scan(self, repo):
        with patch("smbclient.register_session"), patch("smbclient.reset_connection_cache"), \
                patch("smbclient.listdir", side_effect=self.listdir), \
                patch("smbclient.stat", return_value=SimpleNamespace(st_mode=0o040755)):
            started = time.monotonic()
            repo.refresh_patches()
            return time.monotonic() - started

    def freeze(self, clock):  # noqa: F811
        clock.pass_limit(LIMIT)
        if not self.cut.wait(20):
            self.cut.set()  # the scan did not give up: fail without the same wait for every folder


def test_a_frozen_share_is_asked_once(repo, pool, clock):  # noqa: F811
    share = Share()
    share.act = lambda: share.freeze(clock)
    closed = connect(pool, share)
    pool[f"{SERVER}:445"].transport = SimpleNamespace(connected=True)
    started = clock.now
    assert share.scan(repo) < 5
    assert clock.now - started > LIMIT
    assert share.opened == ["Folder 0"]
    assert closed == [False]
    assert repo.scan_status.reason == "server_not_answering" and "0.2 seconds" in repo.scan_status.message
    assert repo.smb_offline is True
    share.scan(repo)  # not again so soon
    assert share.opened == ["Folder 0"]


def test_a_long_scan_is_no_frozen_one(repo, pool, clock):  # noqa: F811
    share = Share(act=lambda: clock.advance(0.08))
    started = clock.now
    share.scan(repo)
    assert clock.now - started > 0.3
    assert repo.scan_status.state == "complete" and len(share.opened) == len(FOLDERS)


def test_a_frozen_scan_leaves_the_connection_to_a_copy(repo, pool, clock, monkeypatch):  # noqa: F811
    share = Share()
    share.act = lambda: share.freeze(clock)
    closed = connect(pool, share)
    pool[f"{SERVER}:445"].transport = SimpleNamespace(connected=True)
    monkeypatch.setattr(patch_repository, "_smb_in_use", 1)
    started = clock.now
    assert share.scan(repo) < 5
    assert clock.now - started > LIMIT
    assert closed == [] and repo.scan_status.failed
    share.cut.set()


@pytest.mark.parametrize("how", ["closed", "replaced"])
def test_a_lost_connection_ends_the_scan(repo, pool, how):  # noqa: F811
    share = Share()
    connect(pool, share)
    connection = pool[f"{SERVER}:445"]
    connection.transport = SimpleNamespace(connected=True)

    def lose():
        if how == "closed":
            connection.transport.connected = False
        else:
            pool[f"{SERVER}:445"] = SimpleNamespace(transport=SimpleNamespace(connected=True), disconnect=print)

    share.act = lose
    share.scan(repo)
    assert share.opened == ["Folder 0"]
    assert repo.scan_status.reason == "connection_lost"


def test_a_login_that_is_not_answered_ends_the_scan(repo, pool, clock):  # noqa: F811
    share = Share()
    connect(pool, share)
    with patch("smbclient.register_session", side_effect=lambda *_a, **_k: share.freeze(clock)):
        started, asked = time.monotonic(), clock.now
        repo.refresh_patches()
    assert time.monotonic() - started < 5 and clock.now - asked > LIMIT
    assert repo.scan_status.reason == "server_not_answering"
