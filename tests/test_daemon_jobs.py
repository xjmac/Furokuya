"""The job queue of the daemon: cancelling, time limits, and that every job ends."""

import threading
from contextlib import contextmanager

import pytest

from tests._daemon import BlockingService, make_server, quiet_service, wait_for
from vnpatchmanager import codec_fixer, ipc_service
from vnpatchmanager.codec_fixer import CodecFixer
from vnpatchmanager.install_lock import install_lock
from vnpatchmanager.ipc_service import VNPMService


@pytest.fixture
def daemon(tmp_path):
    """Starts servers and stops them at the end, without the wait for clients."""
    servers = []

    def start(service=None, **settings):
        server, client = make_server(tmp_path, service, name=f"d{len(servers)}.sock")
        server.result_linger = 0
        server.stop_grace = 0
        for name, value in settings.items():
            setattr(server, name, value)
        servers.append(server)
        server.start(background=True)
        return server, client

    yield start
    for server in servers:
        server.stop()


@pytest.fixture
def game(tmp_path):
    folder = tmp_path / "Sample VN"
    folder.mkdir()
    return folder


class EngineService:
    """Every apply_patch goes through the real ``_run_mutation``. ``before`` runs ahead of it, ``engine`` in it."""

    def __init__(self, folder, before=lambda: None, engine=lambda: True):
        self.engine_calls = 0
        real = VNPMService()

        def run(_log):
            self.engine_calls += 1
            return engine()

        def apply(app_id, log_callback=None):
            before()
            return real._run_mutation(str(folder), log_callback, run)

        self.service = quiet_service()
        self.service.apply_patch.side_effect = apply


# ------------------------------------------------------------ cancel


def test_a_cancel_before_the_lock_is_asked_for_is_not_forgotten(daemon, game):
    """The patch folder is read first, which can take minutes. The game was changed all the same."""
    entered, release = threading.Event(), threading.Event()
    fake = EngineService(game, before=lambda: (entered.set(), release.wait(10)))
    _server, client = daemon(fake.service)
    job = client.apply_patch("900001")["job_id"]
    assert entered.wait(5)
    client.cancel_job(job)
    release.set()
    done = client.wait_job(job, timeout=5)
    assert (done["status"], done["result"]["error_code"]) == ("cancelled", "cancelled")
    assert fake.engine_calls == 0


def test_a_cancel_that_comes_with_the_lock_still_counts(monkeypatch, game):
    """The lock can become free between the last look at the flag and the engine."""
    cancelled = threading.Event()
    real_lock = ipc_service.install_lock

    @contextmanager
    def lock_then_cancel(*args, **kwargs):
        with real_lock(*args, **kwargs):
            cancelled.set()
            yield

    monkeypatch.setattr(ipc_service, "install_lock", lock_then_cancel)
    monkeypatch.setattr(ipc_service._JOB_CONTEXT, "cancel_event", cancelled, raising=False)
    result = VNPMService()._run_mutation(str(game), None, lambda _log: pytest.fail("the engine ran"))
    assert result["error_code"] == "cancelled"
    with install_lock(game, timeout=0):  # and the lock is free again
        pass


def test_a_cancelled_job_does_not_say_that_it_waits(monkeypatch, game):
    cancelled = threading.Event()
    cancelled.set()
    monkeypatch.setattr(ipc_service._JOB_CONTEXT, "cancel_event", cancelled, raising=False)
    with install_lock(game):
        result = VNPMService()._run_mutation(str(game), None, lambda _log: pytest.fail("the engine ran"))
    assert (result["error_code"], result["logs"]) == ("cancelled", ["Cancelled before the action started."])


def test_a_stop_cancels_a_job_that_waits_for_its_game(daemon, game):
    """It could go on waiting for 15 minutes, and patch the game after that."""
    fake = EngineService(game)
    server, client = daemon(fake.service)
    with install_lock(game):
        job = client.apply_patch("900001")["job_id"]
        assert wait_for(lambda: client.get_job(job)["logs"])
        stopper = threading.Thread(target=server.stop)
        stopper.start()
        stopper.join(5)
        assert not stopper.is_alive()
    assert server._jobs[job]["status"] == "cancelled"
    assert fake.engine_calls == 0


def test_a_stop_does_not_cancel_a_job_in_the_engine(daemon, game):
    entered, release = threading.Event(), threading.Event()
    fake = EngineService(game, engine=lambda: (entered.set(), release.wait(10)) and True)
    server, client = daemon(fake.service)
    job = client.apply_patch("900001")["job_id"]
    assert entered.wait(5)
    stopper = threading.Thread(target=server.stop)
    stopper.start()
    assert server._stopping.wait(5)
    release.set()
    stopper.join(5)
    assert server._jobs[job]["status"] == "succeeded" and server._jobs[job]["result"]["success"] is True


def test_a_job_that_ran_out_of_time_does_not_start_its_work_later(daemon, game):
    entered, release = threading.Event(), threading.Event()
    fake = EngineService(game, before=lambda: (entered.set(), release.wait(10)))
    _server, client = daemon(fake.service, job_timeouts={"apply_patch": 0.05})
    job = client.apply_patch("900001")["job_id"]
    assert entered.wait(5)
    assert client.wait_job(job, timeout=5)["status"] == "failed"
    release.set()
    assert wait_for(lambda: any("(cancelled)" in line for line in client.get_job(job)["logs"]))
    assert fake.engine_calls == 0


# ------------------------------------------------------------ fix_codecs


@pytest.fixture
def codecs(tmp_path, game, monkeypatch):
    """The real ``fix_codecs`` of a listed game with a Proton prefix."""
    prefix = tmp_path / "steamapps" / "compatdata" / "900001" / "pfx"
    prefix.mkdir(parents=True)
    (prefix / "user.reg").write_text("WINE REGISTRY Version 2\n")
    service = VNPMService()
    monkeypatch.setattr(service.steam_scanner, "get_steam_root", lambda: tmp_path)
    monkeypatch.setattr(service.steam_scanner, "get_installed_games",
                        lambda: {"900001": {"name": "Sample VN", "path": game, "is_installed": True}})
    service.vndb_scanner.bundled_db = {"900001": {"is_vn": True, "has_18plus_en_patch": True}}
    monkeypatch.setattr(CodecFixer, "find_game_prefix", staticmethod(lambda _app_id: prefix))
    monkeypatch.setattr(service.repo, "refresh_patches", lambda **_kw: pytest.fail("the patch folder was read"))
    service.prefix = prefix
    return service


def test_the_waits_of_fix_codecs_fit_into_its_time_limit():
    waits = ipc_service._CODEC_LOCK_WAIT_SECONDS + codec_fixer.PREFIX_LOCK_WAIT_SECONDS
    assert waits <= ipc_service.DEFAULT_JOB_TIMEOUTS["fix_codecs"] - 30


@pytest.mark.parametrize("busy", ["game", "prefix"])
def test_fix_codecs_ends_as_busy_and_does_not_block_later_jobs(daemon, codecs, game, monkeypatch, busy):
    monkeypatch.setattr(ipc_service, "_CODEC_LOCK_WAIT_SECONDS", 0.05)
    monkeypatch.setattr(codec_fixer, "PREFIX_LOCK_WAIT_SECONDS", 0.05)
    _server, client = daemon(codecs)
    with install_lock(game if busy == "game" else codecs.prefix):
        done = client.wait_job(client.fix_codecs("900001")["job_id"], timeout=10)
    assert (done["status"], done["result"]["error_code"]) == ("succeeded", "install_busy")
    done = client.wait_job(client.fix_codecs("900001")["job_id"], timeout=10)
    assert done["result"]["success"] is True


@pytest.mark.parametrize("busy", ["game", "prefix"])
def test_fix_codecs_can_be_cancelled_while_it_waits(daemon, codecs, game, busy):
    _server, client = daemon(codecs)
    with install_lock(game if busy == "game" else codecs.prefix):
        job = client.fix_codecs("900001")["job_id"]
        assert wait_for(lambda: client.get_job(job)["logs"])
        client.cancel_job(job)
        done = client.wait_job(job, timeout=5)
    assert (done["status"], done["result"]["error_code"]) == ("cancelled", "cancelled")


# ------------------------------------------------------------ jobs past their time limit


def test_a_stuck_job_is_not_forgotten_by_a_status_request(daemon):
    """``get_status`` wrote an older list back over the one with the new entry."""
    server, _client = daemon()
    stuck = threading.Thread(target=threading.Event().wait, daemon=True)
    stuck.start()
    looking, added = threading.Event(), threading.Event()

    class Finished:
        def is_alive(self):
            if threading.current_thread() is status:
                looking.set()
                added.wait(0.5)  # the entry cannot come in between any more, so this runs out
            return False

    server._abandoned = [Finished()]
    status = threading.Thread(target=server._stuck_job_threads)
    status.start()
    assert looking.wait(5)
    server._abandon(stuck)
    added.set()
    status.join(5)
    assert server._stuck_job_threads() == [stuck]
    server._abandoned = []


def test_a_job_counts_as_stuck_before_it_is_called_timed_out(daemon):
    """A client that sees the timeout must also see ``busy``."""
    blocking = BlockingService()
    server, client = daemon(blocking.service, job_timeouts={"apply_patch": 0.05})
    states = []
    abandon = server._abandon
    server._abandon = lambda thread: (states.append(server._list_jobs()[0]["status"]), abandon(thread))
    job = client.apply_patch("900001")["job_id"]
    assert client.wait_job(job, timeout=5)["status"] == "failed"
    assert states == ["running"] and client.get_status()["busy"] is True
    blocking.release.set()


def test_a_job_past_its_limit_is_told_to_give_up(daemon):
    entered, told = threading.Event(), threading.Event()

    def apply(_app_id, log_callback=None):
        entered.set()
        assert ipc_service._JOB_CONTEXT.cancel_event.wait(10)
        told.set()
        return {"success": False}

    service = quiet_service()
    service.apply_patch.side_effect = apply
    _server, client = daemon(service, job_timeouts={"apply_patch": 0.05})
    client.apply_patch("900001")
    assert told.wait(5)


def test_a_stop_waits_for_a_job_past_its_limit(daemon):
    blocking = BlockingService()
    server, client = daemon(blocking.service, job_timeouts={"apply_patch": 0.05}, stop_grace=60)
    job = client.apply_patch("900001")["job_id"]
    assert client.wait_job(job, timeout=5)["status"] == "failed"
    stopper = threading.Thread(target=server.stop)
    stopper.start()
    assert wait_for(lambda: server._worker is None)
    assert server.socket_path.exists() and stopper.is_alive()
    blocking.release.set()
    stopper.join(5)
    assert not stopper.is_alive()
    assert any("Finished after its time limit" in line for line in server._jobs[job]["logs"])


# ------------------------------------------------------------ every job ends


def test_a_job_that_comes_during_a_stop_is_refused_or_ended(tmp_path):
    """It was put behind the end of the queue and stayed queued forever."""
    server, _client = make_server(tmp_path)
    server.result_linger = 0
    server.start(background=True)
    checked, stopped = threading.Event(), threading.Event()
    real_uuid = ipc_service.uuid.uuid4

    def slow_id():
        checked.set()
        stopped.wait(5)
        return real_uuid()

    outcome = []

    def ask():
        try:
            outcome.append(server._enqueue("scan_games", {}))
        except RuntimeError as exc:
            outcome.append(str(exc))

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(ipc_service.uuid, "uuid4", slow_id)
        client = threading.Thread(target=ask)
        client.start()
        assert checked.wait(5)
        server.stop()
        stopped.set()
        client.join(5)
    assert outcome == ["server is stopping"]
    assert server._list_jobs() == []


def test_a_job_whose_thread_cannot_start_fails(daemon):
    _server, client = daemon()
    start = threading.Thread.start

    def no_thread(self):
        if self.name.startswith("VNPMJob-"):
            raise RuntimeError("can't start new thread")
        start(self)

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(threading.Thread, "start", no_thread)
        done = client.wait_job(client.scan_games()["job_id"], timeout=5)
    assert done["status"] == "failed" and "can't start new thread" in done["error"]
    assert client.wait_job(client.scan_games()["job_id"], timeout=5)["status"] == "succeeded"


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
@pytest.mark.parametrize("error", [SystemExit(3), KeyboardInterrupt(), GeneratorExit()])
def test_a_job_ends_whatever_is_raised_in_it(daemon, error):
    service = quiet_service()
    service.scan_games.side_effect = error
    _server, client = daemon(service)
    done = client.wait_job(client.scan_games()["job_id"], timeout=5)
    assert done["status"] == "failed" and type(error).__name__ in done["error"]


def test_a_scan_ends_when_its_source_cannot_be_told(daemon):
    service = quiet_service()
    service.patch_source.side_effect = RuntimeError("no source")
    _server, client = daemon(service)
    done = client.wait_job(client.scan_games()["job_id"], timeout=5)
    assert (done["status"], done["error"]) == ("failed", "no source")


# ------------------------------------------------------------ the job records


def test_the_job_that_ended_last_is_the_last_to_leave_the_list(daemon):
    """Jobs left in the order they were queued, so a long one could lose its result the moment it ended."""
    blocking = BlockingService()
    server, client = daemon(blocking.service)
    long = client.apply_patch("900001")["job_id"]
    assert blocking.entered.wait(5)
    later = [client.scan_games()["job_id"] for _ in range(ipc_service._INCOMING_JOB_CAP)]
    for job in later:
        client.cancel_job(job)
    blocking.release.set()
    assert client.wait_job(long, timeout=5)["result"] == {"success": True}
    kept = {job["job_id"] for job in client.list_jobs()}
    assert len(kept) == ipc_service._FINISHED_JOB_CAP
    assert long in kept and later[0] not in kept and set(later[1:]) < kept


def test_a_record_says_which_game_and_when(daemon, monkeypatch):
    clock = iter(range(1700000000, 1700000100))
    monkeypatch.setattr(ipc_service.time, "time", lambda: float(next(clock)))
    blocking = BlockingService()
    _server, client = daemon(blocking.service)

    def times(job):
        record = client.get_job(job)
        return tuple(record[name] for name in ("queued_at", "started_at", "finished_at"))

    job = client.apply_patch("900001")["job_id"]
    assert blocking.entered.wait(5)
    waiting = client.scan_games()["job_id"]
    queued, started, finished = times(job)
    assert (finished, queued < started) == (None, True)
    assert times(waiting)[1:] == (None, None)
    client.cancel_job(waiting)
    assert times(waiting)[1] is None and times(waiting)[2] > times(waiting)[0]
    blocking.release.set()
    done = client.wait_job(job, timeout=5)
    assert (done["queued_at"], done["started_at"]) == (queued, started) and done["finished_at"] > started
    assert done["app_id"] == "900001" and client.get_job(waiting)["app_id"] is None
    assert all(isinstance(value, float) for value in times(job))


def test_every_way_a_job_can_end_has_a_time(daemon):
    blocking = BlockingService()
    blocking.service.restore_backup.side_effect = RuntimeError("disk failed")
    server, client = daemon(blocking.service, job_timeouts={"apply_patch": 0.05})
    crashed = client.restore_backup("900001")["job_id"]
    timed_out = client.apply_patch("900001")["job_id"]
    client.wait_job(timed_out, timeout=5)
    refused = client.scan_games()["job_id"]
    assert client.wait_job(refused, timeout=5)["result"]["error_code"] == "install_busy"
    records = {job["job_id"]: job for job in client.list_jobs()}
    assert all(records[job]["finished_at"] for job in (crashed, timed_out, refused))
    finished_at = records[timed_out]["finished_at"]
    blocking.release.set()
    assert wait_for(lambda: len(client.get_job(timed_out)["logs"]) == 2)
    assert client.get_job(timed_out)["finished_at"] == finished_at
