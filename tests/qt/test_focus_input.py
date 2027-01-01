"""The pad, the keyboard and the pointer on the library and its bar."""

import os
import threading

import pytest
import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent, QMetaObject, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QGuiApplication, QKeyEvent, QWheelEvent, QWindow
from PySide6.QtQml import QQmlComponent, QQmlEngine
from PySide6.QtTest import QTest

from furokuya import controller_manager as cm
from furokuya.controller_manager import PLAYSTATION
from furokuya.qt import outside
from furokuya.qt.input import WheelSpeed, _entry
from furokuya.qt.navigation import PAD_ECHO_S, SCROLL_STEPS, WHEEL_FASTEST, WHEEL_ROW, WHEEL_STEPS
from furokuya.qt.theme import COLOR_WARNING
from furokuya.steamos_helper import SteamOSHelper
from tests.qt.helpers import click, close, find, keep_pad, opened, press_key, type_text, wait_until
from tests.qt.test_library_use import PATCHED, filled, games


def many_games(window, monkeypatch, tmp_path, count=60):
    """A library that is longer than the window."""
    specs = [{"id": str(900001 + number), "title": f"Sample {number:02d}", "path": str(tmp_path)} for number in range(count)]
    filled(window, monkeypatch, tmp_path, specs)
    flick = find(window, "libraryContent")
    wait_until(lambda: flick.height() > 40 and flick.property("contentHeight") > 2 * flick.height())
    return flick


def hint_button(window):
    return window.host.shell._hints._rows[0]["button"]


def _wheel(
    point: QPointF, angle_y: int = -120, pixel_y: int = 0, phase: Qt.ScrollPhase = Qt.ScrollPhase.NoScrollPhase
) -> QWheelEvent:
    return QWheelEvent(
        point,
        point,
        QPoint(0, pixel_y),
        QPoint(0, angle_y),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        phase,
        False,
    )


def _press(window, key, text="", modifiers=Qt.KeyboardModifier.NoModifier) -> bool:
    window.window.requestActivate()
    QGuiApplication.processEvents()
    return window.host._input.filter(window.window, QKeyEvent(QEvent.Type.KeyPress, key, modifiers, text))


def test_directions_walk_the_rows_and_the_ring_follows_a_key(empty):
    assert empty.host.input.showsRing is False
    press_key(empty, Qt.Key.Key_Down)
    assert empty.host.input.focusName == "filter all" and empty.host.input.focusItem == "chipAll"
    assert empty.host.input.zone == "HEADER"
    assert empty.host.input.showsRing is True
    press_key(empty, Qt.Key.Key_Right)
    press_key(empty, Qt.Key.Key_Right)
    assert empty.host.input.focusName == "filter patched" and empty.host.input.focusItem == "chipPatched"
    assert empty.host.shell._hint_rows[0] == ("A", "Select")
    press_key(empty, Qt.Key.Key_Escape)
    assert empty.host.input.zone == "LIBRARY"
    assert empty.host.shell._hint_rows[0] == ("A", "Open")


def test_the_pad_is_ignored_until_the_window_has_the_focus(empty):
    keep_pad(empty)
    empty.host._input.app_focused = False
    empty.host._handle_pad_action("DOWN")
    assert empty.host.input.zone == "LIBRARY"
    empty.host._input.app_focused = True
    empty.host._handle_pad_action("DOWN")
    assert empty.host.input.focusName == "filter all"


def test_a_listener_callback_arrives_on_the_window_thread(empty):
    keep_pad(empty)

    def poke():
        empty.host.controller_manager.action_callback("DOWN")

    threading.Thread(target=poke).start()
    wait_until(lambda: empty.host.input.focusName == "filter all")


def test_held_directions_do_not_run_on_after_the_release(empty):
    keep_pad(empty)
    queued = empty.host._gui_queue
    for _ in range(4):
        queued.put((empty.host._handle_pad_action, ("DOWN",), {}))
    queued.put((empty.host._handle_pad_action, ("RIGHT",), {}))
    queued.put((empty.host._handle_pad_action, ("RIGHT",), {}))
    empty.host._process_gui_queue()
    assert empty.host.input.focusName == "filter ready"


def test_a_key_just_after_a_pad_press_still_acts_and_keeps_the_pad_hints(empty, monkeypatch):
    keep_pad(empty)
    empty.host._handle_pad_action("DOWN")
    assert empty.host.input.focusName == "filter all"
    assert hint_button(empty) == "A"
    press_key(empty, Qt.Key.Key_Right)
    assert empty.host.input.focusName == "filter ready"
    assert hint_button(empty) == "A"
    monkeypatch.setattr("furokuya.qt.input.PAD_ECHO_S", 0)
    assert PAD_ECHO_S == 0.5
    empty.host._input.took(False)
    assert hint_button(empty) == "Enter"


def test_game_mode_and_a_dualsense_name_the_pad(empty, monkeypatch):
    monkeypatch.setattr(SteamOSHelper, "is_game_mode", lambda *args: True)
    empty.host.refresh_hints()
    assert hint_button(empty) == "A"
    monkeypatch.setattr(SteamOSHelper, "is_game_mode", lambda *args: False)
    empty.host._pad_in_hand = False
    empty.host.refresh_hints()
    assert hint_button(empty) == "Enter"
    empty.host.controller_manager.pad_brand = PLAYSTATION
    empty.host._input.took(True)
    assert hint_button(empty) == "Cross"


def test_plugging_a_pad_in_renames_the_hints_from_the_first_press(tmp_path, monkeypatch):
    folder = tmp_path / "pads"
    folder.mkdir()
    monkeypatch.setattr(cm.GamepadControllerManager, "JOYSTICK_GLOB", str(folder / "js*"))
    monkeypatch.setattr(cm, "HOTPLUG_INTERVAL", 0.05)
    window = opened()
    keepers = {}
    try:
        keep_pad(window)
        assert hint_button(window) == "Enter"
        os.mkfifo(folder / "js0")
        keepers["js0"] = os.open(folder / "js0", os.O_RDWR | os.O_NONBLOCK)
        wait_until(lambda: window.host.controller_manager.pad_connected)
        assert hint_button(window) == "Enter"
        window.host._handle_pad_action("DOWN")
        assert hint_button(window) == "A"
        window.host.controller_manager.set_active(False)
        assert window.host.controller_manager.has_device() is False
        assert window.host.controller_manager.pad_connected is True
        assert hint_button(window) == "A"
        window.host.controller_manager.set_active(True)
        os.unlink(folder / "js0")
        os.close(keepers.pop("js0"))
        wait_until(lambda: hint_button(window) == "Enter")
    finally:
        for fd in keepers.values():
            os.close(fd)
        close(window)


def test_typed_text_stays_in_the_field_and_escape_leaves_it(empty, monkeypatch):
    shown = []
    hidden = []
    monkeypatch.setattr(SteamOSHelper, "show_onscreen_keyboard", lambda: shown.append("show"))
    monkeypatch.setattr(SteamOSHelper, "hide_onscreen_keyboard", lambda: hidden.append("hide"))
    empty.host.handleAction("SEARCH")
    wait_until(lambda: find(empty, "searchField").hasActiveFocus())
    assert shown == ["show"]
    type_text(empty, "Hi")
    press_key(empty, Qt.Key.Key_Left)
    type_text(empty, "x")
    assert empty.host.shell.searchText == "Hxi"
    assert empty.host.input.focusName == "search"
    press_key(empty, Qt.Key.Key_Down)
    assert empty.host.input.focusName != "search"
    assert empty.host.shell.searchText == "Hxi"
    wait_until(lambda: not find(empty, "searchField").hasActiveFocus())
    # Moving onto the field is not typing, so no keyboard comes up for it.
    empty.host._input._load()
    empty.host._input.screen.focus_on("search")
    empty.host._input.publish(scroll=True, mark=True)
    assert empty.host.input.focusName == "search" and shown == ["show"]
    empty.host.handleAction("SELECT")
    wait_until(lambda: find(empty, "searchField").hasActiveFocus())
    press_key(empty, Qt.Key.Key_Escape)
    assert empty.host.shell.searchText == ""
    assert empty.host.input.zone == "HEADER"
    press_key(empty, Qt.Key.Key_Escape)
    assert empty.host.input.zone == "LIBRARY"
    assert hidden


def test_ctrl_f_opens_search_and_back_clears_it_before_leaving(empty, monkeypatch):
    monkeypatch.setattr(SteamOSHelper, "show_onscreen_keyboard", lambda: None)
    monkeypatch.setattr(SteamOSHelper, "hide_onscreen_keyboard", lambda: None)
    target = empty.window
    QCoreApplication.sendEvent(
        target,
        QKeyEvent(
            QEvent.Type.KeyPress,
            Qt.Key.Key_F,
            Qt.KeyboardModifier.ControlModifier,
            "f",
        ),
    )
    wait_until(lambda: empty.host.shell.searchShown and empty.host.input.focusName == "search")
    empty.host.shell.setSearchText("Sample")
    empty.host.handleAction("BACK")
    assert empty.host.shell.searchText == ""
    assert empty.host.input.zone == "HEADER"
    empty.host.handleAction("BACK")
    assert empty.host.input.zone == "LIBRARY"



def test_a_click_does_not_draw_the_ring(empty):
    click(find(empty, "chipReady"))
    assert empty.host.shell.filter == "ready"
    assert empty.host.input.showsRing is False


def test_the_pointer_rests_on_a_card_and_not_on_a_button(empty, monkeypatch, tmp_path):
    opened_pages = []
    window = filled(empty, monkeypatch, tmp_path, games(tmp_path))
    monkeypatch.setattr(window.host.library, "press_card", opened_pages.append)
    window.host._input._point_timer.setInterval(0)
    window.host.input.pointAt("card" + PATCHED)
    wait_until(lambda: window.host.input.focusItem == "card" + PATCHED and window.host.input.showsRing)
    window.host.input.pointAt("chipAll")
    wait_until(lambda: not window.host._input._point_timer.isActive())
    assert window.host.input.focusItem == "card" + PATCHED and opened_pages == []


def test_moving_scrolls_the_list_and_back_does_not(empty, monkeypatch, tmp_path):
    flick = many_games(empty, monkeypatch, tmp_path)
    for _ in range(4):
        empty.host.handleAction("DOWN")
    assert empty.host.input.zone == "LIBRARY"
    wait_until(lambda: flick.property("contentY") > 20 and not find(empty, "glide").property("running"))
    place = flick.property("contentY")
    empty.host._input.publish(scroll=False, mark=True)
    empty.host.handleAction("BACK")
    for _ in range(3):
        empty.window.grabWindow()
        QGuiApplication.processEvents()
    assert empty.host.input.zone == "LIBRARY"
    assert flick.property("contentY") == place


def test_the_wheel_does_nothing_when_the_library_already_fits(empty):
    flick = find(empty, "libraryContent")
    wait_until(lambda: flick.height() > 40)
    event = QWheelEvent(
        QPointF(20, 80),
        QPointF(20, 80),
        QPoint(0, 0),
        QPoint(0, -120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    assert empty.host._input.filter(empty.window, event) is True
    assert flick.property("contentY") == 0


def test_the_header_is_one_row_and_select_presses_the_focused_control(empty, monkeypatch):
    saved = []
    monkeypatch.setattr(empty.host.config_manager, "update_and_save", lambda data: saved.append(dict(data)))
    assert empty.host.shell._hint_rows[0] == ("A", "Open")
    empty.host.handleAction("DOWN")
    assert empty.host.input.focusItem == "chipAll"
    assert empty.host.input.showsRing is True
    assert empty.host.shell._hint_rows[:4] == [
        ("A", "Select"),
        ("B", "Back"),
        ("Y", "Search"),
        ("L1 R1", "Filter"),
    ]
    empty.host.handleAction("NEXT_TAB")
    assert empty.host.shell.filter == "ready"
    assert empty.host.input.focusName == "filter ready"
    empty.host._input.screen.focus_on("sort")
    empty.host.handleAction("SELECT")
    assert empty.host.shell.sortValue == "Z-A"
    assert saved == [{"library_sort": "Z-A"}]
    assert empty.host.shell.sortOpen is False
    empty.host.handleAction("RIGHT")
    empty.host.handleAction("RIGHT")
    assert empty.host.input.focusName == "scan"
    empty.host.handleAction("SELECT")
    assert empty.host._empty_folder is True
    assert empty.host.status.message == ""


def test_quick_action_notices_and_the_empty_library(empty):
    empty.host.handleAction("QUICK_ACTION")
    empty.host.handleAction("SCAN")
    assert empty.host.status.message == ""
    assert empty.host._empty_folder is True
    empty.host.pages.openGame("900001", "Sample VN")
    empty.host.handleAction("QUICK_ACTION")
    empty.host.handleAction("NEXT_TAB")
    # X has nothing to do on the page of a game, and this one has no other parts.
    assert empty.host.status.message == ""
    assert empty.host.pages.gameAppId == "900001"
    empty.host.handleAction("BACK")
    assert empty.host.pages.gameOpen is False
    empty.host.handleAction("SELECT")
    # The scan already showed the page, so Select presses Choose folder.
    assert [page.title for page in empty.host._open_overlays] == ["Where are your patches?"]


def test_select_before_the_first_page_is_there_does_nothing(empty):
    empty.host.pages.setEmptyFolder(True)
    empty.host.handleAction("SELECT")
    assert empty.host._open_overlays == [] and empty.host.status.message == ""
    assert not empty.host.pages.gameOpen and not empty.host.pages.settingsOpen


def test_a_notice_under_an_empty_folder_is_dismissed(empty):
    empty.host.pages.setEmptyFolder(True)
    empty.host.set_notice("The patch failed.", COLOR_WARNING)
    wait_until(lambda: empty.host.status.stripVisible and empty.host.status.stripAction == "Dismiss")
    assert empty.host.shell._hint_rows == [("A", "Select")]
    empty.host.handleAction("DOWN")
    assert empty.host.input.zone == "NOTICE"
    assert empty.host.input.focusName == "problem"
    assert empty.host.shell._hint_rows == [("A", "Dismiss"), ("B", "Back")]
    empty.host.handleAction("SELECT")
    assert empty.host.status.stripVisible is False
    assert empty.host.status.message == "The patch failed."


def test_typed_keys_do_not_press_a_control_and_enter_still_does(empty):
    empty.host.pages.openGame("900001", "Sample VN")
    wait_until(lambda: find(empty, "gameBack").hasActiveFocus())
    for key, text in (
        (Qt.Key.Key_Space, " "),
        (Qt.Key.Key_X, "x"),
        (Qt.Key.Key_1, "1"),
        (Qt.Key.Key_Backspace, ""),
    ):
        assert _press(empty, key, text) is True
        assert empty.host.pages.gameOpen is True
    page = empty.host.game_page
    page.focus_index = page._names().index("details")
    assert _press(empty, Qt.Key.Key_Return) is True
    assert page.view.value("left") == "details"
    assert _press(empty, Qt.Key.Key_Escape) is True
    assert empty.host.pages.gameOpen is False


def test_letters_on_the_library_do_not_move_or_open_search(empty):
    empty.host.handleAction("DOWN")
    assert empty.host.input.focusName == "filter all"
    for key, text in ((Qt.Key.Key_A, "a"), (Qt.Key.Key_Space, " "), (Qt.Key.Key_5, "5"), (Qt.Key.Key_Minus, "-")):
        assert _press(empty, key, text) is True
    assert empty.host.input.focusName == "filter all"
    assert empty.host.input.zone == "HEADER"
    assert empty.host.shell.searchShown is False


def test_a_keypad_arrow_moves_and_keypad_enter_selects(empty):
    empty.host.handleAction("DOWN")
    assert _press(empty, Qt.Key.Key_Right, modifiers=Qt.KeyboardModifier.KeypadModifier) is True
    assert empty.host.input.focusName == "filter ready"
    assert _press(empty, Qt.Key.Key_Enter, modifiers=Qt.KeyboardModifier.KeypadModifier) is True
    assert empty.host.shell.filter == "ready"


def test_ctrl_f_inside_the_search_field_stays_there(empty, monkeypatch):
    shown = []
    monkeypatch.setattr(SteamOSHelper, "show_onscreen_keyboard", lambda: shown.append("show"))
    empty.host.shell.focusSearch()
    wait_until(lambda: find(empty, "searchField").hasActiveFocus())
    empty.host.shell.setSearchText("Sample")
    empty.host.shell._search_osk_at = None
    assert _press(empty, Qt.Key.Key_F, "f", Qt.KeyboardModifier.ControlModifier) is False
    assert shown == ["show"]
    assert empty.host.shell.searchText == "Sample"
    assert find(empty, "searchField").hasActiveFocus()
    assert empty.host.input.focusName == "search"


def test_enter_in_search_keeps_the_text_and_does_not_scroll(empty, monkeypatch):
    hidden = []
    monkeypatch.setattr(SteamOSHelper, "hide_onscreen_keyboard", lambda: hidden.append("hide"))
    monkeypatch.setattr(SteamOSHelper, "show_onscreen_keyboard", lambda: None)
    empty.host.pages.libraryContentHeight = 4000
    flick = find(empty, "libraryContent")
    empty.host.shell.focusSearch()
    wait_until(lambda: find(empty, "searchField").hasActiveFocus())
    empty.host.shell.setSearchText("Sample")
    flick.setProperty("contentY", 40)
    wait_until(lambda: flick.property("contentY") == 40)
    press_key(empty, Qt.Key.Key_Return)
    assert empty.host.shell.searchText == "Sample"
    assert empty.host.input.zone == "LIBRARY"
    assert hidden == ["hide"]
    assert flick.property("contentY") == 40
    assert find(empty, "searchField").hasActiveFocus() is False


def test_a_scroll_press_moves_the_library_by_three_tenths_of_it(empty, monkeypatch, tmp_path):
    flick = many_games(empty, monkeypatch, tmp_path)
    empty.host.handleAction("SCROLL_DOWN")
    wait_until(lambda: abs(flick.property("contentY") - empty.host.pages.library_view_height / 10 * SCROLL_STEPS) < 1)


def _notch(app) -> float:
    """How far a single notch moves the library."""
    return max(app.host.pages.library_view_height / 10 * WHEEL_STEPS, WHEEL_ROW * app.host.library.cellHeight)


def _long_library(app):
    flick = find(app, "libraryContent")
    app.host.pages.libraryContentHeight = 4000
    wait_until(lambda: app.host.pages.library_view_height > 40 and flick.height() > 40)
    return flick


def _rest(app) -> None:
    """The wheel stood still for a while."""
    app.host._input._wheel_speed = WheelSpeed()


def test_a_fine_wheel_ends_where_one_notch_does(empty):
    """Eight events of 15 and one of 120 are the same notch."""
    flick = _long_library(empty)
    point = QPointF(20, 80)
    assert empty.host._input.filter(empty.window, _wheel(point, angle_y=-120)) is True
    wait_until(lambda: abs(flick.property("contentY") - _notch(empty)) < 1)
    assert _notch(empty) > 100
    flick.setProperty("contentY", 0)
    _rest(empty)
    for _ in range(8):
        assert empty.host._input.filter(empty.window, _wheel(point, angle_y=-15)) is True
    wait_until(lambda: abs(flick.property("contentY") - _notch(empty)) < 1)


def test_a_touchpad_moves_the_list_with_the_finger(empty):
    flick = _long_library(empty)
    event = _wheel(QPointF(20, 80), angle_y=-120, pixel_y=-36, phase=Qt.ScrollPhase.ScrollUpdate)
    assert empty.host._input.filter(empty.window, event) is True
    wait_until(lambda: abs(flick.property("contentY") - 36) < 1)


def test_the_few_pixels_x11_reports_for_a_wheel_do_not_count(empty):
    """A notch says 15 px there. Going that far took ten notches for one row of covers."""
    flick = _long_library(empty)
    assert empty.host._input.filter(empty.window, _wheel(QPointF(20, 80), angle_y=-120, pixel_y=-15)) is True
    wait_until(lambda: abs(flick.property("contentY") - _notch(empty)) < 1)


def test_quick_notches_add_up_and_go_further(empty):
    flick = _long_library(empty)
    for _ in range(4):
        empty.host._input.filter(empty.window, _wheel(QPointF(20, 80)))
    wait_until(lambda: flick.property("contentY") > 4.5 * _notch(empty))


def test_a_wheel_that_turns_slowly_or_back_goes_one_notch():
    speed = WheelSpeed()
    assert speed(3, 0.0) == 3
    assert speed(3, 1.0) == 3
    assert speed(3, 1.1) == 4.5
    assert speed(-3, 1.15) == -3
    for step in range(30):
        far = speed(-3, 1.2 + step / 100)
    assert far == -3 * WHEEL_FASTEST


def test_moving_the_bar_ends_the_movement_of_the_wheel(empty):
    flick = _long_library(empty)
    empty.host._input.filter(empty.window, _wheel(QPointF(20, 80)))
    wait_until(lambda: flick.property("contentY") > 5)
    flick.setProperty("contentY", 1000)
    for _ in range(5):
        empty.window.grabWindow()
        QGuiApplication.processEvents()
    assert flick.property("contentY") == 1000


def test_a_fine_wheel_moves_a_long_dialog_as_far_as_one_notch(empty):
    from furokuya.qt import dialogs

    body = "\n".join(f"Line {number} of the notes for Sample VN." for number in range(80))
    dialogs.confirm(empty.host, "Please note", body, lambda _answer: None, yes_text="Keep", no_text="Cancel")
    dialog = empty.host.dialogs.top()
    text = find(empty, "dialogBody")
    wait_until(lambda: dialog.scrolls_now and abs(dialog.content_height - text.implicitHeight()) < 1)
    point = QPointF(20, 200)
    assert empty.host._input.filter(empty.window, _wheel(point, angle_y=-120)) is True
    one = dialog.scroll_y
    assert one > 1
    assert empty.host._input.filter(empty.window, _wheel(point, angle_y=120)) is True
    assert dialog.scroll_y < 1
    _rest(empty)
    for _ in range(8):
        empty.host._input.filter(empty.window, _wheel(point, angle_y=-15))
    assert abs(dialog.scroll_y - one) < 1


def test_the_pads_close_when_another_window_has_the_focus(empty, monkeypatch):
    """With the focus comes a look at what another Furokuya did in the meantime."""
    real = empty.host.controller_manager
    calls, looked = [], []
    monkeypatch.setattr(outside, "check", looked.append)

    class Pads:
        def set_active(self, active):
            calls.append(bool(active))

        def stop(self):
            real.stop()

    empty.host.controller_manager = Pads()
    other = QWindow()
    other.resize(320, 200)
    try:
        empty.window.requestActivate()
        QGuiApplication.processEvents()
        calls.clear()
        other.show()
        other.requestActivate()
        QGuiApplication.processEvents()
        wait_until(lambda: calls and calls[-1] is False)
        assert empty.window.isActive() is False
        looked.clear()
        empty.window.requestActivate()
        QGuiApplication.processEvents()
        wait_until(lambda: calls[-1] is True)
        assert empty.window.isActive() is True and looked == [empty.host]
    finally:
        other.close()
        empty.host.controller_manager = real


def test_the_wheel_scrolls_the_library_and_not_the_header(empty):
    flick = find(empty, "libraryContent")
    empty.host.pages.libraryContentHeight = 4000
    wait_until(lambda: empty.host.pages.library_view_height > 40 and flick.height() > 40)
    assert empty.host._input.filter(empty.window, _wheel(QPointF(20, 4))) is False
    assert flick.property("contentY") == 0
    assert empty.host._input.filter(empty.window, _wheel(QPointF(20, 80))) is True
    wait_until(lambda: abs(flick.property("contentY") - _notch(empty)) < 1)


def test_settings_and_a_game_do_not_scroll_the_library_under_them(empty):
    flick = find(empty, "libraryContent")
    empty.host.pages.libraryContentHeight = 4000
    wait_until(lambda: flick.height() > 40)
    empty.host.pages.openSettings()
    empty.host.handleAction("SCROLL_DOWN")
    assert flick.property("contentY") == 0
    assert empty.host._input.filter(empty.window, _wheel(QPointF(30, 20))) is True
    assert flick.property("contentY") == 0
    empty.host.pages.close_settings()
    empty.host.pages.openGame("900001", "Sample VN")
    wait_until(lambda: empty.host.pages.gameOpen)
    empty.host.handleAction("SCROLL_DOWN")
    assert empty.host._input.filter(empty.window, _wheel(QPointF(30, 80))) is True
    assert flick.property("contentY") == 0


def test_the_scroll_bar_moves_the_library(empty, monkeypatch, tmp_path):
    flick = many_games(empty, monkeypatch, tmp_path)
    bar = find(empty, "posterBar")
    point = bar.mapToScene(QPointF(bar.width() / 2, bar.height() * 0.8)).toPoint()
    empty.window.requestActivate()
    QTest.mousePress(empty.window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point, 0)
    QTest.mouseRelease(empty.window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point, 0)
    assert not empty.host.pages.gameOpen
    assert flick.property("contentY") > 0


@pytest.mark.parametrize("control, typed_in", [
    ("TextInput", True), ("TextEdit", True), ("TextField", True), ("TextArea", True),
    ("Item", False), ("Text", False), ("Button", False),
])
def test_a_field_is_known_without_keeping_anything_of_it(control, typed_in):
    """PySide keeps what ``metaObject()`` gives. After the item is gone it answered for another one."""
    engine = QQmlEngine()
    component = QQmlComponent(engine)
    # The property gives the item a class of its own, as the fields of the app have.
    component.setData(
        f"import QtQuick\nimport QtQuick.Controls.Basic\n{control} {{ property int own: 1 }}".encode(), QUrl())
    item = component.create()

    def kept():
        return sum(type(one) is QMetaObject for one in shiboken6.getAllValidWrappers())

    before = kept()
    assert _entry(item) is typed_in
    assert kept() == before
