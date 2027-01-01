"""Open the Qt window the way the old tests open theirs: no scan, no network, no Steam."""

import time
from unittest.mock import MagicMock, patch

import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent, QObject, QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QHoverEvent, QKeyEvent, QMouseEvent
from PySide6.QtTest import QTest

from furokuya.qt.app import open_window, shutdown
from furokuya.qt.window import Host


def wait_until(done, timeout: float = 30.0) -> None:
    """Run the window until ``done()`` is true. Fails when that takes too long."""
    application = QGuiApplication.instance()
    end = time.monotonic() + timeout
    while not done():
        if time.monotonic() >= end:
            raise AssertionError("timed out")
        application.processEvents()
        time.sleep(0.01)


def opened(*, opening: bool = False, **kwargs):
    """The window, shown, with nothing scanning.

    The opening picture is up until the library is drawn. A test that is not about
    that picture closes it, as the old helper did, so a click reaches the page.

    Half a second after the start the window asks for the focus. That would take it from
    another window in the middle of a test, so here it is only noted.
    """
    asked = MagicMock()
    with patch.object(Host, "_ensure_game_mode_focus", asked):
        window = open_window(**kwargs)
    window.host.focus_asked = asked
    wait_until(lambda: window.window.isVisible() and window.window.width() > 0)
    shade = getattr(window.host, "opening", None)
    if shade is not None and shade.shown and not opening:
        shade.close()
        wait_until(lambda: not shade.shown)
    # The cover grid is given its height on the first polish. A scroll set before
    # that polish is put back at the top once the grid has a size.
    flick = seek(window, "libraryContent")
    if flick is not None:
        wait_until(lambda: flick.height() > 40)
    return window


def answers(host, monkeypatch) -> list:
    """What the workers of a game's page looked up, by name, as it arrives. What came last may still have to be shown."""
    arrived, send = [], host.to_window.send

    def noted(signal, *args):
        heard = send(signal, *args)
        if signal == host.game_page._found:
            arrived.append(args[1])
        return heard

    monkeypatch.setattr(host.to_window, "send", noted)
    return arrived


def close(window) -> None:
    host = window.host
    shutdown(window)
    # Qt holds on to what its signals call, and that holds on to the window. It would stay in memory for all later tests.
    if host is not None and shiboken6.isValid(host):
        shiboken6.delete(host)


def _find_visual(item, name: str):
    """Repeater delegates are drawn, but they are not QObject children, so findChild misses them."""
    if item is None:
        return None
    if item.objectName() == name:
        return item
    for child in item.childItems():
        found = _find_visual(child, name)
        if found is not None:
            return found
    return None


def seek(window, name: str):
    """The named item, or None when it is not in the window yet."""
    item = window.window.findChild(QObject, name)
    if item is None:
        item = _find_visual(window.window.contentItem(), name)
    return item


def find(window, name: str):
    item = seek(window, name)
    assert item is not None, name
    return item


def color_of(item, prop: str = "color") -> str:
    return QColor(item.property(prop)).name()


def _scene_point(item, x=None, y=None) -> QPoint:
    if x is None:
        return item.mapToScene(QPointF(item.width() / 2, item.height() / 2)).toPoint()
    # QTest treats a null point as the centre of the window.
    if int(x) == 0 and int(y) == 0:
        return QPoint(1, 1)
    return QPoint(int(x), int(y))


def click(item) -> None:
    """Press and release on an active window.

    One ``mouseClick`` delivers the press and the release before the window handles
    the press. An inactive window swallows that press when the control takes focus,
    which the offscreen platform leaves the window as until something activates it.
    """
    window = item.window()
    window.requestActivate()
    QGuiApplication.processEvents()
    point = _scene_point(item)
    QTest.mousePress(window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point, 0)
    QTest.mouseRelease(window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point, 0)


def move_to(item, x=None, y=None) -> None:
    """Move the pointer onto ``item``, or to a window position when both coordinates are given.

    ``mouseMove`` does not hover a control from these tests. The hover event does,
    and only a control with ``hoverEnabled`` accepts it.
    """
    window = item.window()
    point = _scene_point(item, x, y)
    # A real pointer comes from somewhere. One that lies still does not select.
    before = QPointF(point.x() + 1, point.y())
    QCoreApplication.sendEvent(window, QHoverEvent(
        QEvent.Type.HoverMove, before, before, before, Qt.KeyboardModifier.NoModifier,
    ))
    local = QPointF(point)
    QTest.mouseMove(window, point, 0)
    QCoreApplication.sendEvent(window, QMouseEvent(
        QEvent.Type.MouseMove, local, local, Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
    ))
    QCoreApplication.sendEvent(window, QHoverEvent(
        QEvent.Type.HoverMove, local, local, local, Qt.KeyboardModifier.NoModifier,
    ))
    QGuiApplication.processEvents()


def press_key(window, key) -> None:
    """One key for the window, which gives it to the item that has the focus."""
    window.window.requestActivate()
    QGuiApplication.processEvents()
    QCoreApplication.sendEvent(window.window, QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier))
    QCoreApplication.sendEvent(window.window, QKeyEvent(QEvent.Type.KeyRelease, key, Qt.KeyboardModifier.NoModifier))
    QGuiApplication.processEvents()


def resize(window, width: int, height: int) -> None:
    """Ask for a size and wait until the window has it. A minimum larger than that is lowered first."""
    window.window.setMinimumWidth(min(width, window.window.minimumWidth()))
    window.window.setMinimumHeight(min(height, window.window.minimumHeight()))
    window.window.resize(width, height)
    wait_until(lambda: window.window.width() == width and window.window.height() == height)
    # The size is applied at once. The bars read it from a signal that is still queued.
    wait_until(lambda: window.host.shell.width == width and window.host.shell.height == height)


def type_text(window, text: str) -> None:
    """Key presses for the item that has focus. ``QTest.keyClicks`` only accepts a widget, and its window key ignores shift."""
    window.window.requestActivate()
    QGuiApplication.processEvents()
    target = window.window
    for char in text:
        key = getattr(Qt.Key, f"Key_{char.upper()}") if char.isalpha() else Qt.Key.Key_unknown
        modifier = Qt.KeyboardModifier.ShiftModifier if char.isupper() else Qt.KeyboardModifier.NoModifier
        QCoreApplication.sendEvent(target, QKeyEvent(QEvent.Type.KeyPress, key, modifier, char))
        QCoreApplication.sendEvent(window.window, QKeyEvent(QEvent.Type.KeyRelease, key, modifier, char))
        QGuiApplication.processEvents()


def page_rows(page) -> list:
    """What QML is given for each part of a page with a column, also out of sight."""
    return [part.row() for part in (*page._above, *page.view.parts)]


def page_says(page) -> str:
    """What stands on the right side of such a page, also out of sight."""
    found = (str(row.get(name) or "") for row in page_rows(page) for name in ("text", "above", "name", "below", "end"))
    return " ".join(filter(None, found)).replace("\n", " ")


def near(color, wanted, by: int = 11) -> bool:
    """A page that has just come in, or a picture that was stored as JPEG, may be a shade off."""
    return all(abs(one - other) <= by for one, other in zip(color, wanted))


def keep_pad(window):
    """The focus check must not drop a pad press while this test is still going."""
    walker = window.host._input
    try:
        walker._focus_timer.timeout.disconnect(walker.sync_pad)
    except (RuntimeError, TypeError):
        pass
    walker._focus_timer.stop()
    walker.app_focused = True
    manager = window.host.controller_manager
    if manager is not None and not manager.active:
        manager.set_active(True)
