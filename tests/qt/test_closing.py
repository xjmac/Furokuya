"""A signal plans a close, and a second one ends the process."""

import os
import signal
import subprocess
import sys
import textwrap
import threading

import pytest
from PIL import Image
from PySide6.QtGui import QColor

from furokuya.qt import jobs
from furokuya.qt.closing import IGNORE, KILL, PLAN, SECOND_SIGNAL_AFTER_S, apply_signal, close_if_done, decide, plan_close
from furokuya.qt.theme import COLOR_WARNING
from furokuya.qt.to_window import ToWindow

from tests.qt.helpers import close, find, opened, seek, wait_until


def test_the_first_signal_plans_a_close():
    first, action = decide(None, signal.SIGTERM, 10.0)
    assert first == 10.0
    assert action == PLAN


def test_a_second_signal_after_the_gap_ends_the_process():
    first, action = decide(10.0, signal.SIGINT, 10.0 + SECOND_SIGNAL_AFTER_S)
    assert action == KILL
    assert first == 10.0
    too_soon, action = decide(10.0, signal.SIGTERM, 10.0 + 0.2)
    assert action == IGNORE
    again, action = decide(10.0, signal.SIGHUP, 10.0 + 5)
    assert action == IGNORE
    assert again == 10.0


def test_the_killing_signal_is_raised_again(monkeypatch):
    raised = []
    monkeypatch.setattr(signal, "signal", lambda *args: None)
    monkeypatch.setattr(signal, "raise_signal", lambda signum: raised.append(signum))
    host = type("Host", (), {})()
    host._close_signal_at = None
    apply_signal(host, signal.SIGTERM, 1.0)
    assert host._signal_close_pending is True
    apply_signal(host, signal.SIGTERM, 1.0 + SECOND_SIGNAL_AFTER_S)
    assert raised == [signal.SIGTERM]


def test_sigterm_closes_the_window(tmp_path):
    script = tmp_path / "close.py"
    script.write_text(textwrap.dedent("""
        import os, signal, time
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QObject
        from furokuya.qt.app import open_window, shutdown
        from furokuya.qt.closing import close_on_signals
        opened = open_window()
        restore = close_on_signals(opened.host)
        try:
            os.kill(os.getpid(), signal.SIGTERM)
            end = time.monotonic() + 5
            while not opened.host.closed and time.monotonic() < end:
                opened.app.processEvents()
                time.sleep(0.01)
            print("closed" if opened.host.closed else "open")
        finally:
            restore()
            shutdown(opened)
    """))
    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "offscreen"
    home = tmp_path / "home"
    env["HOME"] = str(home)
    env["XDG_CONFIG_HOME"] = str(home / ".config")
    env["XDG_CACHE_HOME"] = str(home / ".cache")
    env["XDG_DATA_HOME"] = str(home / ".local" / "share")
    done = subprocess.run([sys.executable, str(script)], env=env, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    assert "closed" in done.stdout


def test_a_running_job_keeps_the_window_open():
    from furokuya.qt.closing import close_if_done

    window = opened()
    window.host._mutation_in_flight = True
    window.host.requestClose()
    wait_until(lambda: seek(window, "dialogTitle") is not None)
    assert window.host.closed is False
    assert find(window, "statusText").property("text") == ""
    window.host.requestClose()
    assert window.host.closed is False
    assert find(window, "dialogTitle").property("text") == "A job is still running"
    window.host.dialogs.top().press("Close when finished")
    wait_until(lambda: "running job" in find(window, "noticeText").property("text"))
    assert window.host.closed is False
    window.host._mutation_in_flight = False
    close_if_done(window.host)
    wait_until(lambda: window.host.closed)
    close(window)


def test_a_signal_waits_for_a_running_job():
    window = opened()
    window.host._mutation_in_flight = True
    window.host.close_from_signal()
    assert window.host.closed is False
    text = find(window, "noticeText")
    wait_until(lambda: "running job" in text.property("text"))
    assert QColor(text.property("color")).name() == "#2b1230"
    assert QColor(find(window, "noticeLine").property("color")).name() == COLOR_WARNING.lower()
    assert find(window, "statusText").property("text") == ""
    window.host._mutation_in_flight = False
    close(window)


def test_a_signal_cancels_a_steam_wait_and_closes():
    window = opened()
    window.host._steam_gate_busy = True
    window.host.close_from_signal()
    wait_until(lambda: window.host.closed)
    assert window.host._steam_gate_busy is False
    close(window)


def test_a_fault_while_waking_for_a_signal_is_reported(qt_faults, caplog):
    import logging

    from furokuya.qt.closing import close_on_signals

    window = opened()
    restore = close_on_signals(window.host)

    def boom():
        raise RuntimeError("signal step")

    window.host.close_from_signal = boom
    window.host._signal_close_pending = True
    with caplog.at_level(logging.ERROR):
        window.host._signal_watch._awake()
    assert qt_faults
    assert "signal step" in caplog.text
    qt_faults.clear()
    restore()
    close(window)


def test_sighup_is_left_alone_when_it_is_ignored():
    from furokuya.qt.closing import close_on_signals

    window = opened()
    previous = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    restore = close_on_signals(window.host)
    try:
        assert signal.SIGHUP not in window.host._signal_watch.handles()
        assert signal.SIGTERM in window.host._signal_watch.handles()
    finally:
        restore()
        signal.signal(signal.SIGHUP, previous)
    close(window)


WAITING = """
import signal, sys
from furokuya.qt.app import open_window
from furokuya.qt.closing import close_on_signals, jobs
opened = open_window()
host = opened.host
host._mutation_in_flight = True  # a job that never ends
restore = close_on_signals(host)
told = []
def look():
    if jobs.closing(host) and not told:
        told.append(print("planned", flush=True))
    host.after(10, look)
look()
print("ready", flush=True)
opened.app.exec()
"""


@pytest.fixture
def waiting_process(furokuya_isolation):
    """A process whose window waits for a job. A signal that ends it would end the tests too."""
    process = subprocess.Popen([sys.executable, "-c", WAITING], stdout=subprocess.PIPE, text=True,
                               env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
    try:
        assert process.stdout.readline() == "ready\n"
        yield process
    finally:
        process.kill()
        process.communicate()


@pytest.mark.parametrize("together", [
    (signal.SIGTERM, signal.SIGHUP), (signal.SIGHUP, signal.SIGTERM), (signal.SIGTERM, signal.SIGTERM),
])
def test_signals_that_come_together_are_one_request(waiting_process, together):
    for signum in together:  # what systemd sends at a logout
        waiting_process.send_signal(signum)
    assert waiting_process.stdout.readline() == "planned\n"
    with pytest.raises(subprocess.TimeoutExpired):
        waiting_process.wait(0.3)


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_a_deliberate_second_signal_ends_furokuya_at_once(waiting_process, signum):
    waiting_process.send_signal(signum)
    assert waiting_process.stdout.readline() == "planned\n"
    with pytest.raises(subprocess.TimeoutExpired):
        waiting_process.wait(SECOND_SIGNAL_AFTER_S + 0.1)
    waiting_process.send_signal(signal.SIGHUP)  # a closed terminal is never the second one
    with pytest.raises(subprocess.TimeoutExpired):
        waiting_process.wait(0.2)
    waiting_process.send_signal(signum)
    assert waiting_process.wait(20) == -signum


@pytest.mark.parametrize("by_signal", [True, False])
def test_only_a_signal_does_not_wait_for_a_key_that_cannot_be_saved(empty, monkeypatch, by_signal):
    host = empty.host
    monkeypatch.setattr(host.config_manager, "save_config", lambda **_kw: False)
    monkeypatch.setattr(host.config_manager, "update_and_save", lambda *_a, **_kw: False)
    host._open_settings("artwork")
    page = host._settings_page
    page.typed("key", "abc")
    job = jobs.begin(host)
    if by_signal:
        apply_signal(host, signal.SIGTERM, 1.0)
        host.close_from_signal()
    else:
        plan_close(host)
    assert jobs.closing(host) and not host.closed
    jobs.finished(host, job)
    close_if_done(host)
    assert host.closed is by_signal
    if not by_signal:
        assert "could not be saved" in host._settings_save_error and host._settings_page is page


def test_pictures_that_are_ready_after_the_window_is_gone_go_nowhere(caplog):
    """Qt must not delete the window while another thread is sending it something."""
    window = opened()
    host, held, started = window.host, threading.Event(), threading.Semaphore(0)

    def slow(*_args):
        started.release()
        held.wait(30)
        return Image.new("RGB", (4, 4))

    host.emptyPage._painter.ask("key", slow)
    host.stage._make = lambda *_key: (slow(), "#241A2E")
    host.stage._queue.put((host.stage._look_gen, ("900001", (4, 4), False), None))
    maker = host.game_page.banner._maker
    maker._make = slow
    maker.ask("wanted")
    host.game_page._off_window("sample", slow, lambda _value: None)
    for _thread in range(4):
        assert started.acquire(timeout=30)
    workers = [one for one in threading.enumerate() if one.name.startswith(("Furokuya", "stage"))]
    close(window)
    held.set()
    for worker in workers:
        worker.join(30)
        assert not worker.is_alive()
    assert not [record for record in caplog.records if record.levelname in ("WARNING", "ERROR")]


def test_the_window_waits_for_what_is_on_its_way():
    line, sending, go_on, sent = ToWindow(), threading.Event(), threading.Event(), []

    class Slow:
        @staticmethod
        def emit(value):
            sending.set()
            go_on.wait(30)
            sent.append(value)

    sender = threading.Thread(target=line.send, args=(Slow, "first"))
    sender.start()
    assert sending.wait(30)
    closer = threading.Thread(target=line.close)
    closer.start()
    assert closer.is_alive()
    go_on.set()
    closer.join(30)
    sender.join(30)
    assert sent == ["first"] and line.send(Slow, "second") is False and sent == ["first"]
