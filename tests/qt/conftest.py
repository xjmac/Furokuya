"""The Qt window's tests fail on a QML warning or an exception in a slot."""

import gc
import os

os.environ["QT_QPA_PLATFORM"] = "offscreen"

import pytest

from furokuya.qt import errors
from furokuya.vndb_scanner import VNDBScanner

_REAL_SYNC = VNDBScanner.sync_vndb_snapshot


@pytest.fixture(scope="session", autouse=True)
def qapp():
    """One application for this process. The offscreen platform needs no display."""
    from PySide6.QtGui import QGuiApplication

    application = QGuiApplication.instance() or QGuiApplication(["furokuya"])
    errors.install_message_handler()
    yield application


@pytest.fixture(autouse=True)
def unused_objects():
    """What the test before left behind goes here. In the thread of a page, Qt and Python could wait for each other."""
    gc.disable()
    gc.collect()
    gc.freeze()  # what is there now stays, and no test looks through it again
    yield
    gc.enable()


@pytest.fixture(autouse=True, scope="package")
def vndb_list_stays():
    """A scan that outlives its test would ask for VNDB's list, and the next test would be blamed for it.

    This holds between two tests too, so it is not taken back after each of them. It ends with the tests
    in this folder: others that run in the same process need the real one."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(VNDBScanner, "sync_vndb_snapshot", lambda *_a, **_kw: False)
        yield


@pytest.fixture
def real_vndb_list(vndb_list_stays, monkeypatch):
    """The test answers as VNDB itself."""
    monkeypatch.setattr(VNDBScanner, "sync_vndb_snapshot", _REAL_SYNC)


@pytest.fixture(autouse=True)
def screen_of_the_deck(monkeypatch):
    """The screen of the offscreen platform is 800 x 800, where no window of Furokuya fits."""
    monkeypatch.setattr("furokuya.qt.app.screen_size", lambda _app: (1280, 800))


@pytest.fixture
def empty(screen_of_the_deck):
    """One window, shown, and closed again afterwards."""
    from tests.qt.helpers import close, opened

    window = opened()
    yield window
    close(window)


@pytest.fixture(autouse=True)
def qt_faults():
    """A QML warning or a slot exception fails the test.

    A test that wants a slot exception clears this list before it returns.
    """
    errors.clear_qml_warnings()
    caught: list = []
    stop = errors.listen(caught.append)
    yield caught
    stop()
    assert not caught, caught
    assert not errors.qml_warnings(), errors.qml_warnings()
