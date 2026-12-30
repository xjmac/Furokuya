"""The button on the page of a game that hides it in Steam's own library. How Steam is told is in test_steam_live.py."""

import pytest

from tests._window import footer, make_game, only_dialog, open_window, pump, show_library, texts
from furokuya import steam_connection
from furokuya.exceptions import SteamLiveError

A, B = "3000000001", "900002"
HIDE, SHOW = "Hide in Steam", "Show in Steam"


@pytest.fixture
def app(temp_config_dir, tmp_path, monkeypatch):
    with open_window() as window:
        root = tmp_path / "Steam"
        root.mkdir()
        (root / steam_connection.SWITCH).touch()
        monkeypatch.setattr(window.non_steam_manager, "steam_root", root)
        monkeypatch.setattr(window.non_steam_manager, "is_hidden_in_steam", window.config_manager.hidden_in_steam)
        yield window


def open_page(app, tmp_path, app_id=A, **more):
    game = make_game(tmp_path, app_id, "Sample VN", "Missing", **more)
    if app_id == A:
        game.update(is_non_steam=True, shortcut_app_id=app_id, exe_path=f"{game['path']}/game.exe")
    show_library(app, {app_id: game})
    page = app.open_game_detail(app_id, game)
    app.update()
    return page


def names(page):
    return [button.cget("text") for button in page._action_buttons]


def press(app, text):
    page = app._game_page
    page._no_clicks_until = 0.0
    next(button for button in page._action_buttons if button.cget("text") == text)._press()


def answers(app, monkeypatch, answer):
    def hide_in_steam(app_id, hide):
        if isinstance(answer, Exception):
            raise answer
        app.config_manager.note_steam_hiding(app_id, "hidden" if hide else None)
        return answer

    monkeypatch.setattr(app.non_steam_manager, "hide_in_steam", hide_in_steam)


def test_hide_and_show_again(app, tmp_path, monkeypatch):
    answers(app, monkeypatch, True)
    page = open_page(app, tmp_path)
    press(app, HIDE)
    pump(app, lambda: SHOW in names(page))
    assert footer(app) == "Sample VN is hidden in Steam."
    press(app, SHOW)
    pump(app, lambda: HIDE in names(page))
    assert footer(app) == "Sample VN is back in your Steam library."


def test_one_that_waits_says_so(app, tmp_path, monkeypatch):
    answers(app, monkeypatch, False)
    page = open_page(app, tmp_path)
    press(app, HIDE)
    pump(app, lambda: SHOW in names(page))
    assert footer(app) == "Sample VN will be hidden in Steam the next time Steam runs, while Furokuya is open."


def test_a_steam_that_does_not_do_it(app, tmp_path, monkeypatch):
    answers(app, monkeypatch, SteamLiveError("no"))
    page = open_page(app, tmp_path)
    press(app, HIDE)
    pump(app, lambda: "nothing was changed" in footer(app))
    assert HIDE in names(page)


def test_the_debugger_is_offered_first(app, tmp_path, monkeypatch):
    answers(app, monkeypatch, True)
    switch = app.non_steam_manager.steam_root / steam_connection.SWITCH
    switch.unlink()
    page = open_page(app, tmp_path)
    press(app, HIDE)
    only_dialog(app).press("Not now")
    assert not switch.exists() and app.config_manager.steam_hiding() == {}
    press(app, HIDE)
    only_dialog(app).press("Turn on")
    pump(app, lambda: SHOW in names(page))
    assert switch.exists()


def test_the_page_shows_what_was_changed_in_steam(app, tmp_path, monkeypatch):
    def look(app_id):
        app.config_manager.note_steam_hiding(app_id, "hidden")
        return True

    monkeypatch.setattr(app.non_steam_manager, "is_hidden_in_steam", look)
    page = open_page(app, tmp_path)
    pump(app, lambda: SHOW in names(page))


def test_a_steam_game_has_no_such_button(app, tmp_path):
    assert HIDE not in names(open_page(app, tmp_path, B))


@pytest.mark.parametrize("geometry", ["1280x800", "1920x1080"])
def test_the_page_with_all_buttons_needs_no_scrolling(temp_config_dir, tmp_path, geometry):
    with open_window(geometry) as app:
        page = open_page(app, tmp_path, vn_info={"description": "A long story. " * 80, "vn_id": "v1"}, has_clean_backup=True)
        pump(app, lambda: page.hiding_looked_up.is_set())
        assert len(page._side_buttons) == 9 and HIDE in texts(page._side)
        assert page._scroll._parent_canvas.yview() == (0.0, 1.0)
