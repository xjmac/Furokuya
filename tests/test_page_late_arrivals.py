"""What the page of a game learns after it was opened: a finger may be on its way to a button then.

A line that comes up below the strip moves the actions down. A click on a button that has just
moved, or that is new, does nothing for a moment; the others work at once.
"""

import threading
from unittest.mock import MagicMock

import customtkinter as ctk
import pytest

from tests._window import APP_ID, make_game, only_dialog, open_window, pump, show_library
from vnpatchmanager.controller_manager import ACTION_BACK, ACTION_DOWN, ACTION_SELECT
from vnpatchmanager.gui import dialogs
from vnpatchmanager.gui.app_window import SteamOSHelper
from vnpatchmanager.gui.scroll_focus import is_in_view, scroll_into_view
from vnpatchmanager.gui.views import game_detail_view
from vnpatchmanager.left_copies import LeftCopies
from vnpatchmanager.patch_execution import PatchExecutionEngine
from vnpatchmanager.vndb_scanner import VNDBScanner

COPIES = LeftCopies("Files moved out of the way", "Take out what you still need.", ".vnpm-moved-aside", 1, 6 * 1024)
LINE = "One older copy of this game's files takes up 6.0 KB."
STORY = "A story about a small town. " * 100
# The Deck in Game Mode, its desktop, and a small window.
SCREENS = {"game-mode": ("1280x800", True), "deck-desktop": ("1000x610", False), "small": ("800x520", False)}


@pytest.fixture
def late(monkeypatch):
    """What the page gets later: ``copies`` once ``measured`` is set, ``novel`` once ``answered`` is."""

    class Late:
        copies = [COPIES]
        novel = {"description": STORY}
        measured = threading.Event()
        answered = threading.Event()

    def after(event, name):
        assert event.wait(20)
        return getattr(Late, name)

    monkeypatch.setattr(game_detail_view, "find_left_copies", lambda _path: after(Late.measured, "copies"))
    monkeypatch.setattr(VNDBScanner, "details_outdated", lambda *_a: not Late.answered.is_set())
    monkeypatch.setattr(VNDBScanner, "load_details", lambda *_a: after(Late.answered, "novel"))
    yield Late
    Late.measured.set()
    Late.answered.set()


@pytest.fixture(params=SCREENS)
def app(request, temp_config_dir, monkeypatch, late):
    geometry, game_mode = SCREENS[request.param]
    monkeypatch.setattr(SteamOSHelper, "is_game_mode", staticmethod(lambda: game_mode))
    with open_window(geometry) as window:
        yield window


def settle(app):
    for _ in range(8):
        app.update()


def open_page(app, tmp_path, **status):
    game = make_game(tmp_path, **{"vn_info": {"vn_id": "v90001", "description": STORY}, **status})
    page = app._open_game_page(APP_ID, game, game["status_info"])
    pump(app, page.luna_state_ready.is_set)
    settle(app)
    return page


def copies_arrive(app, page, late):
    late.measured.set()
    pump(app, page.storage_looked_up.is_set)
    settle(app)


def shown_texts(widget):
    found = [str(widget.cget("text"))] if isinstance(widget, ctk.CTkLabel) else []
    return found + [text for child in widget.winfo_children() for text in shown_texts(child)]


def named(page, name):
    (button,) = [button for button in page._action_buttons if button._action_name == name]
    return button


def tap(button, scroll=None):
    if scroll is not None:
        scroll_into_view(scroll, button)
        button.update()
    x, y = button.winfo_rootx() + button.winfo_width() // 2, button.winfo_rooty() + button.winfo_height() // 2
    hit = button.winfo_containing(x, y)
    assert str(hit).startswith(str(button)), "something else is in front of it"
    for event in ("<Enter>", "<Button-1>", "<ButtonRelease-1>"):
        hit.event_generate(event)


@pytest.fixture
def no_end(monkeypatch):
    """The moment in which clicks do nothing does not pass."""
    monkeypatch.setattr(game_detail_view, "NEW_APPLY_PAUSE_MS", 60_000)


# ------------------------------------------------------------ the line about older copies


def test_a_click_on_a_button_that_just_moved_does_nothing(app, tmp_path, late, no_end):
    page = open_page(app, tmp_path, word="Ready")
    before = page._places()
    copies_arrive(app, page, late)
    assert LINE in shown_texts(page._lines) and page._lines.winfo_ismapped()
    moved = {name for name, place in page._places().items() if before.get(name) != place}
    assert "Fix video" in moved
    tap(named(page, "Fix video"), page._scroll)
    page._luna_row.switch.configure(state="normal")
    tap(page.switch_luna_steam, page._scroll)
    assert dialogs.open_dialogs(app) == [] and not page.switch_luna_steam.get()


def test_it_works_a_moment_later(app, tmp_path, late, monkeypatch):
    monkeypatch.setattr(game_detail_view, "NEW_APPLY_PAUSE_MS", 0)
    page = open_page(app, tmp_path, word="Ready")
    copies_arrive(app, page, late)
    tap(named(page, "Fix video"), page._scroll)
    assert only_dialog(app).title == "Fix video"


def test_a_press_on_the_pad_goes_to_the_focused_button_also_after_it_moved(app, tmp_path, late, no_end):
    page = open_page(app, tmp_path, word="Ready")
    page._focused_btn_idx = page._action_buttons.index(named(page, "Fix video"))
    names, index = page.focus_place()
    copies_arrive(app, page, late)
    now, focused = page.focus_place()
    assert now[focused] == names[index] == "Fix video"
    app._handle_controller_action(ACTION_SELECT)
    assert only_dialog(app).title == "Fix video"


@pytest.mark.parametrize("app", ["game-mode"], indirect=True)
def test_a_button_that_stays_works_at_once(app, tmp_path, late, no_end):
    app.run_patch = MagicMock()
    page = open_page(app, tmp_path, word="Ready", vn_info={"vn_id": "v90001"})
    before = page._places()
    late.answered.set()  # a synopsis stands beside the actions
    pump(app, page.details_asked.is_set)
    settle(app)
    assert any(text.startswith(STORY[:50]) for text in shown_texts(page._story))
    now = page._places()
    assert {name: now[name] for name in before} == before
    tap(named(page, "Apply patch"))
    app.run_patch.assert_called_once()


def test_copies_that_are_found_during_a_question_wait_for_the_answer(app, tmp_path, late):
    page = open_page(app, tmp_path, word="Ready", vn_info={})
    app._game_page._ask_remove()
    copies_arrive(app, page, late)
    assert shown_texts(page._lines) == []
    app._handle_controller_action(ACTION_BACK)
    settle(app)
    assert shown_texts(page._lines) == [LINE] and page._lines.winfo_ismapped()


# ------------------------------------------------------------ a page that is built again: a scan has ended


READY = {"status_word": "Ready", "has_local_patch": True}
QUESTION = {
    "patch": "sample", "name": "Sample patch.zip", "answer": None,
    "candidates": [{"app_id": APP_ID, "name": "Sample VN"}, {"app_id": "900002", "name": "Sample VN 2"}],
}


def build_again(app, late, news=None, question=False):
    """What the end of a scan does. The copies on the drive are measured again, too."""
    late.measured.set()
    if news:
        app._selected_status = {**app._selected_status, **news}
    if question:
        app.repo.questions_for = lambda _app_id: [QUESTION]
        app.repo.unused_note = lambda _app_id: "Voice.zip is in the patch folder, too. VNPM does not install it."
    old = app._game_page
    app._remount_game_page()
    assert app._game_page is not old
    settle(app)
    return app._game_page


@pytest.mark.parametrize("copies", [[], [COPIES]], ids=["no line", "a line"])
def test_a_page_built_again_has_its_buttons_where_they_were(app, tmp_path, late, copies):
    late.copies = copies
    page = open_page(app, tmp_path, word="Ready")
    copies_arrive(app, page, late)
    page._scroll._parent_canvas.yview_moveto(1.0)
    settle(app)
    before = page._places()
    late.measured.clear()
    app._remount_game_page()
    page = app._game_page
    settle(app)
    assert page._places() == before
    assert shown_texts(page._lines) == [LINE] * len(copies)  # known from the page before
    copies_arrive(app, page, late)
    assert page._places() == before and shown_texts(page._lines) == [LINE] * len(copies)


@pytest.mark.parametrize("app", ["deck-desktop"], indirect=True)
@pytest.mark.parametrize("gone", ["the copies", "the game", "the drive"])
def test_a_line_goes_when_it_no_longer_holds(app, tmp_path, late, monkeypatch, gone):
    page = open_page(app, tmp_path, word="Ready")
    copies_arrive(app, page, late)
    page._btn_copies._press()  # what they are stands on the page, too
    assert COPIES.title in shown_texts(page._story)
    if gone == "the copies":
        late.copies = []
    elif gone == "the game":
        app._selected_game = {**app._selected_game, "path": "", "is_installed": False}
    else:
        monkeypatch.setattr(game_detail_view, "find_left_copies", MagicMock(side_effect=OSError("read error")))
    page = build_again(app, late)
    if gone != "the game":
        pump(app, page.storage_looked_up.is_set)
        settle(app)
    assert shown_texts(page._lines) == [] and not page._lines.winfo_ismapped()
    assert COPIES.title not in shown_texts(page._story) and "Sample VN" in shown_texts(page._story)


@pytest.mark.parametrize("app", ["deck-desktop"], indirect=True)
def test_a_click_meant_for_the_page_before_does_nothing_on_a_button_that_moved(app, tmp_path, late, no_end):
    late.copies = []
    page = open_page(app, tmp_path, word="Missing")
    copies_arrive(app, page, late)
    before = page._places()
    page = build_again(app, late, READY, question=True)
    now = page._places()
    assert "Choose the game" in [button.cget("text") for button in page._action_buttons] and now["Fix video"] != before["Fix video"]
    for name in ("Fix video", QUESTION["patch"]):
        tap(named(page, name if name in now else f"question {name}"), page._scroll)
    assert dialogs.open_dialogs(app) == [] and not page.confirming


def test_what_was_opened_stays_open(app, tmp_path, late):
    page = open_page(app, tmp_path, word="Ready")
    page._toggle_synopsis()
    settle(app)
    page = build_again(app, late)
    assert STORY.strip() in shown_texts(page._story)
    page._toggle_details()
    settle(app)
    page = build_again(app, late)
    assert "Install path" in shown_texts(page._story) and page._btn_details.cget("text") == "Hide details"


def test_the_place_in_a_long_text_stays(app, tmp_path, late):
    page = open_page(app, tmp_path, word="Missing", vn_info={"vn_id": "v90001", "description": STORY * 10})
    copies_arrive(app, page, late)
    page._toggle_synopsis()
    settle(app)
    canvas = page._scroll._parent_canvas
    canvas.yview_moveto(0.4)
    settle(app)
    top = canvas.canvasy(0)
    assert top > 0
    page = build_again(app, late)
    assert page._scroll._parent_canvas.canvasy(0) == pytest.approx(top, abs=2)


@pytest.mark.parametrize("app", ["deck-desktop", "small"], indirect=True)
def test_with_a_pad_the_focused_button_stays_in_sight(app, tmp_path, late, monkeypatch):
    monkeypatch.setattr(app, "_should_show_hints", lambda: True)
    page = open_page(app, tmp_path, word="Missing")
    for _ in range(12):
        app._handle_controller_action(ACTION_DOWN)
    settle(app)
    names, index = page.focus_place()
    assert is_in_view(page._scroll, page._action_buttons[index])
    page = build_again(app, late, {**READY, "has_clean_backup": True}, question=True)
    focused = page._action_buttons[page._focused_btn_idx]
    assert focused._action_name == names[index] and is_in_view(page._scroll, focused)


# ------------------------------------------------------------ "Apply patch" comes up under a finger


BOTH_PLACES = pytest.mark.parametrize("app", ["game-mode", "deck-desktop"], indirect=True)


def apply_button(page):
    page.update()
    return named(page, "Apply patch")


@BOTH_PLACES
def test_a_press_meant_for_another_button_does_not_apply_the_patch(app, tmp_path, late, no_end):
    app.run_patch = MagicMock()
    open_page(app, tmp_path, word="Missing")
    tap(apply_button(build_again(app, late, READY)))
    tap(apply_button(build_again(app, late)))  # a second scan does not end the wait
    settle(app)
    app.run_patch.assert_not_called()


@BOTH_PLACES
def test_a_press_on_the_pad_does_not_start_a_new_apply_either(app, tmp_path, late, no_end):
    app.run_patch = MagicMock()
    open_page(app, tmp_path, word="Patched")
    page = build_again(app, late, {"status_word": "Ready", "has_local_patch": True, "is_patched": False})
    page._focused_btn_idx = page._action_buttons.index(apply_button(page))
    app._handle_controller_action(ACTION_SELECT)
    app.run_patch.assert_not_called()


@pytest.mark.parametrize("app", ["game-mode"], indirect=True)
def test_another_layout_does_not_end_the_wait(app, tmp_path, late, no_end):
    app.run_patch = MagicMock()
    open_page(app, tmp_path, word="Missing")
    before = build_again(app, late, READY)
    app.geometry("1000x610")
    pump(app, lambda: app._game_page is not before)
    settle(app)
    tap(apply_button(app._game_page))
    app.run_patch.assert_not_called()


@BOTH_PLACES
def test_the_new_apply_works_a_moment_later(app, tmp_path, late, monkeypatch):
    monkeypatch.setattr(game_detail_view, "NEW_APPLY_PAUSE_MS", 1)
    app.run_patch = MagicMock()
    open_page(app, tmp_path, word="Missing")
    button = apply_button(build_again(app, late, READY))
    pump(app, lambda: button.cget("state") == "normal")
    tap(button)
    app.run_patch.assert_called_once()


@BOTH_PLACES
def test_apply_that_was_there_before_works_at_once(app, tmp_path, late, no_end):
    app.run_patch = MagicMock()
    late.copies = []  # their line would move it
    apply_button(open_page(app, tmp_path, word="Ready"))
    tap(apply_button(build_again(app, late)))
    app.run_patch.assert_called_once()


@BOTH_PLACES
def test_a_page_closed_during_the_wait_is_left_alone(app, tmp_path, late, monkeypatch):
    monkeypatch.setattr(game_detail_view, "NEW_APPLY_PAUSE_MS", 1)
    failed = []
    monkeypatch.setattr(app, "report_callback_exception", lambda *error: failed.append(error))
    open_page(app, tmp_path, word="Missing")
    app._selected_status = {**app._selected_status, **READY}
    app._remount_game_page()
    page = app._game_page
    assert page._apply_waits
    app._close_game_page()
    pump(app, lambda: not page._apply_waits)
    assert failed == []


# ------------------------------------------------------------ two quick presses on a card


@BOTH_PLACES
@pytest.mark.parametrize("view", ["Grid View", "List View"])
@pytest.mark.parametrize("by", ["pad", "finger"])
def test_a_double_press_on_a_card_only_opens_the_page(app, tmp_path, late, no_end, view, by):
    app.run_patch = MagicMock()
    app.view_var.set(view)
    show_library(app, {APP_ID: make_game(tmp_path)})
    app._focused_zone = "LIBRARY"
    settle(app)
    if by == "pad":
        app._handle_controller_action(ACTION_SELECT)
    else:
        tap(app._card_entries[0]["card"])
    page = app._game_page
    assert page is not None
    page._focused_btn_idx = page._action_buttons.index(apply_button(page))
    if by == "pad":
        app._handle_controller_action(ACTION_SELECT)
    else:
        tap(apply_button(page))
    app.run_patch.assert_not_called()


# ------------------------------------------------------------ the question before a restore via Steam


@pytest.mark.parametrize("app", ["deck-desktop"], indirect=True)
@pytest.mark.parametrize("free", [9000 * 1024**3, 1022 * 1024**3, None, "unknown"], ids=["enough", "too little", "no size", "unknown"])
def test_the_measured_size_does_not_move_the_buttons_of_the_question(app, tmp_path, late, monkeypatch, free):
    measured = threading.Event()

    def space(_path):
        assert measured.wait(20)
        if free == "unknown":
            raise OSError("cannot be read")
        return 1023 * 1024**3, free

    monkeypatch.setattr(PatchExecutionEngine, "steam_restore_space", staticmethod(space))
    page = open_page(app, tmp_path, word="Ready")
    page._steam_restore()
    settle(app)
    dialog = only_dialog(app)
    before = [(button.winfo_rootx(), button.winfo_rooty()) for button in dialog.buttons]
    assert "Measuring" in " ".join(shown_texts(dialog.content))
    measured.set()
    pump(app, page.steam_restore_measured.is_set)
    settle(app)
    text = " ".join(shown_texts(dialog.content))
    assert "Measuring" not in text and ("up to 1023.0 GB free" in text) is (free != "unknown")
    assert [(button.winfo_rootx(), button.winfo_rooty()) for button in dialog.buttons] == before
