"""Starting and stopping the daemon: every way in and out ends, and only one daemon runs."""

import errno
import os
import signal
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from tests._daemon import BlockingService, make_server, quiet_service, wait_for
from furokuya import cli, ipc_service
from furokuya.ipc_service import (
    EXIT_ALREADY_RUNNING,
    EXIT_NO_SOCKET,
    EXIT_REFUSED_ROOT,
    EXIT_STOPPED_LISTENING,
    DaemonAlreadyRunningError,
    IPCServer,
    FurokuyaClient,
    run_ipc_server,
)

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def own_signals():
    """The handlers of the test runner, put back afterwards. A signal that gets through ends no test."""
    caught = []
    signums = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
    previous = {signum: signal.signal(signum, lambda number, _frame: caught.append(number)) for signum in signums}
    yield caught
    for signum, handler in previous.items():
        signal.signal(signum, handler)


def _run_in_thread(target, *args):
    result = []
    thread = threading.Thread(target=lambda: result.append(target(*args)), daemon=True)
    thread.start()
    return thread, result


# ------------------------------------------------------------ a stop that comes early


def test_a_stop_before_the_start_wins(tmp_path):
    server, _client = make_server(tmp_path)
    server.stop()
    thread, _ = _run_in_thread(server.start)
    thread.join(5)
    try:
        assert not thread.is_alive()
        assert server.running is False
        assert not server.socket_path.exists()
    finally:
        server.running = False


def test_a_signal_before_the_start_ends_the_daemon(tmp_path, own_signals):
    class Server(IPCServer):
        def start(self, background=False):
            signal.raise_signal(signal.SIGTERM)
            assert self._stopped.wait(5)
            rescue = threading.Timer(3, setattr, (self, "running", False))
            rescue.start()
            super().start(background)
            rescue.cancel()
            seen.append(self.running)

    seen: list = []
    server = Server(service=quiet_service(), socket_path=tmp_path / "d.sock")
    assert run_ipc_server(server, euid=1000) == 0
    assert seen == [False]
    assert not server.socket_path.exists()
    assert own_signals == []


def test_a_stop_during_the_start_ends_everything_that_was_started(tmp_path, monkeypatch):
    server, _client = make_server(tmp_path)
    server.first_steam_check_delay = 0
    stopper = threading.Thread(target=server.stop)

    def stop_now(_root):
        stopper.start()
        assert server._stopping.wait(5)
        return False

    monkeypatch.setattr(ipc_service.steam_guard, "changes_ready", stop_now)
    thread, _ = _run_in_thread(server.start)
    thread.join(5)
    stopper.join(5)
    assert not thread.is_alive() and not stopper.is_alive()
    assert not server.socket_path.exists()
    assert not [t for t in threading.enumerate() if t.name in ("FurokuyaSteamCheck", "FurokuyaJobQueue")]


# ------------------------------------------------------------ one daemon per socket


def test_a_daemon_that_holds_the_lock_is_running_also_without_a_socket(tmp_path):
    """While it starts, and while it ends, there is no socket to ask."""
    first, _client = make_server(tmp_path)
    second, _client = make_server(tmp_path)
    first.start(background=True)
    try:
        first.socket_path.unlink()
        with pytest.raises(DaemonAlreadyRunningError):
            second.start(background=True)
        assert not second.socket_path.exists()
    finally:
        first.stop()
        second.stop()
    third, client = make_server(tmp_path)
    third.start(background=True)
    try:
        assert client.get_status() == {"status": "running"}
    finally:
        third.stop()


def test_of_many_daemons_started_at_once_one_runs(tmp_path):
    servers = [make_server(tmp_path)[0] for _ in range(8)]
    ready = threading.Barrier(len(servers))
    refused = []

    def start(server):
        ready.wait(5)
        try:
            server.start(background=True)
        except DaemonAlreadyRunningError:
            refused.append(server)

    threads = [threading.Thread(target=start, args=(server,)) for server in servers]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    try:
        assert len(refused) == len(servers) - 1
        assert FurokuyaClient(socket_path=servers[0].socket_path).get_status() == {"status": "running"}
    finally:
        for server in servers:
            server.stop()


def test_a_busy_daemon_without_a_lock_counts_as_running(tmp_path):
    """An older version that is still running has no lock file, and its backlog can be full."""
    path = tmp_path / "d.sock"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as old:
        old.bind(str(path))
        old.listen(0)
        waiting = []
        try:
            while True:
                client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                client.setblocking(False)
                waiting.append(client)
                try:
                    client.connect(str(path))
                except BlockingIOError:
                    break
            server, _client = make_server(tmp_path)
            inode = path.stat().st_ino
            with pytest.raises(DaemonAlreadyRunningError):
                server.start(background=True)
            server.stop()
            assert path.stat().st_ino == inode
        finally:
            for client in waiting:
                client.close()


def test_a_daemon_deletes_only_its_own_socket(tmp_path):
    server, _client = make_server(tmp_path)
    server.start(background=True)
    server.socket_path.unlink()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as other:
        other.bind(str(server.socket_path))
        server.stop()
        assert server.socket_path.is_socket()


# ------------------------------------------------------------ exit codes


def test_every_reason_to_end_has_its_own_exit_code(tmp_path, caplog):
    first, _client = make_server(tmp_path)
    first.start(background=True)
    try:
        second, _client = make_server(tmp_path)
        already_running = run_ipc_server(second, euid=1000)
    finally:
        first.stop()
    root = run_ipc_server(first, euid=0)
    (tmp_path / "file").write_text("")
    blocked, _client = make_server(tmp_path / "file")
    no_folder = run_ipc_server(blocked, euid=1000)
    assert f"cannot use the folder {tmp_path / 'file'} for its socket" in caplog.text

    assert (already_running, root, no_folder) == (EXIT_ALREADY_RUNNING, EXIT_REFUSED_ROOT, EXIT_NO_SOCKET)
    codes = {already_running, root, no_folder}
    assert len(codes) == 3
    # 1 is a crash and 2 a mistyped option, for every Python program.
    assert not codes & {0, 1, 2}


def test_a_socket_path_that_is_too_long_is_said_clearly(tmp_path, caplog):
    server, _client = make_server(tmp_path, name="n" * 200)
    assert run_ipc_server(server, euid=1000) == EXIT_NO_SOCKET
    assert "for its socket" in caplog.text


@pytest.mark.parametrize("home", ["missing", "read-only", "a file"])
def test_a_home_folder_that_cannot_be_used_is_no_crash(tmp_path, home):
    folder = tmp_path / "home"
    if home == "a file":
        folder.write_text("")
    elif home == "read-only":
        folder.mkdir(mode=0o500)
    env = {
        key: value for key, value in os.environ.items() if not key.startswith("XDG_")
    } | {"HOME": str(folder if home != "missing" else Path("/proc/no-such-home"))}
    if home == "read-only" and os.geteuid() == 0:
        pytest.skip("root can write everywhere")
    ended = subprocess.run(
        [sys.executable, "-m", "furokuya", "--daemon"], cwd=ROOT, env=env,
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30,
    )
    assert ended.returncode == EXIT_NO_SOCKET, ended.stderr
    assert "cannot use the folders of this user" in ended.stderr and env["HOME"] in ended.stderr
    assert "Traceback" not in ended.stderr


def test_the_exit_code_reaches_the_shell(monkeypatch):
    monkeypatch.setattr(ipc_service, "run_ipc_server", lambda: EXIT_ALREADY_RUNNING)
    with pytest.raises(SystemExit) as ended:
        cli.main(["--daemon"])
    assert ended.value.code == EXIT_ALREADY_RUNNING


def test_the_service_unit_tries_again_after_every_failure():
    """A second daemon waits this way for one that still finishes a job."""
    unit = (ROOT / "install.sh").read_text(encoding="utf-8")
    assert "\nRestart=on-failure\nRestartSec=10\n" in unit
    assert "RestartPreventExitStatus" not in unit and "SuccessExitStatus" not in unit


# ------------------------------------------------------------ the accept loop


class _BrokenAccept:
    """The listening socket, but ``accept`` first raises these errors."""

    def __init__(self, real, errors):
        self.real, self.errors, self.tries = real, errors, 0

    def accept(self):
        self.tries += 1
        if self.errors:
            raise self.errors.pop(0)
        return self.real.accept()

    def close(self):
        self.real.close()


def _with_errors(server, errors):
    listen = server._listen

    def broken():
        listen()
        server._server_sock = _BrokenAccept(server._server_sock, errors)

    server._listen = broken


@pytest.mark.parametrize("number", [errno.EMFILE, errno.ENFILE, errno.ENOBUFS, errno.ENOMEM, errno.ECONNABORTED])
def test_the_daemon_outlives_a_shortage(tmp_path, caplog, number):
    server, client = make_server(tmp_path)
    server.accept_retry_delay = 0.01
    _with_errors(server, [OSError(number, "shortage")] * 5)
    server.start(background=True)
    try:
        assert client.get_status() == {"status": "running"}
    finally:
        server.stop()
    assert len([record for record in caplog.records if "shortage" in record.message]) == 1


def test_the_daemon_pauses_between_tries(tmp_path):
    server, _client = make_server(tmp_path)
    server.accept_retry_delay = 30
    _with_errors(server, [OSError(errno.EMFILE, "shortage")] * 1000)
    server.start(background=True)
    assert wait_for(lambda: server._server_sock.tries == 1)
    server.stop()  # and does not wait for the pause
    server._thread.join(5)
    assert not server._thread.is_alive()


def test_a_daemon_that_cannot_listen_any_more_says_so_and_fails(tmp_path, caplog):
    server, _client = make_server(tmp_path)
    _with_errors(server, [OSError(errno.EBADF, "gone")])
    assert run_ipc_server(server, euid=1000) == EXIT_STOPPED_LISTENING
    assert "gone" in caplog.text
    assert not server.socket_path.exists()


def test_a_client_that_gets_no_thread_is_hung_up_on(tmp_path, monkeypatch):
    server, client = make_server(tmp_path)
    server.accept_retry_delay = 0.01
    server.start(background=True)
    start, failed = threading.Thread.start, []

    def no_thread(self):
        if self._target == server._handle_client and not failed:
            failed.append(1)
            raise RuntimeError("can't start new thread")
        start(self)

    monkeypatch.setattr(threading.Thread, "start", no_thread)
    try:
        with pytest.raises((RuntimeError, OSError)):
            client.get_status()
        assert client.get_status() == {"status": "running"}
        assert failed and wait_for(lambda: server._client_count == 0)
    finally:
        server.stop()


# ------------------------------------------------------------ signals while a job is finished


def test_signals_are_handled_until_the_last_job_is_done(tmp_path, own_signals):
    """The daemon can end without a signal too. The job must be safe then as well."""
    blocking = BlockingService()
    server, client = make_server(tmp_path, blocking.service)
    server.result_linger = 0
    errors: list = []
    _with_errors(server, errors)

    def drive():
        try:
            assert wait_for(server.socket_path.exists)
            client.apply_patch("900001")
            assert blocking.entered.wait(5)
            errors.append(OSError(errno.EBADF, "gone"))
            assert server._stopping.wait(5)
            os.kill(os.getpid(), signal.SIGTERM)
        finally:
            blocking.release.set()

    driver = threading.Thread(target=drive, daemon=True)
    driver.start()
    assert run_ipc_server(server, euid=1000) == EXIT_STOPPED_LISTENING
    driver.join(5)
    assert own_signals == []
    assert [job["status"] for job in server._list_jobs()] == ["succeeded"]


DAEMON_WITH_A_JOB = """
import sys, threading
from pathlib import Path
from tests._daemon import BlockingService, make_server
from furokuya import ipc_service

ipc_service.SECOND_SIGNAL_AFTER_S = float(sys.argv[2])
blocking = BlockingService()
server, client = make_server(Path(sys.argv[1]), blocking.service)
server.result_linger = 0

def drive():
    client.apply_patch("900001")
    blocking.entered.wait(10)
    print("working", flush=True)
    server._stopping.wait(20)
    print("stopping", flush=True)
    sys.stdin.readline()
    blocking.release.set()

make_socket = server._listen

def listen():
    make_socket()
    threading.Thread(target=drive, daemon=True).start()
server._listen = listen
sys.exit(ipc_service.run_ipc_server(server, euid=1000))
"""


@pytest.fixture
def daemon_with_a_job(tmp_path):
    """A real daemon process that got its first signal while a job runs. A line on stdin ends the job."""
    started = []

    def start(first=signal.SIGTERM, second_after=0.0):
        process = subprocess.Popen(
            [sys.executable, "-c", DAEMON_WITH_A_JOB, str(tmp_path), str(second_after)],
            cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        )
        started.append(process)
        assert process.stdout.readline() == "working\n"
        process.send_signal(first)
        assert process.stdout.readline() == "stopping\n"
        return process

    yield start
    for process in started:
        process.kill()
        process.communicate(timeout=10)


@pytest.mark.parametrize("first", [signal.SIGTERM, signal.SIGINT])
def test_a_later_ctrl_c_ends_the_daemon_at_once(daemon_with_a_job, first):
    process = daemon_with_a_job(first)
    process.send_signal(signal.SIGINT)
    assert process.wait(10) == -signal.SIGINT


@pytest.mark.parametrize(
    ("second", "after"), [(signal.SIGTERM, 0.0), (signal.SIGHUP, 0.0), (signal.SIGINT, 600.0)]
)
def test_other_signals_never_cut_off_the_job(daemon_with_a_job, second, after):
    """install.sh sends SIGTERM again when it runs again, and a logout sends several signals together."""
    process = daemon_with_a_job(second_after=after)
    process.send_signal(second)
    process.stdin.write("\n")
    process.stdin.flush()
    assert process.wait(10) == 0


# ------------------------------------------------------------ the result of the last job


def test_the_result_of_the_last_job_can_still_be_read(tmp_path):
    blocking = BlockingService()
    server, client = make_server(tmp_path, blocking.service)
    read = threading.Event()
    server._linger = lambda: read.wait(20)
    server.start(background=True)
    job = client.apply_patch("900001")["job_id"]
    assert blocking.entered.wait(5)
    stopper, _ = _run_in_thread(server.stop)
    assert server._stopping.wait(5)
    blocking.release.set()
    assert client.wait_job(job, timeout=5)["result"] == {"success": True}
    assert wait_for(lambda: server._worker is None)
    assert client.get_job(job)["status"] == "succeeded"
    read.set()
    stopper.join(5)
    assert not stopper.is_alive() and not server.socket_path.exists()


@pytest.mark.parametrize("ran_before", [False, True])
def test_a_stop_is_not_delayed_when_nothing_runs(tmp_path, ran_before):
    server, client = make_server(tmp_path)
    server.result_linger = 600
    server.start(background=True)
    if ran_before:
        client.wait_job(client.scan_games()["job_id"], timeout=5)
    stopper, _ = _run_in_thread(server.stop)
    stopper.join(5)
    assert not stopper.is_alive()


def test_the_socket_goes_by_itself_a_few_seconds_after_the_job():
    # install.sh waits five seconds for a daemon that was started by hand.
    assert 1 <= ipc_service.RESULT_LINGER_SECONDS < 5


# ------------------------------------------------------------ the socket path


def test_the_socket_path_is_worked_out_when_it_is_needed(tmp_path, monkeypatch):
    """The runtime folder can appear, or the environment change, after the import."""
    monkeypatch.setattr(ipc_service, "DEFAULT_SOCKET_PATH", ipc_service._SOCKET_PATH_AT_IMPORT)
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    monkeypatch.delenv("DECKY_USER_HOME", raising=False)
    expected = runtime / "furokuya" / "furokuya.sock"
    assert IPCServer(service=quiet_service()).socket_path == expected
    assert FurokuyaClient().socket_path == expected
    assert ipc_service.DEFAULT_SOCKET_PATH.name == "furokuya.sock"  # still there for scripts


def test_a_path_that_was_put_there_wins(tmp_path, monkeypatch):
    monkeypatch.setattr(ipc_service, "DEFAULT_SOCKET_PATH", tmp_path / "other.sock")
    assert IPCServer(service=quiet_service()).socket_path == tmp_path / "other.sock"
    assert FurokuyaClient().socket_path == tmp_path / "other.sock"
