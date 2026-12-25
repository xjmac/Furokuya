"""What the game page learns after it was opened moves no button: a finger may be on its way to one."""

import threading
from unittest.mock import MagicMock

import customtkinter as ctk
import pytest

from tests._window import APP_ID, make_game, only_dialog, open_window, pump, show_library
from vnpatchmanager.controller_manager import ACTION_DOWN, ACTION_SELECT
from vnpatchmanager.gui.app_window import SteamOSHelper
from vnpatchmanager.gui.scroll_focus import is_in_view, scroll_into_view
from vnpatchmanager.gui.theme import MIN_TOUCH_TARGET
from vnpatchmanager.gui.views import game_detail_view
from vnpatchmanager.patch_execution import PatchExecutionEngine
from vnpatchmanager.vndb_scanner import VNDBScanner

NOTE = (
    "VNPM moved files aside that were in the way of a patch or restore. They are in .vnpm-moved-aside in the game "
    "folder: 20260106_000000 (6.0 KB). Take out what you still need; the rest can be deleted."
)
STORY = "A story about a small town. " * 20
# The Deck in Game Mode, the Deck's desktop, a large window, and a small one.
SCREENS = {
    "game-mode": ("1280x800", True, True),
    "deck-desktop": ("1280x800", False, True),
    "large": ("1920x1080", False, False),
    "small": ("800x520", False, True),
}


@pytest.fixture
def late(monkeypatch):
    """What the page gets later: ``notes`` once ``measured`` is set, ``novel`` once ``answered`` is."""

    class Late:
        notes = [NOTE]
        novel = {"description": STORY}
        measured = threading.Event()
        answered = threading.Event()

    def after(event, name):
        assert event.wait(20)
        return getattr(Late, name)

    monkeypatch.setattr(game_detail_view, "describe_left_copies", lambda _path: after(Late.measured, "notes"))
    monkeypatch.setattr(VNDBScanner, "details_outdated", lambda *_a: not Late.answered.is_set())
    monkeypatch.setattr(VNDBScanner, "load_details", lambda *_a: after(Late.answered, "novel"))
    yield Late
    Late.measured.set()
    Late.answered.set()


@pytest.fixture(params=SCREENS)
def app(request, temp_config_dir, monkeypatch, late):
    geometry, game_mode, short = SCREENS[request.param]
    monkeypatch.setattr(SteamOSHelper, "is_game_mode", staticmethod(lambda: game_mode))
    monkeypatch.setattr(game_detail_view, "screen_is_short", lambda _widget: short)
    with open_window(geometry) as window:
        yield window


def settle(app):
    for _ in range(8):
        app.update()


def open_page(app, tmp_path, scrolled=False, **status):
    game = make_game(tmp_path, **{"vn_info": {"vn_id": "v90001", "description": STORY}, **status})
    page = app._open_game_page(APP_ID, game, game["status_info"])
    pump(app, page.luna_state_ready.is_set)
    settle(app)
    if scrolled:
        page._scroll._parent_canvas.yview_moveto(1.0)
        settle(app)
    return page


def places(page):
    """Where on the screen each button is that can be pressed."""
    canvas = page._scroll._parent_canvas
    top, bottom = canvas.winfo_rooty(), canvas.winfo_rooty() + canvas.winfo_height()
    found = {}
    for button in page._action_buttons:
        x, y = button.winfo_rootx(), button.winfo_rooty()
        if button.master.master is page or top <= y < bottom - MIN_TOUCH_TARGET:  # the first is the row at the bottom
            found[button._action_name] = (x, y)
    assert found, "no button is in sight, so the test would check nothing"
    return found


def shown_texts(widget):
    found = [str(widget.cget("text"))] if isinstance(widget, ctk.CTkLabel) else []
    return found + [text for child in widget.winfo_children() for text in shown_texts(child)]


# ------------------------------------------------------------ the storage note


@pytest.mark.parametrize("scrolled", [False, True], ids=["top", "scrolled"])
def test_a_storage_note_that_arrives_later_moves_no_button(app, tmp_path, late, scrolled):
    page = open_page(app, tmp_path, scrolled, word="Ready")
    before = places(page)
    late.measured.set()
    pump(app, page.storage_looked_up.is_set)
    settle(app)
    assert NOTE in shown_texts(page._storage_notes) and page._storage_notes.winfo_ismapped()
    assert places(page) == before


def test_a_storage_note_moves_neither_the_focus_nor_its_button(app, tmp_path, late):
    page = open_page(app, tmp_path, word="Ready")
    for _ in range(4):
        app._handle_controller_action(ACTION_DOWN)
    settle(app)
    before, focus = places(page), page.focus_place()
    assert focus[0][focus[1]] in before
    late.measured.set()
    pump(app, page.storage_looked_up.is_set)
    settle(app)
    assert places(page) == before and page.focus_place() == focus


@pytest.mark.parametrize("order", ["note first", "synopsis first"])
def test_a_note_and_a_synopsis_move_no_button_one_after_the_other(app, tmp_path, late, order):
    page = open_page(app, tmp_path, word="Ready", vn_info={"vn_id": "v90001"})
    before = places(page)
    arrivals = [(late.measured, page.storage_looked_up), (late.answered, page.details_asked)]
    for arrives, shown in arrivals if order == "note first" else arrivals[::-1]:
        arrives.set()
        pump(app, shown.is_set)
        settle(app)
        now = places(page)
        assert {name: now.get(name) for name in before} == before
    texts = shown_texts(page._scroll)
    assert NOTE in texts and any(text.startswith(STORY[:50]) for text in texts)


# ------------------------------------------------------------ a page that is built again: a scan has ended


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


@pytest.mark.parametrize("scrolled", [False, True], ids=["top", "scrolled"])
@pytest.mark.parametrize("notes", [[], [NOTE]], ids=["no note", "note"])
def test_a_page_built_again_has_its_buttons_where_they_were(app, tmp_path, late, scrolled, notes):
    late.notes = notes
    late.measured.set()
    page = open_page(app, tmp_path, word="Ready")
    pump(app, page.storage_looked_up.is_set)
    if scrolled:
        page._scroll._parent_canvas.yview_moveto(1.0)
    settle(app)
    before = places(page)
    late.measured.clear()
    app._remount_game_page()
    page = app._game_page
    settle(app)
    assert places(page) == before
    assert (NOTE in shown_texts(page._storage_notes)) is bool(notes)  # known from the page before
    late.measured.set()
    pump(app, page.storage_looked_up.is_set)
    settle(app)
    assert places(page) == before and shown_texts(page._storage_notes).count(NOTE) == len(notes)


@pytest.mark.parametrize("scrolled", [False, True], ids=["top", "scrolled"])
def test_a_note_that_no_longer_holds_goes_without_moving_a_button(app, tmp_path, late, scrolled):
    late.measured.set()
    page = open_page(app, tmp_path, scrolled, word="Ready")
    pump(app, page.storage_looked_up.is_set)
    settle(app)
    before = places(page)
    late.notes = []
    page = build_again(app, late)
    pump(app, page.storage_looked_up.is_set)
    settle(app)
    assert places(page) == before
    assert shown_texts(page._storage_notes) == [] and not page._storage_notes.winfo_ismapped()


@pytest.mark.parametrize("app", ["deck-desktop"], indirect=True)
@pytest.mark.parametrize("gone", ["the game", "the drive"])
def test_a_note_goes_when_the_copies_can_no_longer_be_looked_up(app, tmp_path, late, monkeypatch, gone):
    late.measured.set()
    page = open_page(app, tmp_path, word="Ready")
    pump(app, page.storage_looked_up.is_set)
    settle(app)
    assert NOTE in shown_texts(page._storage_notes)
    if gone == "the game":
        app._selected_game = {**app._selected_game, "path": "", "is_installed": False}
    else:
        monkeypatch.setattr(game_detail_view, "describe_left_copies", MagicMock(side_effect=OSError("read error")))
    page = build_again(app, late)
    if gone == "the drive":
        pump(app, page.storage_looked_up.is_set)
        settle(app)
    assert shown_texts(page._storage_notes) == []


@pytest.mark.parametrize("scrolled", [False, True], ids=["top", "scrolled"])
def test_what_a_scan_brings_goes_above_the_buttons_that_stay(app, tmp_path, late, scrolled):
    page = open_page(app, tmp_path, scrolled, word="Missing")
    app._handle_controller_action(ACTION_DOWN)
    canvas = page._scroll._parent_canvas
    canvas.yview_moveto(1.0 if scrolled else 0.0)
    settle(app)
    while "Fix video" not in places(page):  # too far down in the small window
        canvas.yview_scroll(1, "units")
        settle(app)
    before = places(page)
    news = {"status_word": "Ready", "has_local_patch": True, "has_clean_backup": True}
    page = build_again(app, late, news, question=True)
    now = places(page)
    assert "Choose its game" in [button.cget("text") for button in page._action_buttons]
    stayed = [name for name in before if name in now and name != "synopsis"]
    assert stayed and {name: now[name] for name in stayed} == {name: before[name] for name in stayed}


def test_apply_stays_where_it_is_when_a_question_arrives(app, tmp_path, late):
    page = open_page(app, tmp_path, word="Ready")
    before = places(page)
    now = places(build_again(app, late, question=True))
    if "Apply patch" in before:
        assert now["Apply patch"] == before["Apply patch"]
    else:
        assert not page.pinned


def test_what_was_opened_stays_open(app, tmp_path, late):
    page = open_page(app, tmp_path, word="Ready")
    if page._btn_synopsis_more is not None:
        page._toggle_synopsis()
    page._toggle_details()
    settle(app)
    page._scroll._parent_canvas.yview_moveto(1.0)
    settle(app)
    before = places(page)
    page = build_again(app, late)
    assert STORY.strip() in shown_texts(page._scroll) and "Install path" in shown_texts(page._details_body)
    assert places(page) == before


def test_the_place_in_a_long_text_stays(app, tmp_path, late):
    page = open_page(app, tmp_path, word="Missing", vn_info={"vn_id": "v90001", "description": STORY * 40})
    if page._btn_synopsis_more is not None:
        page._toggle_synopsis()
        settle(app)
    canvas = page._scroll._parent_canvas
    canvas.yview_moveto(0.4)
    settle(app)
    top = canvas.canvasy(0)
    assert top > 0 and page.view().places == {}
    page = build_again(app, late)
    assert page._scroll._parent_canvas.canvasy(0) == top


def test_with_a_pad_the_focused_button_stays_in_sight(app, tmp_path, late, monkeypatch):
    monkeypatch.setattr(app, "_should_show_hints", lambda: True)
    page = open_page(app, tmp_path, word="Missing")
    first = page._action_buttons[page.pinned]  # the first one that is not in the row at the bottom
    page._focused_btn_idx = page._action_buttons.index(first)
    canvas = page._scroll._parent_canvas
    canvas.yview_moveto(1.0)
    settle(app)
    while not is_in_view(page._scroll, first):
        canvas.yview_scroll(-1, "units")
        settle(app)
    news = {"status_word": "Ready", "has_local_patch": True, "has_clean_backup": True}
    page = build_again(app, late, news, question=True)
    focused = page._action_buttons[page._focused_btn_idx]
    assert focused._action_name == first._action_name and is_in_view(page._scroll, focused)


# ------------------------------------------------------------ "Apply patch" comes up under a finger


READY = {"status_word": "Ready", "has_local_patch": True}
# It is at the bottom of the window on the first, and above the other buttons on the second.
BOTH_PLACES = pytest.mark.parametrize("app", ["game-mode", "deck-desktop"], indirect=True)


def tap(button):
    x, y = button.winfo_rootx() + button.winfo_width() // 2, button.winfo_rooty() + button.winfo_height() // 2
    hit = button.winfo_containing(x, y)
    assert str(hit).startswith(str(button)), "something else is in front of it"
    for event in ("<Enter>", "<Button-1>", "<ButtonRelease-1>"):
        hit.event_generate(event)


def apply_button(page):
    (button,) = [button for button in page._action_buttons if button._action_name == "Apply patch"]
    scroll_into_view(page._scroll, button)
    button.update()
    return button


@BOTH_PLACES
def test_a_press_meant_for_another_button_does_not_apply_the_patch(app, tmp_path, late, monkeypatch):
    monkeypatch.setattr(game_detail_view, "NEW_APPLY_PAUSE_MS", 60_000)
    app.run_patch = MagicMock()
    open_page(app, tmp_path, word="Missing")
    tap(apply_button(build_again(app, late, READY)))
    tap(apply_button(build_again(app, late)))  # a second scan does not end the wait
    settle(app)
    app.run_patch.assert_not_called()


@BOTH_PLACES
def test_a_press_on_the_pad_does_not_start_a_new_apply_either(app, tmp_path, late, monkeypatch):
    monkeypatch.setattr(game_detail_view, "NEW_APPLY_PAUSE_MS", 60_000)
    app.run_patch = MagicMock()
    open_page(app, tmp_path, word="Patched")
    page = build_again(app, late, {"status_word": "Ready", "has_local_patch": True, "is_patched": False})
    page._focused_btn_idx = page._action_buttons.index(apply_button(page))
    app._handle_controller_action(ACTION_SELECT)
    app.run_patch.assert_not_called()


@pytest.mark.parametrize("app", ["large"], indirect=True)
def test_another_layout_does_not_end_the_wait(app, tmp_path, late, monkeypatch):
    monkeypatch.setattr(game_detail_view, "NEW_APPLY_PAUSE_MS", 60_000)
    app.run_patch = MagicMock()
    open_page(app, tmp_path, word="Missing")
    assert not build_again(app, late, READY).pinned
    monkeypatch.setattr(app, "_use_full_page", lambda: True)
    page = build_again(app, late)
    assert page.pinned
    tap(apply_button(page))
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
def test_apply_that_was_there_before_works_at_once(app, tmp_path, late, monkeypatch):
    monkeypatch.setattr(game_detail_view, "NEW_APPLY_PAUSE_MS", 60_000)
    app.run_patch = MagicMock()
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
def test_a_double_press_on_a_card_only_opens_the_page(app, tmp_path, late, monkeypatch, view, by):
    monkeypatch.setattr(game_detail_view, "NEW_APPLY_PAUSE_MS", 60_000)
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
