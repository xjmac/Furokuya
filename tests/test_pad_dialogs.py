"""Dialogs are in-window overlays the pad can drive, and pad input never reaches
the window behind an open dialog.

Covers the native message boxes and file dialogs that were replaced (Luna
removal, build-mismatch restore, non-Steam add and remove, artwork local file,
Settings folder), the "Exit Steam and apply" dialog with its waiting lock, the
pad folder picker (home, /run/media drives, Steam libraries) and the folder
picker no longer falling through to a file picker.

Seams stubbed: the native tkinter.filedialog calls, Steam's process table and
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
import vdf

from vnpatchmanager import VNPatchManagerApp, steam_guard
from vnpatchmanager.controller_manager import (
    ACTION_BACK,
    ACTION_DOWN,
    ACTION_NEXT_TAB,
    ACTION_QUICK_ACTION,
    ACTION_RIGHT,
    ACTION_SCAN,
    ACTION_SEARCH,
    ACTION_SELECT,
)
from vnpatchmanager.gui import dialogs, steam_gate
from vnpatchmanager.gui.action_state import WAITING_FOR_STEAM_MESSAGE, game_action_blocked

APP_ID = "900001"


@pytest.fixture
def app(temp_config_dir):
    with patch.object(VNPatchManagerApp, "refresh_data"):
        instance = VNPatchManagerApp()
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


# ------------------------------------------------------------- native dialog guard


def test_pad_and_keys_are_dropped_while_a_native_dialog_is_open(app):
    with patch.object(app, "_handle_controller_action") as handle:
        with dialogs.native_dialog(app):
            app._handle_pad_action(ACTION_SELECT)
            assert app._on_key_event(ACTION_SELECT, SimpleNamespace(keysym="Return", widget=app)) is None
        handle.assert_not_called()
        app._handle_pad_action(ACTION_SELECT)
        handle.assert_called_once_with(ACTION_SELECT)


def test_global_keys_ignore_events_from_tk_native_dialog_windows(app):
    event = SimpleNamespace(keysym="Return", widget=".__tk__messagebox.yes")
    with patch.object(app, "_handle_controller_action") as handle:
        assert app._on_key_event(ACTION_SELECT, event) is None
    handle.assert_not_called()


def test_enter_in_a_settings_field_does_not_press_the_focused_item(app):
    app._open_settings()
    app._set_connection("smb")
    targets = app._settings_targets()
    app._settings_index = targets.index(app.btn_save)
    entry = app.smb_entries["smb_server"]
    with patch.object(app, "focus_get", return_value=entry), \
         patch.object(app, "save_settings") as save:
        result = app._on_key_event(ACTION_SELECT, SimpleNamespace(keysym="Return", widget=entry))
    save.assert_not_called()
    assert result == "break"


# ------------------------------------------------------------------ Luna removal


def test_luna_remove_is_answered_by_the_pad_without_nesting(app):
    calls = []
    app._open_settings()
    app._btn_luna_remove.configure(state="normal")  # as when LunaTranslator is installed
    app._settings_index = app._settings_targets().index(app._btn_luna_remove)
    with patch.object(app, "_luna_busy", return_value=False), \
         patch.object(app, "run_luna_remove", side_effect=lambda **kw: calls.append(kw)):
        app._activate_settings()
        first = _only_dialog(app)
        assert first.title == "Remove LunaTranslator?"
        # A answers the dialog (Cancel has focus); it does not press Remove again.
        app._handle_pad_action(ACTION_SELECT)
        assert dialogs.open_dialogs(app) == []
        assert calls == []

        app._activate_settings()
        app._handle_pad_action(ACTION_RIGHT)
        app._handle_pad_action(ACTION_SELECT)
        second = _only_dialog(app)
        assert second.title == "Delete LunaTranslator settings?"
        # B cancels the whole removal.
        app._handle_pad_action(ACTION_BACK)
        assert calls == []

        app._activate_settings()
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
        assert "backup build 111" in dialog.card.winfo_children()[1].cget("text")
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
    with patch("vnpatchmanager.gui.app_window.gate_steam_write", side_effect=lambda a, c, start, **kw: start()), \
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


# ------------------------------------------------------------------ path picker


def _library_vdf(steam_root: Path, *libraries: Path) -> None:
    folders = {str(i): {"path": str(lib)} for i, lib in enumerate(libraries)}
    target = steam_root / "steamapps" / "libraryfolders.vdf"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(vdf.dumps({"libraryfolders": folders}), encoding="utf-8")


def test_picker_roots_are_home_drives_and_steam_libraries(tmp_path):
    home = tmp_path / "home" / "deck"
    home.mkdir(parents=True)
    media = tmp_path / "media"
    (media / "mmcblk0p1").mkdir(parents=True)
    (media / "deck" / "SDCARD").mkdir(parents=True)
    steam_root = tmp_path / "Steam"
    sd_library = media / "mmcblk0p1"
    (sd_library / "steamapps" / "common").mkdir(parents=True)
    _library_vdf(steam_root, steam_root, sd_library)

    roots = dialogs.picker_roots(steam_root, home=home, media_root=media, user="deck")
    assert roots[0] == ("Home", home)
    paths = [path for _label, path in roots]
    assert media / "deck" / "SDCARD" in paths
    assert media / "mmcblk0p1" in paths
    assert sd_library / "steamapps" / "common" in paths
    assert steam_root in paths
    assert media / "deck" not in paths


def test_picker_is_driven_by_the_pad(app, tmp_path):
    base = tmp_path / "places"
    (base / "Alpha").mkdir(parents=True)
    (base / "Beta" / "Inner").mkdir(parents=True)
    (base / ".hidden").mkdir()
    (base / "notes.txt").write_text("x")
    picked = []
    picker = dialogs.PathPicker(
        app, picked.append, title="Choose", roots=[("Places", base)], allow_system=False
    )
    assert [kind for _l, kind, _p in picker.entries()] == ["root"]
    app._handle_pad_action(ACTION_SELECT)  # open "Places"
    assert picker.cwd == base
    labels = [label for label, _k, _p in picker.entries()]
    assert labels[1:] == ["Alpha/", "Beta/"], "hidden folders and files are not listed in folder mode"
    app._handle_pad_action(ACTION_DOWN)
    app._handle_pad_action(ACTION_DOWN)
    app._handle_pad_action(ACTION_SELECT)  # Beta
    assert picker.cwd == base / "Beta"
    app._handle_pad_action(ACTION_BACK)  # up to the root folder
    assert picker.cwd == base
    app._handle_pad_action(ACTION_BACK)  # back to the places list
    assert picker.cwd is None
    app._handle_pad_action(ACTION_SELECT)
    app._handle_pad_action(ACTION_DOWN)
    app._handle_pad_action(ACTION_SELECT)  # Alpha
    app._handle_pad_action(ACTION_QUICK_ACTION)  # X: use this folder
    assert picked == [base / "Alpha"]
    assert dialogs.open_dialogs(app) == []


def test_picker_b_on_places_cancels(app, tmp_path):
    picked = []
    dialogs.PathPicker(app, picked.append, title="Choose", roots=[("Places", tmp_path)], allow_system=False)
    app._handle_pad_action(ACTION_BACK)
    assert picked == [None]


def test_picker_offers_system_picker_only_outside_game_mode(app, tmp_path):
    with patch("vnpatchmanager.gui.dialogs.SteamOSHelper.is_game_mode", return_value=True):
        game_mode = dialogs.PathPicker(app, lambda p: None, title="Choose", roots=[("Places", tmp_path)])
    texts = [b.cget("text") for b in game_mode.buttons]
    game_mode.close()
    assert not any("System" in t for t in texts)
    with patch("vnpatchmanager.gui.dialogs.SteamOSHelper.is_game_mode", return_value=False):
        desktop = dialogs.PathPicker(app, lambda p: None, title="Choose", roots=[("Places", tmp_path)])
    assert "System picker…" in [b.cget("text") for b in desktop.buttons]


def test_settings_browse_uses_the_pad_picker(app, tmp_path):
    folder = tmp_path / "patches"
    folder.mkdir()
    app.entry_local_path.delete(0, "end")
    app.entry_local_path.insert(0, str(tmp_path))
    with patch("tkinter.filedialog.askdirectory") as native:
        app._browse_local_path()
        picker = _only_dialog(app)
        assert isinstance(picker, dialogs.PathPicker)
        assert picker.cwd == tmp_path, "starts in the folder already typed"
        picker.focus_index = picker.index_of(folder)
        app._handle_pad_action(ACTION_SELECT)
        app._handle_pad_action(ACTION_QUICK_ACTION)
    native.assert_not_called()
    assert app.entry_local_path.get() == str(folder)


# --------------------------------------------- non-Steam modal browse (A1-L7)


def _game_exe(tmp_path: Path) -> Path:
    exe = tmp_path / "games" / "Sample VN" / "SampleVN.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"MZ")
    return exe


def test_cancelled_system_folder_picker_never_opens_a_file_picker(app, tmp_path):
    from vnpatchmanager.gui.modals.non_steam_modal import show_add_non_steam_modal

    exe = _game_exe(tmp_path)
    modal = show_add_non_steam_modal(app)
    try:
        seen = {}

        def cancelled_folder_dialog(**kwargs):
            seen["active"] = dialogs.native_dialog_active(app)
            seen["parent"] = kwargs.get("parent")
            # A pad press while the native dialog is up must not reach the picker.
            app._handle_pad_action(ACTION_BACK)
            return ""

        with patch("vnpatchmanager.gui.dialogs.SteamOSHelper.is_game_mode", return_value=False), \
             patch("tkinter.filedialog.askdirectory", side_effect=cancelled_folder_dialog), \
             patch("tkinter.filedialog.askopenfilename") as file_dialog:
            modal._on_browse()
            picker = _only_dialog(app)
            assert picker.host is modal
            picker.system_pick(dialogs.PICK_FOLDER)
            file_dialog.assert_not_called()
        assert seen == {"active": True, "parent": modal}
        assert picker.alive(), "cancelling the system picker returns to the pad picker"

        picker.show(exe.parent)
        picker.focus_index = picker.index_of(exe)
        app._handle_pad_action(ACTION_SELECT)
        assert modal._entry_path.get() == str(exe)
        assert dialogs.open_dialogs(app) == []
    finally:
        modal._close_add_modal()


def test_pressing_browse_twice_opens_one_picker(app):
    from vnpatchmanager.gui.modals.non_steam_modal import show_add_non_steam_modal

    modal = show_add_non_steam_modal(app)
    try:
        app._handle_pad_action(ACTION_SELECT)  # Browse has focus
        app._handle_pad_action(ACTION_SELECT)  # goes to the picker, not to Browse
        modal._on_browse()
        assert len([d for d in dialogs.open_dialogs(app) if isinstance(d, dialogs.PathPicker)]) == 1
    finally:
        for dialog in dialogs.open_dialogs(app):
            dialog.close()
        modal._close_add_modal()


def test_modal_keys_go_to_its_open_dialog(app):
    from vnpatchmanager.gui.modals.non_steam_modal import show_add_non_steam_modal

    modal = show_add_non_steam_modal(app)
    try:
        modal._on_browse()
        picker = _only_dialog(app)
        # The modal is an in-window overlay: Escape arrives through the app's
        # own key binding (synthetic key events need real window focus, which
        # Xvfb does not give reliably, so call its handler).
        assert app.bind_all("<Escape>")
        assert app._on_key_event(ACTION_BACK, None) == "break"
        app.update()
        # Escape went to the picker (B on the places list cancels it), the modal stays.
        assert not picker.alive()
        assert modal.winfo_exists()
    finally:
        modal._close_add_modal()


def test_dialog_on_a_closed_modal_passes_the_press_on(app):
    from vnpatchmanager.gui.modals.non_steam_modal import show_add_non_steam_modal

    modal = show_add_non_steam_modal(app)
    modal._on_browse()
    picker = _only_dialog(app)
    modal._close_add_modal()
    with patch.object(app, "_handle_library_action") as library:
        app._handle_controller_action(ACTION_SELECT)
    assert not picker.alive()
    library.assert_called_once_with(ACTION_SELECT)


# ------------------------------------------------------------- artwork browser


def _open_artwork(app):
    from vnpatchmanager.gui.modals.artwork_browser import show_artwork_browser_modal

    client = app.steamgriddb_client
    patches = [
        patch.object(client, "has_api_key", return_value=False),
        patch.object(client, "get_fallback_assets", return_value=[]),
    ]
    for p in patches:
        p.start()
    modal = show_artwork_browser_modal(app, APP_ID, {"name": "Sample VN"})
    return modal, patches


def test_artwork_y_opens_the_pad_file_picker_and_b_stays_in_it(app, tmp_path):
    image = tmp_path / "art" / "cover.png"
    image.parent.mkdir()
    image.write_bytes(b"\x89PNG")
    (image.parent / "readme.txt").write_text("x")
    modal, patches = _open_artwork(app)
    try:
        with patch("tkinter.filedialog.askopenfilename") as native:
            app._handle_pad_action(ACTION_SEARCH)
            picker = _only_dialog(app)
            assert picker.host is modal and picker.mode == dialogs.PICK_FILE
            picker.show(image.parent)
            assert [label for label, _k, _p in picker.entries()][1:] == ["cover.png"]
            app._handle_pad_action(ACTION_BACK)  # up a folder, not "close the browser"
            assert modal.winfo_exists()
            picker.show(image.parent)
            picker.focus_index = picker.index_of(image)
            with patch.object(app.cover_manager, "set_specific_grid_asset", return_value=True) as apply:
                app._handle_pad_action(ACTION_SELECT)
            native.assert_not_called()
        apply.assert_called_once()
        assert apply.call_args.args[2] == b"\x89PNG"
    finally:
        for p in patches:
            p.stop()
        if modal.winfo_exists():
            modal._close_modal()
