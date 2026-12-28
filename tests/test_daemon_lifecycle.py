"""Daemon stop, SIGTERM, job time limits, cancel, lock waits and socket limits.

Every socket, lock and install folder lives under tmp_path.
"""

import json
import os
import signal
import socket
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from furokuya import ipc_service
from furokuya.install_lock import InstallLockCancelled, InstallLockTimeout, install_lock
from furokuya.ipc_service import (
    DaemonAlreadyRunningError,
    IPCServer,
    FurokuyaClient,
    FurokuyaService,
    run_ipc_server,
)


def _wait_for(predicate, timeout=30.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def _server(tmp_path, service, name="d.sock", start=True):
    sock = tmp_path / name
    server = IPCServer(service=service, socket_path=sock)
    if start:
        server.start(background=True)
        assert _wait_for(sock.exists, 2)
    return server, FurokuyaClient(socket_path=sock)


def test_the_socket_file_appears_once_it_answers(tmp_path, monkeypatch):
    """A client that waited for the file was refused now and then, when it came between bind and listen."""
    path = tmp_path / "d.sock"
    seen = []

    class Slow(socket.socket):
        def listen(self, *args):
            seen.append(path.exists())
            super().listen(*args)

    monkeypatch.setattr(ipc_service.socket, "socket", Slow)
    service = MagicMock(spec=FurokuyaService)
    service.get_status.return_value = {"status": "ok"}
    server, client = _server(tmp_path, service)
    try:
        assert seen == [False]
        assert path.stat().st_mode & 0o777 == 0o600
        assert client.get_status()["status"] == "ok"
        assert sorted(entry.name for entry in tmp_path.iterdir()) == ["d.sock", "d.sock.lock"]
    finally:
        server.stop()
    assert not path.exists()


def _blocking_service():
    """Spec'd service whose first apply_patch blocks until ``release`` is set."""
    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    calls = []

    def slow_apply(app_id, log_callback=None):
        calls.append(str(app_id))
        if len(calls) == 1:
            entered.set()
            release.wait(10)
            finished.set()
        return {"success": True}

    service = MagicMock(spec=FurokuyaService)
    service.apply_patch.side_effect = slow_apply
    service.scan_games.return_value = {}
    return service, entered, release, finished, calls


def test_stop_rpc_waits_for_running_job_and_cancels_queued(tmp_path):
    service, entered, release, finished, calls = _blocking_service()
    server, client = _server(tmp_path, service)
    try:
        running = client.apply_patch("900001")
        queued = client.apply_patch("900002")
        assert entered.wait(5)

        assert client.call("stop") == {"status": "stopping"}
        # Queued work is cancelled at once; the socket stays up so the
        # client can still see the running job finish.
        assert _wait_for(lambda: client.get_job(queued["job_id"])["status"] == "cancelled")
        assert client.get_job(running["job_id"])["status"] == "running"
        with pytest.raises(RuntimeError, match="server is stopping"):
            client.apply_patch("900001")
        time.sleep(0.2)
        assert server.socket_path.exists()
        assert not finished.is_set()

        release.set()
        assert _wait_for(lambda: not server.socket_path.exists())
    finally:
        release.set()
        server.stop()

    assert finished.is_set()
    with server._jobs_lock:
        assert server._jobs[running["job_id"]]["status"] == "succeeded"
        assert server._jobs[queued["job_id"]]["status"] == "cancelled"
    assert calls == ["900001"]


def test_direct_stop_blocks_until_the_running_job_returns(tmp_path):
    service, entered, release, finished, _calls = _blocking_service()
    server, client = _server(tmp_path, service)
    try:
        client.apply_patch("900001")
        assert entered.wait(5)
        stopper = threading.Thread(target=server.stop)
        stopper.start()
        time.sleep(0.3)
        assert stopper.is_alive()
        assert not finished.is_set()
        release.set()
        stopper.join(5)
        assert not stopper.is_alive()
        assert finished.is_set()
        assert not server.socket_path.exists()
    finally:
        release.set()
        server.stop()


def test_sigterm_finishes_the_running_job_before_returning(tmp_path):
    """run_ipc_server handles SIGTERM like stop: drain, then return."""
    service, entered, release, finished, calls = _blocking_service()
    sock = tmp_path / "term.sock"
    server = IPCServer(service=service, socket_path=sock)
    client = FurokuyaClient(socket_path=sock)
    seen = {}
    fallback_hits = []

    def fallback(signum, _frame):
        fallback_hits.append(signum)

    previous = signal.signal(signal.SIGTERM, fallback)

    def drive():
        try:
            if not _wait_for(sock.exists, 5):
                return
            seen["running"] = client.apply_patch("900001")
            seen["queued"] = client.apply_patch("900002")
            if not entered.wait(5):
                return
            os.kill(os.getpid(), signal.SIGTERM)
            seen["queued_after"] = _wait_for(
                lambda: client.get_job(seen["queued"]["job_id"])["status"] == "cancelled"
            )
            seen["still_running"] = client.get_job(seen["running"]["job_id"])["status"]
            release.set()
        finally:
            release.set()
            # Safety net: never leave the main thread inside the accept loop.
            if not _wait_for(lambda: not sock.exists(), 10):
                server.stop()

    driver = threading.Thread(target=drive, daemon=True)
    driver.start()
    try:
        code = run_ipc_server(server=server)
        driver.join(10)
        assert signal.getsignal(signal.SIGTERM) is fallback
    finally:
        signal.signal(signal.SIGTERM, previous)

    assert code == 0
    assert fallback_hits == []
    assert finished.is_set()
    assert seen["queued_after"] is True
    assert seen["still_running"] == "running"
    with server._jobs_lock:
        assert server._jobs[seen["running"]["job_id"]]["status"] == "succeeded"
        assert server._jobs[seen["queued"]["job_id"]]["status"] == "cancelled"
    assert calls == ["900001"]
    assert not sock.exists()


def test_cancel_job_removes_queued_work_and_flags_running_work(tmp_path):
    service, entered, release, _finished, calls = _blocking_service()
    server, client = _server(tmp_path, service)
    try:
        running = client.apply_patch("900001")
        queued = client.apply_patch("900002")
        assert entered.wait(5)

        assert client.cancel_job(queued["job_id"]) == {"job_id": queued["job_id"], "status": "cancelled"}
        flagged = client.cancel_job(running["job_id"])
        assert flagged == {"job_id": running["job_id"], "status": "running", "cancel_requested": True}
        assert client.cancel_job("missing-id") == {"job_id": "missing-id", "status": "missing"}

        release.set()
        done = client.wait_job(running["job_id"], timeout=5)
        assert done["status"] == "succeeded"
        assert client.wait_job(queued["job_id"], timeout=5)["status"] == "cancelled"
        assert calls == ["900001"]
    finally:
        release.set()
        server.stop()


def test_no_job_starts_while_a_timed_out_job_still_runs(tmp_path):
    """A timed-out thread cannot be killed: other jobs, for any game, end as
    install_busy and never reach the service until that thread has finished."""
    service, entered, release, finished, calls = _blocking_service()
    service.get_status.side_effect = lambda: {"status": "running"}
    server, client = _server(tmp_path, service, start=False)
    server.job_timeouts["apply_patch"] = 0.3
    server.start(background=True)
    assert _wait_for(server.socket_path.exists, 2)
    try:
        stuck = client.apply_patch("900001")
        assert entered.wait(5)
        other = client.apply_patch("900002")
        done = client.wait_job(other["job_id"], timeout=5)
        timed_out = client.get_job(stuck["job_id"])
        assert timed_out["status"] == "failed"
        assert "timed out" in timed_out["error"]
        # The other game's job was refused as busy; the service never saw it.
        assert done["result"]["success"] is False
        assert done["result"]["error_code"] == "install_busy"
        assert calls == ["900001"]
        assert client.get_status()["busy"] is True

        # Once the stuck thread has really finished, work starts again.
        release.set()
        assert finished.wait(5)
        assert _wait_for(lambda: "busy" not in client.get_status())
        again = client.wait_job(client.apply_patch("900003")["job_id"], timeout=5)
        assert again["result"] == {"success": True}
        assert calls == ["900001", "900003"]
    finally:
        release.set()
        server.stop()

    # The late finish does not turn the timed-out job into a success.
    with server._jobs_lock:
        late = server._jobs[stuck["job_id"]]
        assert late["status"] == "failed"
        assert any("time limit" in line for line in late["logs"])


def test_stop_does_not_wait_forever_for_a_timed_out_job(tmp_path):
    service, entered, release, _finished, _calls = _blocking_service()
    server, client = _server(tmp_path, service, start=False)
    server.job_timeouts["apply_patch"] = 0.2
    server.stop_grace = 0.2
    server.start(background=True)
    assert _wait_for(server.socket_path.exists, 2)
    try:
        client.apply_patch("900001")
        assert entered.wait(5)
        started = time.monotonic()
        server.stop()
        assert time.monotonic() - started < 3
        assert not server.socket_path.exists()
    finally:
        release.set()


def test_install_lock_wait_is_bounded_and_reported(tmp_path):
    install = tmp_path / "Sample VN"
    install.mkdir()
    holding = threading.Event()
    release = threading.Event()

    def hold():
        with install_lock(install):
            holding.set()
            release.wait(5)

    holder = threading.Thread(target=hold)
    holder.start()
    try:
        assert holding.wait(5)
        waits = []
        started = time.monotonic()
        with pytest.raises(InstallLockTimeout):
            with install_lock(install, timeout=0.3, on_wait=lambda: waits.append(1)):
                pytest.fail("lock taken while another holder has it")
        assert time.monotonic() - started < 3
        assert waits == [1]

        with pytest.raises(InstallLockCancelled):
            with install_lock(install, timeout=30, should_cancel=lambda: True):
                pytest.fail("lock taken while another holder has it")
    finally:
        release.set()
        holder.join(5)

    with install_lock(install, timeout=0.3):
        pass


def test_daemon_job_waiting_for_the_lock_logs_and_can_be_cancelled(tmp_path, monkeypatch):
    install = tmp_path / "Sample VN"
    install.mkdir()
    real = FurokuyaService()
    monkeypatch.setattr(ipc_service, "_LOCK_WAIT_SECONDS", 30.0)
    engine_calls = []

    def apply(app_id, log_callback=None):
        return real._run_mutation(str(install), log_callback, lambda _log: engine_calls.append(app_id) or True)

    service = MagicMock(spec=FurokuyaService)
    service.apply_patch.side_effect = apply
    holding = threading.Event()
    release = threading.Event()

    def hold():
        with install_lock(install):
            holding.set()
            release.wait(10)

    holder = threading.Thread(target=hold)
    holder.start()
    server, client = _server(tmp_path, service)
    try:
        assert holding.wait(5)
        job = client.apply_patch("900001")
        assert _wait_for(lambda: any("Waiting" in line for line in client.get_job(job["job_id"])["logs"]))
        assert client.cancel_job(job["job_id"])["cancel_requested"] is True
        done = client.wait_job(job["job_id"], timeout=5)
        assert done["status"] == "cancelled"
        assert done["result"]["error_code"] == "cancelled"
        assert engine_calls == []
    finally:
        release.set()
        holder.join(5)
        server.stop()


def test_service_mutation_gives_up_on_a_held_lock(tmp_path, monkeypatch):
    install = tmp_path / "Sample VN"
    install.mkdir()
    service = FurokuyaService()
    monkeypatch.setattr(ipc_service, "_LOCK_WAIT_SECONDS", 0.3)
    holding = threading.Event()
    release = threading.Event()

    def hold():
        with install_lock(install):
            holding.set()
            release.wait(10)

    holder = threading.Thread(target=hold)
    holder.start()
    try:
        assert holding.wait(5)
        result = service._run_mutation(str(install), None, lambda _log: pytest.fail("engine ran without the lock"))
    finally:
        release.set()
        holder.join(5)
    assert result["success"] is False
    assert result["error_code"] == "install_busy"
    assert any("Waiting" in line for line in result["logs"])


def test_second_daemon_refuses_to_take_the_socket(tmp_path):
    service = MagicMock(spec=FurokuyaService)
    service.get_status.return_value = {"status": "running"}
    first, client = _server(tmp_path, service)
    try:
        second = IPCServer(service=MagicMock(spec=FurokuyaService), socket_path=first.socket_path)
        with pytest.raises(DaemonAlreadyRunningError):
            second.start(background=True)
        second.stop()
        assert first.socket_path.exists()
        assert client.get_status() == {"status": "running"}
    finally:
        first.stop()


def test_a_stale_socket_file_is_replaced(tmp_path):
    sock = tmp_path / "stale.sock"
    dead = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    dead.bind(str(sock))
    dead.close()
    assert sock.exists()
    service = MagicMock(spec=FurokuyaService)
    service.get_status.return_value = {"status": "running"}
    server = IPCServer(service=service, socket_path=sock)
    server.start(background=True)
    try:
        assert FurokuyaClient(socket_path=sock).get_status() == {"status": "running"}
    finally:
        server.stop()


def _raw_exchange(path: Path, payload: bytes, timeout: float = 5.0) -> bytes:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        sock.connect(str(path))
        try:
            sock.sendall(payload)
        except OSError:
            pass
        data = b""
        while True:
            try:
                chunk = sock.recv(4096)
            except OSError:
                break
            if not chunk:
                break
            data += chunk
        return data


def test_oversized_and_malformed_requests_get_errors(tmp_path):
    service = MagicMock(spec=FurokuyaService)
    service.get_status.return_value = {"status": "running"}
    server, client = _server(tmp_path, service, start=False)
    server.max_request_bytes = 4096
    server.start(background=True)
    assert _wait_for(server.socket_path.exists, 2)
    try:
        reply = _raw_exchange(server.socket_path, b"x" * 20000)
        response = json.loads(reply.split(b"\n", 1)[0])
        assert response["error"]["code"] == -32600
        assert "too large" in response["error"]["message"]

        reply = _raw_exchange(server.socket_path, b"[1, 2]\n{not json\n")
        lines = [json.loads(line) for line in reply.splitlines() if line.strip()]
        assert lines[0]["error"]["code"] == -32600
        assert lines[1]["error"]["code"] == -32700

        assert client.get_status() == {"status": "running"}
    finally:
        server.stop()


def test_idle_clients_are_dropped_and_connections_are_capped(tmp_path):
    service = MagicMock(spec=FurokuyaService)
    service.get_status.return_value = {"status": "running"}
    server, client = _server(tmp_path, service, start=False)
    server.client_idle_timeout = 0.3
    server.max_clients = 2
    server.start(background=True)
    assert _wait_for(server.socket_path.exists, 2)
    held = []
    try:
        for _ in range(2):
            idle = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            idle.settimeout(5)
            idle.connect(str(server.socket_path))
            held.append(idle)
        time.sleep(0.05)
        assert _wait_for(lambda: server._client_count == 2)  # both were taken, however slow this computer is
        with pytest.raises(RuntimeError, match="too many"):
            client.get_status()

        # Idle connections are closed by the server, which frees the slots.
        for idle in held:
            assert idle.recv(4096) == b""
        assert _wait_for(lambda: _status_ok(client))
    finally:
        for idle in held:
            idle.close()
        server.stop()


def _status_ok(client):
    try:
        return client.get_status() == {"status": "running"}
    except RuntimeError:
        return False
