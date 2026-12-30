"""Dialogs are in-window overlays the pad can drive, and pad input never reaches
the window behind an open dialog.

Covers Luna removal, build-mismatch restore, non-Steam add and remove, the file
picker over another window, and the "Exit Steam and apply" dialog with its
waiting lock.

Seams stubbed: Steam's process table and
``steam -shutdown`` (steam_guard), window focus (``_app_has_focus``) and the
SteamGridDB client.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from tests._window import add_page, artwork_page, pump
from furokuya import FurokuyaApp, luna, steam_guard
from furokuya.controller_manager import (
    ACTION_BACK,
    ACTION_DOWN,
    ACTION_NEXT_TAB,
    ACTION_QUICK_ACTION,
    ACTION_RIGHT,
    ACTION_SCAN,
    ACTION_SEARCH,
    ACTION_SELECT,
)
from furokuya.gui import dialogs, jobs, steam_gate
from furokuya.gui.file_picker import PathPicker
from furokuya.gui.action_state import WAITING_FOR_STEAM_MESSAGE, game_action_blocked

APP_ID = "900001"


@pytest.fixture
def app(temp_config_dir):
    with patch.object(FurokuyaApp, "refresh_data"):
        instance = FurokuyaApp()
    instance.withdraw()
    # Window focus is the window manager's business; the app counts as focused.
    instance._app_has_focus = lambda: True
    instance._app_focused = True
    yield instance
    for dialog in dialogs.open_dialogs(instance):
        dialog.close()
    try:
        instance.destroy()
    except Exception:
        pass


def _only_dialog(app):
    open_now = dialogs.open_dialogs(app)
    assert len(open_now) == 1, [d.title for d in open_now]
    return open_now[0]


def _pump(app, seconds=0.05):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        app.update()
        time.sleep(0.01)


# ------------------------------------------------------------------ overlay basics


def test_confirm_takes_every_pad_press_while_open(app):
    answers = []
    dialogs.confirm(app, "Remove", "Sample VN", answers.append, yes_text="Remove", danger=True)
    with patch.object(app, "_run_card_primary") as primary, \
         patch.object(app, "refresh_data") as scan, \
         patch.object(app, "_cycle_filter") as cycle:
        app._handle_pad_action(ACTION_QUICK_ACTION)
        app._handle_pad_action(ACTION_SCAN)
        app._handle_pad_action(ACTION_NEXT_TAB)
    primary.assert_not_called()
    scan.assert_not_called()
    cycle.assert_not_called()
    assert answers == []

    # Cancel has focus first; Right then A answers yes.
    app._handle_pad_action(ACTION_RIGHT)
    app._handle_pad_action(ACTION_SELECT)
    assert answers == [True]
    assert dialogs.open_dialogs(app) == []
    assert app._modal_controller_stack == []


def test_confirm_b_and_keyboard_escape_answer_no(app):
    answers = []
    dialogs.confirm(app, "Remove", "", answers.append)
    app._handle_pad_action(ACTION_BACK)
    dialogs.confirm(app, "Remove", "", answers.append)
    app._on_key_event(ACTION_BACK, SimpleNamespace(keysym="Escape", widget=app))
    assert answers == [False, False]


def test_dialog_survives_a_settings_relayout(app):
    dialogs.notify(app, "Note", "text")
    app._open_settings()
    dialog = _only_dialog(app)
    # The scrim is the top-most child of the window after the layout lifted Settings.
    top = app.tk.call("winfo", "children", str(app))[-1]
    assert str(top) == str(dialog.scrim)


def test_failing_dialog_handler_does_not_leak_the_press(app):
    received = []

    def broken(action):
        received.append(action)
        raise RuntimeError("boom")

    app.push_modal_controller_handler(broken)
    try:
        with patch.object(app, "_handle_library_action") as library:
            app._handle_controller_action(ACTION_SELECT)
        library.assert_not_called()
        assert received == [ACTION_SELECT]
        # The presses that work everywhere belong to the dialog too.
        with patch.object(app, "manual_scan") as scan, patch.object(app, "_cycle_filter") as cycle:
            app._handle_controller_action(ACTION_SCAN)
            app._handle_controller_action(ACTION_NEXT_TAB)
            scan.assert_not_called()
            cycle.assert_not_called()
        assert received == [ACTION_SELECT, ACTION_SCAN, ACTION_NEXT_TAB]
    finally:
        app.pop_modal_controller_handler(broken)


def test_only_the_top_handler_gets_a_press(app):
    lower, upper = [], []
    app.push_modal_controller_handler(lower.append)
    app.push_modal_controller_handler(upper.append)
    with patch.object(app, "_handle_library_action") as library:
        app._handle_controller_action(ACTION_DOWN)
        assert (lower, upper) == ([], [ACTION_DOWN])
        app.pop_modal_controller_handler(upper.append)  # a bound method equals itself, not is itself
        app._handle_controller_action(ACTION_DOWN)
        assert (lower, upper) == ([ACTION_DOWN], [ACTION_DOWN])
        library.assert_not_called()
        app.pop_modal_controller_handler(lower.append)
        app._handle_controller_action(ACTION_DOWN)
        library.assert_called_once_with(ACTION_DOWN)


# ------------------------------------------------------------------- Settings


# ------------------------------------------------------------------ Luna removal


def test_luna_remove_is_answered_by_the_pad_without_nesting(app, monkeypatch):
    calls = []
    monkeypatch.setattr(luna, "luna_is_installed", lambda *_a: True)
    app._open_settings("luna")
    app._handle_pad_action(ACTION_RIGHT)
    assert app._settings_page.focused().name == "Remove"
    with patch.object(app, "_luna_busy", return_value=False), \
         patch.object(app, "run_luna_remove", side_effect=lambda **kw: calls.append(kw)):
        app._handle_pad_action(ACTION_SELECT)
        first = _only_dialog(app)
        assert first.title == "Remove LunaTranslator?"
        # A answers the dialog (Cancel has focus); it does not press Remove again.
        app._handle_pad_action(ACTION_SELECT)
        assert dialogs.open_dialogs(app) == []
        assert calls == []

        app._handle_pad_action(ACTION_SELECT)
        app._handle_pad_action(ACTION_RIGHT)
        app._handle_pad_action(ACTION_SELECT)
        second = _only_dialog(app)
        assert second.title == "Delete LunaTranslator settings?"
        # B cancels the whole removal.
        app._handle_pad_action(ACTION_BACK)
        assert calls == []

        app._handle_pad_action(ACTION_SELECT)
        _only_dialog(app).press("Remove")
        _only_dialog(app).press("Keep settings")
    assert calls == [{"wipe_userconfig": False}]


# --------------------------------------------------------- restore build mismatch


def test_build_mismatch_choice_is_an_overlay(app):
    game = {"name": "Sample VN", "path": "/home/user/vn", "steam_app_id": APP_ID}
    result = {"backup_build": "111", "installed_build": "222"}
    with patch.object(app, "run_steam_restore") as steam_restore, \
         patch.object(app, "run_rollback") as rollback:
        app._offer_build_mismatch_choice(game, result)
        dialog = _only_dialog(app)
        assert "backup build 111" in dialog.text.cget("text")
        app._handle_pad_action(ACTION_SELECT)  # first button: Restore via Steam
        steam_restore.assert_called_once_with(game)

        app._offer_build_mismatch_choice(game, result)
        _only_dialog(app).press("Restore older backup…")
        warning = _only_dialog(app)
        assert warning.title == "Restore older backup anyway?"
        app._handle_pad_action(ACTION_BACK)
        rollback.assert_not_called()

        app._offer_build_mismatch_choice(game, result)
        _only_dialog(app).press("Restore older backup…")
        _only_dialog(app).press("Restore anyway")
        rollback.assert_called_once_with(game, allow_build_mismatch=True)


def test_not_installed_warning_is_an_overlay_on_the_window(app):
    app.run_patch({"name": "Sample VN", "path": "", "is_installed": False}, {})
    dialog = _only_dialog(app)
    assert dialog.host is app
    assert "not installed" in dialog.title.lower()


# ------------------------------------------------------------- non-Steam remove


def test_remove_from_steam_asks_once_on_the_game_page_only(app):
    game = {"name": "Sample VN", "is_installed": True, "is_non_steam": True}
    started = []
    with patch("furokuya.gui.app_window.gate_steam_write", side_effect=lambda a, c, start, **kw: start()), \
         patch.object(app, "_start_mutation", side_effect=started.append):
        app.run_remove_non_steam(APP_ID, game)
    assert dialogs.open_dialogs(app) == []
    assert len(started) == 1


# ------------------------------------------------- Exit Steam and apply (desktop)


@pytest.fixture
def steam_running(tmp_path, monkeypatch):
    proc = tmp_path / "proc"
    (proc / "4242").mkdir(parents=True)
    (proc / "4242" / "comm").write_text("steam\n", encoding="utf-8")
    (proc / "4242" / "cmdline").write_bytes(b"/home/user/.local/share/Steam/ubuntu12_32/steam\0")
    monkeypatch.setattr(steam_guard, "PROC_ROOT", proc)
    pid = Path.home() / ".steam" / "steam.pid"
    pid.parent.mkdir(parents=True, exist_ok=True)
    pid.write_text("4242", encoding="utf-8")
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")
    monkeypatch.delenv("SteamGamepadUI", raising=False)
    return proc


def _gate(app, applied, cancelled, name):
    return steam_gate.gate_steam_write(
        app,
        {"kind": "luna_option", "app_id": APP_ID, "enabled": True, "wrapper_path": "/home/user/luna-launch"},
        lambda: applied.append(name),
        action="Changing this game's launch option",
        on_cancel=lambda: cancelled.append(name),
    )


def test_exit_steam_dialog_is_pad_driven_and_locks_other_steam_actions(app, steam_running, monkeypatch):
    release = threading.Event()
    shutdowns = []

    def fake_shutdown(steam_root=None, **kwargs):
        shutdowns.append(steam_root)
        release.wait(10)
        return True, "Steam exited."

    monkeypatch.setattr(steam_guard, "shutdown_steam", fake_shutdown)
    applied, cancelled = [], []

    assert _gate(app, applied, cancelled, "first") == steam_gate.ASKING
    ask = _only_dialog(app)
    assert ask.title == "Steam is running"
    assert ask.host is app
    assert steam_gate.EXIT_STEAM_BUTTON in ask.button_texts()

    # A second Steam change while the first one is asking is refused.
    assert _gate(app, applied, cancelled, "second") == steam_gate.BUSY
    assert cancelled == ["second"]
    assert app.lbl_status.cget("text") == WAITING_FOR_STEAM_MESSAGE

    app._handle_pad_action(ACTION_RIGHT)
    app._handle_pad_action(ACTION_SELECT)
    waiting = _only_dialog(app)
    assert waiting.title == "Waiting for Steam to exit"
    assert _wait(lambda: shutdowns)

    # While Steam is shutting down every game action and Steam change waits.
    assert _gate(app, applied, cancelled, "third") == steam_gate.BUSY
    assert game_action_blocked(app) is True
    assert applied == []

    release.set()
    assert _wait(lambda: (app.update(), applied)[1])
    assert applied == ["first"]
    assert dialogs.open_dialogs(app) == []
    assert not steam_gate.steam_wait_active(app)
    assert game_action_blocked(app) is False


def test_stop_waiting_for_steam_changes_nothing(app, steam_running, monkeypatch):
    release = threading.Event()
    done = threading.Event()

    def fake_shutdown(steam_root=None, **kwargs):
        release.wait(10)
        done.set()
        return True, "Steam exited."

    monkeypatch.setattr(steam_guard, "shutdown_steam", fake_shutdown)
    applied, cancelled = [], []
    _gate(app, applied, cancelled, "first")
    _only_dialog(app).press(steam_gate.EXIT_STEAM_BUTTON)
    app._handle_pad_action(ACTION_SELECT)  # "Stop waiting"
    assert cancelled == ["first"]
    assert not steam_gate.steam_wait_active(app)

    release.set()
    assert done.wait(5)
    _pump(app, 0.2)
    assert applied == []


def test_exit_steam_cancel_by_b_changes_nothing(app, steam_running, monkeypatch):
    monkeypatch.setattr(steam_guard, "shutdown_steam", lambda **kw: pytest.fail("Steam must not be stopped"))
    applied, cancelled = [], []
    _gate(app, applied, cancelled, "first")
    app._handle_pad_action(ACTION_BACK)
    assert cancelled == ["first"] and applied == []
    assert "nothing was changed" in app.lbl_status.cget("text")
    assert not steam_gate.steam_wait_active(app)


def _wait(predicate, timeout=30.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return bool(predicate())


# ------------------------------------------------- the picker over a page


def test_choosing_twice_opens_one_picker(app, tmp_path):
    page = add_page(app, tmp_path)
    page.choose_game()
    page.choose_game()
    assert len([d for d in dialogs.open_dialogs(app) if isinstance(d, PathPicker)]) == 1
    page.close()


def test_keys_go_to_the_picker_over_the_page(app, tmp_path):
    page = add_page(app, tmp_path)
    page.choose_game()
    picker = _only_dialog(app)
    # Escape arrives through the app's own key binding. Synthetic key events need the focus of a
    # window manager, so its handler is called.
    assert app.bind_all("<Escape>")
    assert app._on_key_event(ACTION_BACK, None) == "break"
    app.update()
    assert not picker.alive() and page.alive()
    page.close()


def test_a_picker_whose_page_is_gone_passes_the_press_on(app, tmp_path):
    page = add_page(app, tmp_path)
    page.choose_game()
    picker = _only_dialog(app)
    page.close()
    with patch.object(app, "_handle_library_action") as library:
        app._handle_controller_action(ACTION_SELECT)
    assert not picker.alive()
    library.assert_called_once_with(ACTION_SELECT)


# ------------------------------------------------------------- artwork browser


def test_artwork_y_opens_the_file_picker_and_b_stays_in_it(app, tmp_path):
    image = tmp_path / "art" / "cover.png"
    image.parent.mkdir()
    image.write_bytes(b"\x89PNG")
    (image.parent / "readme.txt").write_text("x")
    app.steamgriddb_client.get_fallback_assets = lambda **_kw: []  # the page looks for covers while the test waits
    page = artwork_page(app)
    app._handle_pad_action(ACTION_SEARCH)
    picker = _only_dialog(app)
    assert picker.host is page.scrim and picker.title == "Which picture is the new cover?"
    picker.open_folder(image.parent)
    assert [item.name for item in picker.items] == ["cover.png"]
    app._handle_pad_action(ACTION_BACK)  # up a folder, not "close the browser"
    assert page.alive() and picker.folder == tmp_path
    app._handle_pad_action(ACTION_SELECT)  # the focus is on the folder it came from
    with patch.object(app.cover_manager, "set_specific_grid_asset", return_value=True) as apply:
        app._handle_pad_action(ACTION_SELECT)
        pump(app, lambda: not jobs.running(app))
    apply.assert_called_once()
    assert apply.call_args.args[2] == b"\x89PNG"
    page.close()
