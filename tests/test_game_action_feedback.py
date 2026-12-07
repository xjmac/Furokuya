"""Game actions: the x / controller X quick action asks first, the open page is
rebuilt after the rescan that follows a change, a success line is shown, a busy
press says why it did nothing, and a Steam restore with leftovers is a warning."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from vnpatchmanager import VNPatchManagerApp
from vnpatchmanager.controller_manager import (
    ACTION_BACK,
    ACTION_QUICK_ACTION,
    ACTION_RIGHT,
    ACTION_SELECT,
)
from vnpatchmanager.gui.action_state import BUSY_MESSAGE, RESCAN_BUSY_MESSAGE
from vnpatchmanager.gui.theme import COLOR_STATUS_PATCHED, COLOR_STATUS_READY
from vnpatchmanager.gui.views.game_detail_view import GamePage
from vnpatchmanager.patch_execution import STEAM_VALIDATE_STARTED_MESSAGE

APP_ID = "900001"


@pytest.fixture
def app(temp_config_dir):
    with patch.object(VNPatchManagerApp, "refresh_data"):
        instance = VNPatchManagerApp()
    instance.withdraw()
    yield instance
    try:
        instance.destroy()
    except Exception:
        pass


def _game(tmp_path, word):
    game_dir = tmp_path / "SampleVN"
    game_dir.mkdir(exist_ok=True)
    status = {
        "status_word": word,
        "is_installed": True,
        "has_local_patch": True,
        "is_patched": word == "Patched",
    }
    return {
        "name": "Sample VN",
        "path": str(game_dir),
        "is_installed": True,
        "steam_app_id": APP_ID,
        "status_info": status,
    }


def _show_library(app, game):
    app.repo.available_patches = {APP_ID: {"steam_app_id": APP_ID, "actions": []}}
    app.view_var.set("List")
    app._populate_game_list({APP_ID: game})
    app.update()
    app._focused_zone = "LIBRARY"
    app._focused_card_idx = 0


def _primary_text(page):
    return page._action_buttons[0].cget("text")


@pytest.mark.parametrize(
    "word, title",
    [("Ready", "Apply patch"), ("Patched", "Re-apply patch")],
)
def test_quick_action_asks_before_applying(app, tmp_path, word, title):
    _show_library(app, _game(tmp_path, word))
    confirms = []
    assert app._game_page is None

    with patch.object(app, "run_patch") as run_patch:
        original = GamePage._open_confirm

        def spy(page, t, body, on_yes):
            confirms.append((t, body))
            return original(page, t, body, on_yes)

        with patch.object(GamePage, "_open_confirm", spy):
            app._handle_controller_action(ACTION_QUICK_ACTION)

        run_patch.assert_not_called()
        assert [c[0] for c in confirms] == [title]
        assert "Sample VN" in confirms[0][1]
        assert app._game_page is not None and app._game_page.confirming
        assert app._focused_zone == "CONFIRM"

        # Cancel is focused first: a second press of A does not apply.
        app._handle_controller_action(ACTION_SELECT)
        run_patch.assert_not_called()
        assert app._focused_zone == "DETAIL"

        app._handle_controller_action(ACTION_QUICK_ACTION)
        assert not app._game_page.confirming  # X does nothing on the page itself
        app._handle_controller_action(ACTION_BACK)
        assert app._focused_zone == "LIBRARY"

        app._handle_controller_action(ACTION_QUICK_ACTION)
        app._handle_controller_action(ACTION_RIGHT)
        app._handle_controller_action(ACTION_SELECT)
        run_patch.assert_called_once()


def test_x_key_goes_through_the_same_confirm(app, tmp_path):
    _show_library(app, _game(tmp_path, "Ready"))
    with patch.object(app, "run_patch") as run_patch, \
         patch.object(app, "focus_get", return_value=None):
        app._on_key_event(ACTION_QUICK_ACTION, SimpleNamespace(keysym="x"))
        run_patch.assert_not_called()
        assert app._game_page is not None and app._game_page.confirming


def test_game_page_apply_button_stays_one_press(app, tmp_path):
    game = _game(tmp_path, "Ready")
    _show_library(app, game)
    page = app.open_game_detail(APP_ID, game)
    with patch.object(app, "run_patch") as run_patch:
        page._invoke(0)
        run_patch.assert_called_once()
    assert not page.confirming


def test_quick_action_while_busy_says_why_and_opens_nothing(app, tmp_path):
    _show_library(app, _game(tmp_path, "Ready"))
    app._mutation_in_flight = True
    try:
        with patch.object(app, "run_patch") as run_patch:
            app._handle_controller_action(ACTION_QUICK_ACTION)
        run_patch.assert_not_called()
        assert app._game_page is None
        assert app.lbl_status.cget("text") == BUSY_MESSAGE
    finally:
        app._mutation_in_flight = False


def test_busy_press_on_a_game_action_is_reported(app, tmp_path):
    game = _game(tmp_path, "Ready")
    app._mutation_in_flight = True
    try:
        with patch.object(app.service, "apply_patch") as apply_patch, \
             patch.object(app.service, "restore_backup") as restore_backup:
            app.run_patch(game, {"steam_app_id": APP_ID})
            assert app.lbl_status.cget("text") == BUSY_MESSAGE
            app.lbl_status.configure(text="")
            app.run_rollback(game)
            assert app.lbl_status.cget("text") == BUSY_MESSAGE
        apply_patch.assert_not_called()
        restore_backup.assert_not_called()
    finally:
        app._mutation_in_flight = False


def test_successful_apply_shows_a_message_and_rebuilds_the_page(app, tmp_path):
    ready = _game(tmp_path, "Ready")
    _show_library(app, ready)
    old_page = app.open_game_detail(APP_ID, ready)
    assert _primary_text(old_page) == "Apply patch"

    def sync_thread(target, daemon=None):
        target()
        return MagicMock()

    with patch("threading.Thread", side_effect=sync_thread), \
         patch.object(app.service, "apply_patch", return_value={"success": True, "logs": []}), \
         patch.object(app, "after") as after:
        app.run_patch(ready, {"steam_app_id": APP_ID})
        app._process_gui_queue()

    after.assert_any_call(2000, app._refresh_after_action)
    assert app.lbl_status.cget("text") == "Patched Sample VN."
    assert app.lbl_status.cget("text_color") == COLOR_STATUS_PATCHED

    # Until the rescan lands, the old page cannot start another action.
    with patch.object(app.service, "apply_patch") as apply_again:
        app.run_patch(ready, {"steam_app_id": APP_ID})
    apply_again.assert_not_called()
    assert app.lbl_status.cget("text") == RESCAN_BUSY_MESSAGE

    # The rescan reports the game as patched: the open page is rebuilt.
    app._populate_game_list({APP_ID: _game(tmp_path, "Patched")})
    app.update()
    new_page = app._game_page
    assert new_page is not old_page
    assert _primary_text(new_page) == "Re-apply"
    assert app._rescan_pending is False
    assert app.lbl_status.cget("text") == "Patched Sample VN."


def test_rescan_keeps_an_open_confirm(app, tmp_path):
    ready = _game(tmp_path, "Patched")
    _show_library(app, ready)
    page = app.open_game_detail(APP_ID, ready)
    page._reapply()
    app._populate_game_list({APP_ID: ready})
    assert app._game_page is page
    assert page.confirming


def test_failed_rescan_unblocks_game_actions(app):
    app._rescan_pending = True
    app._pending_success_message = ("Patched Sample VN.", COLOR_STATUS_PATCHED)
    app._rescan_finished(refreshed=False, show_message=False)
    assert app._rescan_pending is False
    assert app._pending_success_message is None


def _restore_fake(result):
    events = []
    fake = SimpleNamespace(
        _mutation_in_flight=False,
        _rescan_pending=False,
        lbl_status=MagicMock(),
        progress_bar=MagicMock(),
        service=MagicMock(),
        _status_log=lambda m: None,
        run_on_main_thread=lambda fn: fn(),
        repo=SimpleNamespace(available_patches={}),
        _mutation_succeeded=lambda message, warning=False, app_id=None: events.append(("ok", message, warning)),
        _show_mutation_failure=lambda title, detail: events.append(("fail", title, detail)),
    )
    fake.service.restore_via_steam.return_value = result
    fake._mutation_detail = lambda r, f: VNPatchManagerApp._mutation_detail(fake, r, f)
    fake._start_mutation = lambda task: task()
    return fake, events


def test_steam_restore_with_leftovers_is_a_warning(tmp_path):
    game = tmp_path / "SampleVN"
    game.mkdir()
    leftover = "Some patch files may still be in the game folder of Sample VN: data.xp3."
    fake, events = _restore_fake(
        {"success": False, "logs": ["Launching...", STEAM_VALIDATE_STARTED_MESSAGE, leftover]}
    )

    VNPatchManagerApp.run_steam_restore(fake, {"name": "Sample VN", "path": str(game)}, app_id=APP_ID)

    assert len(events) == 1
    kind, message, warning = events[0]
    assert kind == "ok"
    assert warning is True
    assert "Steam is restoring Sample VN" in message
    assert "data.xp3" in message
    assert "Failed" not in message


def test_steam_restore_that_never_reached_steam_is_a_failure(tmp_path):
    game = tmp_path / "SampleVN"
    game.mkdir()
    fake, events = _restore_fake(
        {"success": False, "logs": ["Patch files were removed, but Steam could not be started."]}
    )

    VNPatchManagerApp.run_steam_restore(fake, {"name": "Sample VN", "path": str(game)}, app_id=APP_ID)

    assert [e[:2] for e in events] == [("fail", "Steam Restore Failed")]


def test_warning_message_uses_the_warning_colour(app):
    with patch.object(app, "after"):
        app._mutation_succeeded("Steam is restoring Sample VN, with a warning: x", warning=True)
    assert app.lbl_status.cget("text_color") == COLOR_STATUS_READY
    assert app._rescan_pending is True
    app._rescan_finished(refreshed=False)
    assert app._rescan_pending is False
    assert app.lbl_status.cget("text").startswith("Steam is restoring Sample VN")
