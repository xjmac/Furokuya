"""Games that need no patch because the user says so: marked when they are added, or later on their page."""

import pytest

from tests._window import footer, make_game, open_window, pump, show_library, texts
from furokuya.config_manager import ConfigManager
from furokuya.gui.constants import APPLY, GET_PATCH, MARK_NOT_PATCHED, MARK_PATCHED, PLAY

A, B = "3000000001", "900002"


@pytest.fixture
def app(temp_config_dir):
    with open_window() as window:
        window.sort_var.set("A-Z")
        yield window


def shortcut(tmp_path, word="Missing", app_id=A):
    game = make_game(tmp_path, app_id, "Sample VN", word)
    game.update(is_non_steam=True, shortcut_app_id=app_id, exe_path=f"{game['path']}/game.exe")
    game["vndb"] = {"vn_id": "v900001", "vn_title": "Sample VN", "has_18plus_en_patch": word == "Missing"}
    game["status_info"]["vn_info"] = game["vndb"]
    return game


def open_page(app, app_id):
    page = app.open_game_detail(app_id, app._all_supported_games[app_id])
    app.update()
    return page


def names(page):
    return [button.cget("text") for button in page._action_buttons]


def press(app, text):
    page = app._game_page
    page._no_clicks_until = 0.0
    button = next(button for button in page._action_buttons if button.cget("text") == text)
    page._focused_btn_idx = page._action_buttons.index(button)
    button._press()
    pump(app, lambda: not app._scan_running and app._active_render_job is None)


def chips(app):
    return [button.cget("text") for button in app._chip_buttons if button.winfo_manager()]


@pytest.mark.parametrize("word, step", [("Missing", GET_PATCH), ("Ready", APPLY)])
def test_a_marked_game_is_patched_until_the_mark_goes(app, tmp_path, word, step):
    game = shortcut(tmp_path, word)
    show_library(app, {A: game})
    app.repo.available_patches = {A: {"steam_app_id": A, "actions": []}} if word == "Ready" else {}
    assert step in names(open_page(app, A))
    press(app, MARK_PATCHED)
    page = app._game_page
    assert page._action_buttons[page._focused_btn_idx] is page._btn_mark  # the pad can take it back
    assert step not in names(page) and "Re-apply" not in names(page) and PLAY in names(page)
    assert "Patched" in texts(page._strip) and any("needs no patch" in text for text in texts(page._strip))
    assert ConfigManager().no_patch_needed() == [A]
    assert chips(app)[2:4] == ["Patched 1", "Missing 0"] and footer(app) == "Sample VN is marked as patched."
    press(app, MARK_NOT_PATCHED)
    assert step in names(app._game_page) and MARK_PATCHED in names(app._game_page)
    assert ConfigManager().no_patch_needed() == [] and chips(app)[2] == "Patched 0"


def test_steam_games_and_patched_ones_have_no_mark(app, tmp_path):
    show_library(app, {A: shortcut(tmp_path, "Patched"), B: make_game(tmp_path, B, "Other VN", "Missing")})
    assert MARK_PATCHED not in names(open_page(app, A))
    assert MARK_PATCHED not in names(open_page(app, B))


def test_a_marked_game_is_not_asked_about(app, tmp_path):
    show_library(app, {A: shortcut(tmp_path)})
    question = {"patch": "p", "name": "p.zip", "answer": None, "candidates": [{"app_id": A, "name": "Sample VN"}]}
    app.repo.questions_for = lambda _app_id: [question]
    assert "Choose the game" in names(open_page(app, A))
    press(app, MARK_PATCHED)
    assert "Choose the game" not in names(app._game_page)


def test_a_mark_that_cannot_be_saved_changes_nothing(app, tmp_path):
    show_library(app, {A: shortcut(tmp_path)})
    open_page(app, A)
    app.config_manager.note_no_patch_needed = lambda *_a: False
    press(app, MARK_PATCHED)
    assert "could not be saved" in footer(app) and MARK_PATCHED in names(app._game_page)


def test_the_scan_reads_the_mark(app, tmp_path):
    app.config_manager.note_added_shortcut(int(A), "Sample VN")
    app.config_manager.note_no_patch_needed(int(A), True)
    folder = tmp_path / "game"
    folder.mkdir()
    record = {"name": "Sample VN", "path": str(folder), "is_non_steam": True, "shortcut_app_id": A, "exe_path": str(folder / "a.exe")}
    game = app._build_supported_games({A: dict(record)})[A]
    assert game["status_info"]["status_word"] == "Patched" and game["status_info"]["no_patch_needed"]
    summary = app.service._game_summary(A, dict(record))
    assert summary["is_patched"] and summary["no_patch_needed"]
    app.config_manager.note_no_patch_needed(int(A), False)
    summary = app.service._game_summary(A, dict(record))
    assert not summary["is_patched"] and "no_patch_needed" not in summary


@pytest.mark.parametrize("geometry", ["1280x800", "1000x610", "800x520"])
@pytest.mark.parametrize("marked", [True, False])
def test_the_buttons_on_the_picture_fit(temp_config_dir, tmp_path, geometry, marked):
    with open_window(geometry) as app:
        game = shortcut(tmp_path)
        game["status_info"].update(no_patch_needed=marked, is_patched=marked)
        show_library(app, {A: game})
        page = open_page(app, A)
        app.update()
        buttons = [page._back, *page._on_picture()]
        assert len(buttons) == 5
        for left, right in zip(buttons, buttons[1:]):
            assert left.winfo_rootx() + left.winfo_width() <= right.winfo_rootx()
