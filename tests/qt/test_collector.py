"""Objects that belong to Qt are only given up on the thread of the window, and QML never mixes them up."""

import gc
import threading
import time
import weakref

import pytest

from PySide6.QtCore import QObject

from furokuya.qt import collector
from furokuya.qt.collector import Collector
from tests.qt.helpers import wait_until


class Knot:
    """Only the garbage collector finds out that nobody needs it."""

    def __init__(self, seen):
        self.me = self
        weakref.finalize(self, lambda: seen.append(threading.current_thread()))


@pytest.fixture
def running(qapp):
    gc.enable()  # as in the app
    made = Collector(qapp)
    made.start()
    yield made
    made.stop()
    gc.disable()  # as the other tests have it


def test_python_does_not_collect_by_itself_while_the_window_is_open(running):
    seen, kept = [], []

    def work():
        Knot(seen)
        kept.extend([] for _ in range(50_000))

    worker = threading.Thread(target=work)
    worker.start()
    worker.join()
    assert seen == [] and not gc.isenabled()
    wait_until(lambda: seen)
    assert seen == [threading.main_thread()]


def test_it_looks_only_when_something_new_is_there(running, monkeypatch):
    done = []
    monkeypatch.setattr(collector.gc, "collect", done.append)
    for count, expected in [((10, 50, 50), []), ((5000, 0, 0), [0]), ((5000, 50, 0), [1]), ((5000, 50, 50), [1])]:
        monkeypatch.setattr(collector.gc, "get_count", lambda count=count: count)
        running.look()
        assert done == expected
        done.clear()


def test_everything_is_looked_at_once_a_minute_at_most(running, monkeypatch):
    done = []
    monkeypatch.setattr(collector.gc, "collect", done.append)
    monkeypatch.setattr(collector.gc, "get_count", lambda: (5000, 50, 50))
    running._full_at = time.monotonic()
    running.look()
    running.look()
    assert done == [2, 1]


def test_python_collects_by_itself_again_afterwards(qapp):
    made = Collector(qapp)
    made.start()
    made.stop()
    assert gc.isenabled()
    gc.disable()


def test_no_object_describes_itself(empty):
    """A signal connected to a method without ``@Slot`` gives that one object a class of its own for Qt.

    QML remembers such a class by its address. When the object is gone another one can have this address, and then QML
    finds none of its properties.
    """
    empty.host.openSettings()
    found = {
        type(each).__name__ for each in gc.get_objects() if isinstance(each, QObject) and "__METAOBJECT__" in vars(each)
    }
    assert found == set()
