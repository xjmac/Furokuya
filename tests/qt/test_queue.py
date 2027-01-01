"""Work from another thread reaches the window thread, and stops after the window closes."""

import logging
import threading

from furokuya.controller_manager import ACTION_DOWN, ACTION_UP
from furokuya.qt.dispatch import coalesce_pad_moves

from tests.qt.helpers import close, opened, wait_until


def test_coalesce_keeps_one_of_a_repeated_move():
    def handle(action):
        return action

    def other():
        return None

    pending = [
        (handle, (ACTION_UP,), {}),
        (handle, (ACTION_UP,), {}),
        (other, (), {}),
        (handle, (ACTION_DOWN,), {}),
        (handle, (ACTION_DOWN,), {}),
        (handle, (ACTION_UP,), {}),
    ]
    kept = coalesce_pad_moves(handle, pending)
    assert [item[1] for item in kept] == [(ACTION_UP,), (), (ACTION_DOWN,), (ACTION_UP,)]


def test_a_worker_runs_on_the_window_thread():
    window = opened()
    seen = []

    def work():
        def note():
            seen.append(threading.current_thread().name)

        window.host.run_on_main_thread(note)

    thread = threading.Thread(target=work)
    thread.start()
    thread.join()
    wait_until(lambda: seen)
    assert seen == ["MainThread"]
    close(window)


def test_an_error_is_logged_and_the_queue_continues(caplog, qt_faults):
    window = opened()
    order = []

    def broken():
        raise RuntimeError("broken step")

    def good():
        order.append("good")

    with caplog.at_level(logging.ERROR):
        window.host.run_on_main_thread(broken)
        window.host.run_on_main_thread(good)
    assert order == ["good"]
    assert "Error executing GUI action on main thread: broken step" in caplog.text
    qt_faults.clear()
    close(window)


def test_nothing_queued_runs_after_the_window_has_closed():
    window = opened()
    window.host.destroy()
    ran = []

    def later():
        window.host.run_on_main_thread(ran.append, 1)

    thread = threading.Thread(target=later)
    thread.start()
    thread.join()
    wait_until(lambda: thread.is_alive() is False)
    # Give the queue the pass it would have used.
    from PySide6.QtGui import QGuiApplication

    application = QGuiApplication.instance()
    for _ in range(10):
        application.processEvents()
    assert ran == []
    window.host.run_on_main_thread(ran.append, 2)
    assert ran == [2]
    close(window)


def test_a_close_in_the_batch_drops_the_rest():
    window = opened()
    ran = []

    def worker():
        window.host.run_on_main_thread(window.host.destroy)
        window.host.run_on_main_thread(ran.append, "later")

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()
    wait_until(lambda: window.host.closed)
    from PySide6.QtGui import QGuiApplication

    application = QGuiApplication.instance()
    for _ in range(8):
        application.processEvents()
    assert ran == []
    close(window)


def test_the_queue_drops_repeated_pad_moves():
    window = opened()
    calls = []

    def record(action):
        calls.append(action)

    window.host._handle_pad_action = record

    def worker():
        for _ in range(5):
            window.host.run_on_main_thread(window.host._handle_pad_action, ACTION_UP)
        window.host.run_on_main_thread(window.host._handle_pad_action, ACTION_DOWN)

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()
    wait_until(lambda: calls == [ACTION_UP, ACTION_DOWN])
    from PySide6.QtGui import QGuiApplication

    application = QGuiApplication.instance()
    for _ in range(8):
        application.processEvents()
    assert calls == [ACTION_UP, ACTION_DOWN]
    close(window)


def test_a_worker_error_is_logged_and_the_queue_continues(caplog, qt_faults):
    window = opened()
    order = []

    def broken():
        raise RuntimeError("worker step")

    def good():
        order.append("good")

    def worker():
        window.host.run_on_main_thread(broken)
        window.host.run_on_main_thread(good)

    with caplog.at_level(logging.ERROR):
        thread = threading.Thread(target=worker)
        thread.start()
        thread.join()
        wait_until(lambda: order == ["good"])
    assert "Error executing GUI action on main thread: worker step" in caplog.text
    qt_faults.clear()
    close(window)


def test_a_fault_in_the_queue_itself_is_reported(monkeypatch, qt_faults, caplog):
    window = opened()

    def boom(_handler, _pending):
        raise RuntimeError("queue failed")

    monkeypatch.setattr("furokuya.qt.window.coalesce_pad_moves", boom)

    def worker():
        window.host.run_on_main_thread(lambda: None)

    with caplog.at_level(logging.ERROR):
        thread = threading.Thread(target=worker)
        thread.start()
        thread.join()
        wait_until(lambda: bool(qt_faults))
    assert "queue failed" in caplog.text
    qt_faults.clear()
    close(window)
