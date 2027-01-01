"""Furokuya in the background applies waiting Steam changes on its own, once Steam is closed, and ends cleanly."""

import logging
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from furokuya import background, cli, steam_guard
from furokuya.file_lock import file_lock

ROOT = Path(__file__).resolve().parents[1]
CLEAR = {"kind": "clear_luna", "wrapper_path": "/w/luna-launch"}


def _wait_for(predicate, timeout=30.0):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.01)
    return predicate()


@pytest.fixture
def steam(monkeypatch):
    """Decides what Steam and the writers do, and counts what is asked of them."""
    state = SimpleNamespace(running=True, checks=0, runs=0, works=True, release=threading.Event(), entered=threading.Event())
    state.release.set()

    def is_running(**_kw):
        state.checks += 1
        return state.running

    def handler(_change):
        state.runs += 1
        state.entered.set()
        state.release.wait(20)
        return state.works, "" if state.works else steam_guard.STEAM_RUNNING_MESSAGE

    monkeypatch.setattr(steam_guard, "is_steam_running", is_running)
    monkeypatch.setattr(steam_guard, "default_handlers", lambda *_a: {kind: handler for kind in steam_guard.CHANGE_KINDS})
    monkeypatch.setattr(background, "FIRST_CHECK_SECONDS", 0.02)
    monkeypatch.setattr(background, "CHECK_SECONDS", 0.02)
    yield state
    state.release.set()


@pytest.fixture
def watching(steam):
    """``background.watch`` in a thread. Calling it starts it."""
    stop = threading.Event()
    thread = threading.Thread(target=background.watch, args=(stop.wait,), daemon=True)
    yield thread.start
    steam.release.set()
    stop.set()
    thread.join(10)
    assert not thread.is_alive()


# ------------------------------------------------------------ the changes


def test_a_change_is_applied_when_steam_closes(steam, watching, caplog):
    caplog.set_level(logging.INFO)
    watching()
    steam_guard.queue_change(CLEAR)
    assert _wait_for(lambda: steam.checks >= 3)
    assert steam.runs == 0
    steam.running = False
    assert _wait_for(lambda: steam_guard.load_pending() == [])
    assert steam.runs == 1
    assert _wait_for(lambda: "Applied: Clear the LunaTranslator launch option" in caplog.text)


def test_steam_is_not_looked_for_while_nothing_waits(steam, watching, monkeypatch):
    looked = []
    load = steam_guard.load_pending
    monkeypatch.setattr(steam_guard, "load_pending", lambda *args: (looked.append(1), load(*args))[1])
    monkeypatch.setattr(background, "_steam_root", lambda: pytest.fail("looked for Steam"))
    watching()
    assert _wait_for(lambda: len(looked) >= 3)
    assert steam.checks == 0


def test_a_change_for_another_account_stays(steam, watching, monkeypatch):
    steam.running = False
    steam_guard.queue_change(CLEAR)
    looked = []
    monkeypatch.setattr(
        steam_guard, "_account_status", lambda change, root: (looked.append(1), (steam_guard.WAIT, "another account"))[1]
    )
    watching()
    assert _wait_for(lambda: len(looked) >= 3)
    assert steam.runs == 0 and len(steam_guard.load_pending()) == 1


def test_a_change_that_steam_got_in_the_way_of_is_tried_again(steam, watching):
    steam.running, steam.works = False, False
    steam_guard.queue_change(CLEAR)
    watching()
    assert _wait_for(lambda: steam.runs >= 3)
    steam.works = True
    assert _wait_for(lambda: steam_guard.load_pending() == [])


def test_a_change_that_fails_for_good_is_logged_and_kept_for_the_window(steam, monkeypatch, caplog):
    steam.running = False
    steam_guard.queue_change(CLEAR)
    monkeypatch.setattr(steam_guard, "default_handlers", lambda *_a: {"clear_luna": lambda _change: (False, "disk full")})
    background.apply_waiting_changes(None)
    assert "disk full" in caplog.text
    assert [item["error"] for item in steam_guard.load_failures()] == ["disk full"]


def test_the_same_problem_is_logged_once(watching, monkeypatch, caplog):
    tries = []

    def broken(*args):
        tries.append(1)
        raise steam_guard.PendingQueueError("cannot be read")

    monkeypatch.setattr(steam_guard, "load_pending", broken)
    watching()
    assert _wait_for(lambda: len(tries) >= 4)
    assert len([record for record in caplog.records if "cannot be read" in record.getMessage()]) == 1


def test_it_does_not_look_before_a_steam_started_at_login_can_be_seen():
    waited = []
    background.watch(lambda seconds: bool(waited.append(seconds)) or len(waited) == 3)
    assert waited == [background.FIRST_CHECK_SECONDS, background.CHECK_SECONDS, background.CHECK_SECONDS]
    assert background.FIRST_CHECK_SECONDS >= 30 and background.CHECK_SECONDS <= 5


def test_a_game_is_added_with_the_settings_of_now(tmp_path, monkeypatch, furokuya_isolation):
    """The real writers make their own shortcut manager, each time from the files."""
    from furokuya.config_manager import ConfigManager

    seen = []
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    monkeypatch.setattr(
        "furokuya.non_steam_manager.NonSteamManager.remove_non_steam_game",
        lambda self, *_a, **_kw: (seen.append((self.steam_root, self.config_manager.config["local_path"])) or True, "gone"),
    )
    for folder in ("/home/deck/one", "/home/deck/two"):
        ConfigManager().update_and_save({"mode": "local", "local_path": folder})
        steam_guard.queue_change({"kind": "remove_shortcut", "app_name": "Sample VN", "appid_32": -5, "exe_path": "/home/deck/vn/game.exe"})
        assert len(background.apply_waiting_changes(tmp_path)["applied"]) == 1
    assert seen == [(tmp_path, "/home/deck/one"), (tmp_path, "/home/deck/two")]


# ------------------------------------------------------------ one at a time, and exit codes


def test_only_one_runs_and_the_window_can_tell(monkeypatch):
    monkeypatch.setattr(background, "_LOCK_WAIT_SECONDS", 0.1)
    assert background.is_running() is False
    asked = []
    monkeypatch.setattr(background, "watch", lambda _wait: asked.append((background.is_running(), background.run(euid=1000))))
    assert background.run(euid=1000) == 0
    assert asked == [(True, background.EXIT_ALREADY_RUNNING)]
    assert background.is_running() is False


def test_a_look_of_the_window_does_not_keep_it_from_starting(monkeypatch):
    monkeypatch.setattr(background, "watch", lambda _wait: None)
    background.LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    looking, done = threading.Event(), threading.Event()

    def look():
        with file_lock(background.LOCK_FILE, 0):
            looking.set()
            done.wait(0.2)

    thread = threading.Thread(target=look)
    thread.start()
    assert looking.wait(5)
    assert background.run(euid=1000) == 0
    thread.join(5)


def test_it_refuses_to_run_as_root(monkeypatch, caplog):
    monkeypatch.setattr(background, "watch", lambda _wait: pytest.fail("looked for root's Steam"))
    assert background.run(euid=0) == background.EXIT_REFUSED_ROOT
    assert "root" in caplog.text
    assert not background.LOCK_FILE.exists()


def test_every_reason_to_end_has_its_own_exit_code():
    codes = {background.EXIT_ALREADY_RUNNING, background.EXIT_REFUSED_ROOT, background.EXIT_NO_USER_FOLDER}
    # 1 is a crash and 2 a mistyped option, for every Python program.
    assert len(codes) == 3 and not codes & {0, 1, 2}
    assert background.EXIT_NO_USER_FOLDER == cli.EXIT_NO_USER_FOLDER


@pytest.mark.parametrize("home", ["missing", "read-only", "a file"])
def test_a_home_folder_that_cannot_be_used_is_no_crash(tmp_path, home):
    if os.geteuid() == 0:
        pytest.skip("root can write everywhere, and is refused before")
    folder = tmp_path / "home"
    if home == "a file":
        folder.write_text("")
    elif home == "read-only":
        folder.mkdir(mode=0o500)
    env = {
        key: value for key, value in os.environ.items() if not key.startswith("XDG_")
    } | {"HOME": str(folder if home != "missing" else Path("/proc/no-such-home"))}
    ended = subprocess.run(
        [sys.executable, "-m", "furokuya", "--daemon"], cwd=ROOT, env=env,
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30,
    )
    assert ended.returncode == background.EXIT_NO_USER_FOLDER, ended.stderr
    assert "cannot use the folders of this user" in ended.stderr and env["HOME"] in ended.stderr
    assert "Traceback" not in ended.stderr


def test_the_exit_code_reaches_the_shell(monkeypatch):
    monkeypatch.setattr(background, "run", lambda: background.EXIT_ALREADY_RUNNING)
    with pytest.raises(SystemExit) as ended:
        cli.main(["--daemon"])
    assert ended.value.code == background.EXIT_ALREADY_RUNNING


def test_the_service_unit_tries_again_after_every_failure():
    """A second one waits this way for one that is about to end."""
    unit = (ROOT / "install.sh").read_text(encoding="utf-8")
    assert "\nRestart=on-failure\nRestartSec=10\n" in unit
    assert "RestartPreventExitStatus" not in unit and "SuccessExitStatus" not in unit


# ------------------------------------------------------------ signals


@pytest.fixture
def own_signals():
    """The handlers of the test runner, put back afterwards. A signal that gets through ends no test."""
    caught = []
    signums = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
    previous = {signum: signal.signal(signum, lambda number, _frame: caught.append(number)) for signum in signums}
    yield caught
    for signum, handler in previous.items():
        signal.signal(signum, handler)


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP])
def test_a_signal_ends_it_at_once_while_nothing_is_done(own_signals, monkeypatch, signum):
    monkeypatch.setattr(background, "FIRST_CHECK_SECONDS", 600.0)
    before = signal.getsignal(signum)
    sender = threading.Timer(0.3, os.kill, (os.getpid(), signum))
    sender.start()
    started = time.monotonic()
    assert background.run(euid=1000) == 0
    sender.join(5)
    assert time.monotonic() - started < 10
    assert own_signals == [] and signal.getsignal(signum) is before


def test_signals_never_cut_off_a_change(steam, own_signals):
    steam.running = False
    steam.release.clear()
    steam_guard.queue_change(CLEAR)
    still_there = []

    def send():
        steam.entered.wait(10)
        for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGINT, signal.SIGHUP):
            os.kill(os.getpid(), signum)
            time.sleep(0.05)
        still_there.append(background.is_running())
        steam.release.set()

    sender = threading.Thread(target=send)
    sender.start()
    assert background.run(euid=1000) == 0
    sender.join(5)
    assert still_there == [True] and own_signals == []
    assert steam.runs == 1 and steam_guard.load_pending() == []


def test_started_with_nohup_it_goes_on_ignoring_the_terminal(own_signals, monkeypatch):
    seen = []
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    monkeypatch.setattr(background, "watch", lambda _wait: seen.append(signal.getsignal(signal.SIGHUP)))
    assert background.run(euid=1000) == 0
    assert seen == [signal.SIG_IGN]
