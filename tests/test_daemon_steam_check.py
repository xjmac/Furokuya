"""The daemon applies waiting Steam changes on its own, once Steam is closed, and still stops at once."""

import logging
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from furokuya import ipc_service, steam_guard
from furokuya.ipc_service import IPCServer, FurokuyaClient, FurokuyaService

CLEAR = {"kind": "clear_luna", "wrapper_path": "/w/luna-launch"}


def _wait_for(predicate, timeout=30.0):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.01)
    return predicate()


@pytest.fixture
def daemon(furokuya_isolation, tmp_path, monkeypatch):
    """A server whose service records each run. ``state`` decides what Steam and the writers do."""
    state = SimpleNamespace(running=True, checks=0, runs=0, works=True, release=threading.Event())
    state.release.set()

    def is_running(**_kw):
        state.checks += 1
        return state.running

    def handler(change):
        state.runs += 1
        state.release.wait(10)
        return state.works, "" if state.works else steam_guard.STEAM_RUNNING_MESSAGE

    monkeypatch.setattr(steam_guard, "is_steam_running", is_running)
    service = MagicMock(spec=FurokuyaService)
    service.scan_games.return_value = {}
    service.apply_pending_steam_changes.side_effect = lambda log_callback=None: steam_guard.apply_pending_changes(
        handlers={kind: handler for kind in steam_guard.CHANGE_KINDS}
    )
    server = IPCServer(service=service, socket_path=tmp_path / "d.sock")
    server.steam_check_interval = 0.02
    state.server, state.client = server, FurokuyaClient(socket_path=tmp_path / "d.sock")
    yield state
    state.release.set()
    server.stop()


def test_a_change_is_applied_when_steam_closes_while_the_daemon_runs(daemon):
    daemon.server.start(background=True)
    steam_guard.queue_change(CLEAR)
    assert _wait_for(lambda: daemon.checks >= 3)
    assert daemon.runs == 0 and daemon.client.list_jobs() == []
    daemon.running = False
    assert _wait_for(lambda: steam_guard.load_pending() == [])
    assert daemon.runs == 1
    assert _wait_for(lambda: [job["status"] for job in daemon.client.list_jobs()] == ["succeeded"])


def test_nothing_is_looked_up_while_nothing_waits(daemon, monkeypatch):
    looked = []
    load = steam_guard.load_pending
    monkeypatch.setattr(steam_guard, "load_pending", lambda *args: (looked.append(1), load(*args))[1])
    daemon.server.start(background=True)
    assert _wait_for(lambda: len(looked) >= 3)
    assert daemon.checks == 0 and daemon.client.list_jobs() == []


def test_a_change_for_another_account_starts_no_job(daemon, monkeypatch):
    daemon.running = False
    steam_guard.queue_change(CLEAR)
    monkeypatch.setattr(steam_guard, "_account_status", lambda change, root: (steam_guard.WAIT, "another account"))
    daemon.server.start(background=True)
    time.sleep(0.1)
    assert daemon.client.list_jobs() == [] and daemon.runs == 0


def test_only_one_automatic_job_is_queued_at_a_time(daemon):
    daemon.running = False
    daemon.release.clear()
    steam_guard.queue_change(CLEAR)
    daemon.server.start(background=True)
    assert _wait_for(lambda: daemon.runs == 1)
    time.sleep(0.1)
    assert len(daemon.client.list_jobs()) == 1


def test_tries_that_change_nothing_do_not_push_other_jobs_out_of_the_list(daemon):
    daemon.running, daemon.works = False, False
    daemon.server.start(background=True)
    scan = daemon.client.scan_games()["job_id"]
    steam_guard.queue_change(CLEAR)
    assert _wait_for(lambda: daemon.runs >= 5)
    jobs = daemon.client.list_jobs()
    assert len(jobs) <= 2 and jobs[-1]["job_id"] == scan


def test_the_same_problem_is_logged_once(daemon, monkeypatch, caplog):
    tries = []

    def broken(*args):
        tries.append(1)
        raise steam_guard.PendingQueueError("cannot be read")

    monkeypatch.setattr(steam_guard, "load_pending", broken)
    with caplog.at_level(logging.ERROR, logger="furokuya.ipc_service"):
        daemon.server.start(background=True)
        assert _wait_for(lambda: len(tries) >= 4)
    assert len([record for record in caplog.records if "cannot be read" in record.message]) == 1


def test_stop_does_not_wait_for_the_next_look(daemon):
    daemon.server.steam_check_interval = 600.0
    daemon.server.start(background=True)
    started = time.monotonic()
    daemon.server.stop()
    assert time.monotonic() - started < 5
    assert not [thread for thread in threading.enumerate() if thread.name == "FurokuyaSteamCheck"]


def test_the_daemon_does_not_look_before_a_steam_started_at_login_can_be_seen(daemon):
    daemon.running = False
    steam_guard.queue_change(CLEAR)
    thread = threading.Thread(target=ipc_service.run_ipc_server, args=(daemon.server, 1000))
    thread.start()
    assert _wait_for(lambda: daemon.server.running)
    time.sleep(0.2)
    assert daemon.checks == 0 and daemon.runs == 0 and len(steam_guard.load_pending()) == 1
    assert daemon.server.first_steam_check_delay >= 30
    daemon.server.stop()
    thread.join(10)
    assert not thread.is_alive()
