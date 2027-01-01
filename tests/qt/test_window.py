"""The empty window, and the controls on the page that shows them all."""

from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtCore import QPointF, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QFont, QFontDatabase, QFontInfo, QGuiApplication
from PySide6.QtQml import QQmlComponent
from PySide6.QtTest import QTest

from furokuya.qt import app as qt_app
from furokuya.qt.icons import NAMES
from furokuya.qt.theme import (
    COLOR_BORDER_FOCUSED,
    COLOR_BORDER_FOCUSED_ON_LIGHT,
    COLOR_CANVAS,
    COLOR_HINT_BAR,
    COLOR_ON_PRIMARY,
    COLOR_ON_PRIMARY_DISABLED,
    COLOR_PRIMARY,
    COLOR_PRIMARY_HOVER,
)
from furokuya.steamos_helper import SteamOSHelper

from tests.qt.helpers import close, color_of, find, move_to, opened, seek, wait_until


@pytest.fixture
def gallery():
    """The window with a page over it that has every shared control in every state."""
    window = opened()
    component = QQmlComponent(window.engine, QUrl.fromLocalFile(str(Path(__file__).with_name("Gallery.qml"))))
    page = component.create(window.engine.rootContext())
    assert page is not None, component.errorString()
    page.setParent(window.window.contentItem())
    page.setParentItem(window.window.contentItem())
    yield window
    close(window)


@pytest.fixture
def empty():
    window = opened()
    yield window
    close(window)


def test_the_empty_window_is_the_canvas(empty):
    assert empty.window.title() == "Furokuya - Steam Deck & Linux Native"
    assert empty.app.applicationName() == "Furokuya"
    assert empty.app.desktopFileName() == "furokuya"  # install.sh writes furokuya.desktop
    image = empty.window.grabWindow()
    assert QColor(image.pixel(image.width() // 2, image.height() // 2)).name() == COLOR_CANVAS.lower()
    assert find(empty, "noticeLine").property("visible") is False
    assert "Zen Kaku Gothic New" in QFontDatabase.families()
    info = QFontInfo(QFont("Zen Kaku Gothic New", weight=QFont.Weight.Medium))
    assert "Zen Kaku" in info.family()


def _icon_center(icon) -> QColor:
    image = icon.pixmap(64, 64).toImage()
    return QColor(image.pixel(32, 32))


def test_the_window_shows_that_icon_at_64_pixels(tmp_path, monkeypatch):
    red = tmp_path / "red.png"
    Image.new("RGBA", (32, 48), (220, 10, 10, 255)).save(red)
    monkeypatch.setattr(qt_app, "_icon_candidates", lambda: [red])
    window = opened()
    try:
        icon = window.app.windowIcon()
        assert icon.isNull() is False
        pixmap = icon.pixmap(64, 64)
        assert pixmap.width() == 64
        assert pixmap.height() == 64
        color = QColor(pixmap.toImage().pixel(32, 32))
        assert color.red() > 200
        assert color.blue() < 40
    finally:
        close(window)


def test_the_first_icon_that_opens_is_used(tmp_path, monkeypatch):
    red = tmp_path / "red.png"
    blue = tmp_path / "blue.png"
    Image.new("RGBA", (8, 8), (220, 10, 10, 255)).save(red)
    Image.new("RGBA", (8, 8), (10, 10, 220, 255)).save(blue)
    missing = tmp_path / "missing.png"
    junk = tmp_path / "junk.png"
    junk.write_bytes(b"not a picture")

    monkeypatch.setattr(qt_app, "_icon_candidates", lambda: [missing, red, blue])
    color = _icon_center(qt_app.window_icon())
    assert color.red() > 200
    assert color.blue() < 40

    monkeypatch.setattr(qt_app, "_icon_candidates", lambda: [blue])
    color = _icon_center(qt_app.window_icon())
    assert color.blue() > 200
    assert color.red() < 40

    monkeypatch.setattr(qt_app, "_icon_candidates", lambda: [junk, blue])
    color = _icon_center(qt_app.window_icon())
    assert color.blue() > 200
    assert color.red() < 40

    monkeypatch.setattr(qt_app, "_icon_candidates", lambda: [])
    assert qt_app.window_icon() is None


def test_the_window_opens_without_an_icon(monkeypatch):
    monkeypatch.setattr(qt_app, "window_icon", lambda: None)
    window = opened()
    try:
        assert window.app.windowIcon().isNull()
    finally:
        close(window)


def test_offscreen_opens_at_the_compact_size(empty):
    assert empty.window.width() == 1000
    assert empty.window.height() == 610
    assert empty.window.minimumWidth() == 760
    assert empty.window.minimumHeight() == 480


def test_game_mode_opens_at_the_deck_size(monkeypatch):
    monkeypatch.setattr(SteamOSHelper, "is_game_mode", staticmethod(lambda: True))
    window = opened()
    try:
        assert window.window.width() == 1280
        assert window.window.height() == 800
        frame = window.window.framePosition()
        assert frame.x() == 0
        assert frame.y() == 0
    finally:
        close(window)


def test_buttons_use_the_theme_and_are_tall_enough(gallery):
    assert color_of(find(gallery, "btnPrimaryFace")) == COLOR_PRIMARY.lower()
    assert color_of(find(gallery, "btnPrimaryHoverFace")) == COLOR_PRIMARY_HOVER.lower()
    assert color_of(find(gallery, "btnPrimaryPressedFace")) == COLOR_PRIMARY_HOVER.lower()
    assert find(gallery, "btnPrimary").property("inkColor")
    assert QColor(find(gallery, "btnPrimary").property("inkColor")).name() == COLOR_ON_PRIMARY.lower()
    disabled = find(gallery, "btnPrimaryDisabled")
    assert QColor(disabled.property("inkColor")).name() == COLOR_ON_PRIMARY_DISABLED.lower()
    assert disabled.height() >= 44
    focused = find(gallery, "btnPlainFocused")
    assert focused.property("ringShown") is True
    assert find(gallery, "btnOutline").property("edgeWidth") == 2
    for name in ("btnPlain", "btnSelected", "btnDanger", "btnOutline", "btnStrip"):
        assert find(gallery, name).height() >= 44


def test_a_button_takes_focus(gallery):
    button = find(gallery, "btnPrimary")
    button.forceActiveFocus()
    wait_until(lambda: button.property("ringShown") is True)


def test_a_button_that_does_not_hover_keeps_its_resting_colour(gallery):
    button = find(gallery, "btnPlain")
    face = find(gallery, "btnPlainFace")
    before = color_of(face)
    button.setProperty("hoverEnabled", False)
    move_to(button)
    assert button.property("hovered") is False
    assert color_of(face) == before


def test_the_pointer_paints_the_hover_colour(gallery):
    button = find(gallery, "btnPrimary")
    face = find(gallery, "btnPrimaryFace")
    assert color_of(face) == COLOR_PRIMARY.lower()
    try:
        move_to(button)
        wait_until(lambda: color_of(face) == COLOR_PRIMARY_HOVER.lower())
        point = button.mapToScene(QPointF(button.width() / 2, button.height() / 2)).toPoint()
        QTest.mousePress(button.window(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point, 0)
        wait_until(lambda: button.property("pressed") is True)
        assert color_of(face) == COLOR_PRIMARY_HOVER.lower()
        QTest.mouseRelease(button.window(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point, 0)
        disabled = find(gallery, "btnPrimaryDisabled")
        disabled_face = find(gallery, "btnPrimaryDisabledFace")
        before = color_of(disabled_face)
        move_to(disabled)
        QGuiApplication.processEvents()
        assert disabled.property("showHover") is False
        assert color_of(disabled_face) == before
    finally:
        move_to(button, 0, 0)
        wait_until(lambda: color_of(face) == COLOR_PRIMARY.lower())


def test_a_light_button_keeps_a_dark_ring_when_hovered(gallery):
    for name in ("btnPrimaryHover", "btnSelectedHover", "btnPrimaryPressed", "btnOutlineHover"):
        assert QColor(find(gallery, name).property("ringColor")).name() == COLOR_BORDER_FOCUSED_ON_LIGHT.lower()
    for name in ("btnDangerHover", "btnPlainFocused"):
        assert QColor(find(gallery, name).property("ringColor")).name() == COLOR_BORDER_FOCUSED.lower()
    button = find(gallery, "btnPrimary")
    button.forceActiveFocus()
    move_to(button)
    try:
        wait_until(lambda: button.property("ringShown") is True)
        wait_until(lambda: color_of(find(gallery, "btnPrimaryFace")) == COLOR_PRIMARY_HOVER.lower())
        assert QColor(button.property("ringColor")).name() == COLOR_BORDER_FOCUSED_ON_LIGHT.lower()
    finally:
        move_to(button, 0, 0)


def test_progress(gallery):
    fill = find(gallery, "progressPartialFill")
    assert fill.parent().property("value") == pytest.approx(0.45) or abs(fill.width() / 280 - 0.45) < 0.05
    assert color_of(fill) == COLOR_PRIMARY.lower()
    assert color_of(find(gallery, "progressEmptyTrack")) == COLOR_HINT_BAR.lower()
    assert find(gallery, "progressEmptyFill").width() == 0
    assert abs(fill.width() / 280 - 0.45) < 0.05
    assert find(gallery, "japanese").property("text") == "付録屋"


def test_every_icon_can_be_drawn(gallery):
    find(gallery, "gallery").setProperty("iconNames", list(NAMES))
    for name in NAMES:
        wait_until(lambda name=name: seek(gallery, f"icon{name}") is not None)
    assert "search" in NAMES


def test_the_title_bar_closes_an_idle_window(empty):
    empty.window.close()
    wait_until(lambda: empty.host.closed and empty.window.isVisible() is False)


def test_the_title_bar_waits_for_a_job(empty):
    from furokuya.qt.jobs import Job

    empty.host._job = Job("Patching Sample VN")
    empty.window.close()
    wait_until(lambda: seek(empty, "dialogTitle") is not None)
    assert find(empty, "dialogTitle").property("text") == "A job is still running"
    assert empty.window.isVisible() is True
    assert empty.host.closed is False
    assert empty.host._close_requested is False
    assert "Patching Sample VN" in find(empty, "dialogBody").property("text")


def test_later_steps_are_a_notice_until_they_are_wired(empty, monkeypatch, tmp_path):
    monkeypatch.setattr("furokuya.steam_guard.pending_file", lambda share_dir=None: tmp_path / "pending.json")
    empty.host._input.app_focused = True
    empty.host._handle_pad_action("UP")
    assert empty.host.input.focusItem == "chipAll"
    empty.host.schedule_first_scan()
    wait_until(lambda: empty.host._empty_folder)
    assert find(empty, "statusText").property("text") == ""
    assert find(empty, "noticeLine").property("visible") is False
    empty.host._handle_pad_action("UP")
    assert find(empty, "statusText").property("text") == ""
    empty.host._steam_gate_busy = True
    empty.host.requestClose()
    wait_until(lambda: seek(empty, "dialogTitle") is not None)
    assert find(empty, "dialogTitle").property("text") == "A Steam change is not done yet"
    assert empty.host.closed is False


def test_a_planned_call_leaves_no_timer_behind(empty):
    host, seen = empty.host, []
    before = len(host.findChildren(QTimer))
    for _ in range(20):
        host.after(0, lambda: seen.append(1))
    wait_until(lambda: len(seen) == 20 and len(host.findChildren(QTimer)) <= before)
