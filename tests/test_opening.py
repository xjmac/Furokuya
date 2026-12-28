"""The picture while Furokuya starts: there first, on top meanwhile, and gone when there is something to see."""

import tkinter
from unittest.mock import MagicMock

import pytest
from PIL import ImageStat

from furokuya.controller_manager import ACTION_UP
from furokuya.gui import opening
from tests._window import APP_ID, make_game, open_window, pump


@pytest.fixture
def app(temp_config_dir):
    with open_window(opening=True) as window:
        yield window


def on_top(window):
    """Tk lists the parts of a window from the lowest to the topmost."""
    return window.tk.splitlist(window.tk.call("winfo", "children", "."))[-1] == str(window.opening._canvas)


@pytest.mark.parametrize("size", [(1280, 800), (1060, 680), (760, 480), (700, 900), (1920, 1080), (3840, 2160)])
def test_the_picture_fills_a_window_of_any_shape_and_has_the_words(size):
    shown = opening.picture(size)
    assert shown.size == size
    width, height = size
    scale = min(width / 1280, height / 800)
    name = shown.crop((round(44 * scale), round(height - 135 * scale), round(310 * scale), round(height - 85 * scale)))
    low, high = name.convert("L").getextrema()
    assert high > 230 and low < 90
    assert min(ImageStat.Stat(shown).stddev) > 20


def test_it_is_painted_before_the_slow_parts_and_nothing_shows_above_it(temp_config_dir, monkeypatch):
    seen = []
    draw = tkinter.Misc.update_idletasks

    def _draw(widget):
        window = widget._root()
        seen.append(window.opening._photo is not None and on_top(window))
        draw(widget)

    monkeypatch.setattr(tkinter.Misc, "update_idletasks", _draw)
    with open_window(opening=True) as app:
        assert seen and all(seen)
        assert app.opening.shown and on_top(app)
        assert app.opening._done == opening.WINDOW_BUILT


def test_it_goes_when_the_first_covers_are_painted(app, tmp_path):
    app._populate_game_list({APP_ID: make_game(tmp_path)}, final=False)
    assert app.opening.shown, "the covers are made, but not painted yet"
    pump(app, lambda: not app.opening.shown)
    assert app._card_entries[0]["card"].winfo_viewable()


def test_it_goes_when_there_is_no_game(app):
    app._populate_game_list({})
    pump(app, lambda: not app.opening.shown)


def test_it_goes_for_the_first_page(app, monkeypatch):
    monkeypatch.setattr(opening, "_LONGEST_PAINT_MS", 60_000)  # the computer that runs the tests may be slow
    app._folder_missing = lambda: True
    drawn_when_closed, close = [], app.opening.close

    def _close():
        drawn_when_closed.append(app.first_run.winfo_viewable() and app.first_run.is_drawn())
        close()

    app.opening.close = _close
    app.refresh_data()
    pump(app, lambda: not app.opening.shown)
    # The page may be drawn once more right afterwards, when the lines at the bottom change its height.
    assert drawn_when_closed == [True]


def test_it_goes_when_the_scan_fails(app):
    app.steam_scanner.get_installed_games = MagicMock(side_effect=OSError("the drive is gone"))
    app.refresh_data()
    pump(app, lambda: not app.opening.shown)


def test_the_bar_moves_with_the_scan_and_never_back(app, tmp_path):
    game = make_game(tmp_path)
    app.steam_scanner.get_installed_games.return_value = {APP_ID: {key: game[key] for key in ("name", "path", "is_installed")}}
    app.vndb_scanner.cache = {APP_ID: {"is_vn": True, "vn_title": "Sample VN", "vn_id": "v900001"}}
    app.opening.close_when_drawn = MagicMock()
    app.refresh_data()
    pump(app, lambda: app.opening.close_when_drawn.called)
    assert app.opening._done == opening.LIBRARY_READ
    app.opening.step(opening.GAMES_FOUND)
    assert app.opening._done == opening.LIBRARY_READ
    pump(app, lambda: not app._scan_running)


def test_whoever_presses_something_gets_the_window(app):
    app._app_focused = True
    app._handle_pad_action(ACTION_UP)
    assert not app.opening.shown


def test_it_follows_the_size_of_the_window(app):
    app.geometry("1000x700")
    pump(app, lambda: app.opening._size == (1000, 700))
    assert (app.opening._photo.width(), app.opening._photo.height()) == (1000, 700)


def test_furokuya_starts_without_the_picture_too(temp_config_dir, monkeypatch, tmp_path):
    monkeypatch.setattr(opening, "PICTURES", tmp_path)
    with open_window(opening=True) as app:
        assert not app.opening.shown
        app._populate_game_list({APP_ID: make_game(tmp_path)})
        assert len(app._card_entries) == 1
