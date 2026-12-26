"""The parts of the window at the sizes people use: wide desktop, small window, Game Mode."""

from types import SimpleNamespace
from unittest.mock import patch

import customtkinter as ctk
import pytest

from tests._window import APP_ID, make_game, open_window, pump, show_library
from vnpatchmanager.gui.page_layout import page_layout
from vnpatchmanager.steamos_helper import SteamOSHelper

LONG_TITLE = "Sample VN: The Long Road Home After Summer, Complete Edition"


@pytest.fixture
def window(temp_config_dir):
    """Opens the window in a given size. ``game_mode`` as on a Deck."""
    contexts = []

    def _open(geometry, game_mode=False, scaling=1.0):
        contexts.append(patch.object(SteamOSHelper, "is_game_mode", return_value=game_mode))
        contexts[-1].__enter__()
        ctk.set_widget_scaling(scaling)
        contexts.append(open_window(geometry))
        app = contexts[-1].__enter__()
        settle(app)
        return app

    yield _open
    for context in reversed(contexts):
        context.__exit__(None, None, None)
    ctk.set_widget_scaling(1.0)


def settle(app):
    for _ in range(6):
        app.update()


def open_page(app, tmp_path, **status):
    game = make_game(tmp_path, name=LONG_TITLE, **status)
    show_library(app, {APP_ID: game})
    page = app.open_game_detail(APP_ID, game)
    settle(app)
    return page


def inside(widget, parent):
    """True when ``widget`` is drawn in full between the sides of ``parent``, with the room it asks for."""
    left = widget.winfo_rootx() - parent.winfo_rootx()
    return left >= 0 and left + max(widget.winfo_width(), widget.winfo_reqwidth()) <= parent.winfo_width()


# ------------------------------------------------------------ the page of a game fills the window

SIZES = pytest.mark.parametrize(
    "geometry, scaling",
    [("1280x800", 1.0), ("1000x610", 1.0), ("800x520", 1.0), ("1920x1080", 1.0), ("1700x900", 1.5), ("1280x800", 1.5)],
)
STORY = "A long story about a small town. " * 40


@SIZES
@pytest.mark.parametrize("word", ["Ready", "Patched", "Missing"])
def test_everything_on_the_page_has_room(window, tmp_path, geometry, scaling, word):
    app = window(geometry, scaling=scaling)
    page = open_page(app, tmp_path, word=word, vn_info={"description": STORY, "vn_id": "v1"}, has_clean_backup=True)
    assert not app.library_host.winfo_ismapped() and not app.header.winfo_ismapped()
    assert page.winfo_width() == app.winfo_width()
    assert app.lbl_prompt_hints.winfo_rooty() + app.lbl_prompt_hints.winfo_height() <= app.winfo_rooty() + app.winfo_height()
    for widget in (page.lbl_title, page._lbl_synopsis, page._strip.word, *page._strip.lines, *page._action_buttons):
        assert inside(widget, page), widget
    story, side = page._story, page._side
    assert story.winfo_rootx() + story.winfo_width() <= side.winfo_rootx()
    (primary,) = page._strip.buttons
    assert primary.winfo_rooty() + primary.winfo_height() <= app.winfo_rooty() + app.winfo_height()


@pytest.mark.parametrize("geometry", ["1280x800", "1920x1080"])
def test_the_page_needs_no_scrolling_in_a_large_window(window, tmp_path, geometry):
    page = open_page(window(geometry), tmp_path, vn_info={"description": STORY, "vn_id": "v1"}, has_clean_backup=True)
    assert page._scroll._parent_canvas.yview() == (0.0, 1.0)


def test_the_page_follows_the_window(window, tmp_path):
    app = window("1280x800")
    page = open_page(app, tmp_path, vn_info={"description": STORY})
    app.geometry("1200x760")
    pump(app, lambda: page.layout.width == 1200 and page._picture_job is None)
    settle(app)
    assert app._game_page is page and page._banner.winfo_width() == 1200
    assert all(inside(widget, page) for widget in page._action_buttons)
    app.geometry("1000x610")  # smaller texts everywhere, so the page is built again
    pump(app, lambda: app._game_page is not page and app._game_page.layout.compact)
    settle(app)
    assert all(inside(widget, app._game_page) for widget in app._game_page._action_buttons)


def test_the_page_is_not_replaced_while_tk_draws_it(window, tmp_path):
    """customtkinter runs the idle calls in the middle of its drawing. Tk crashed there when the page went."""
    app = window("1280x800")
    page = open_page(app, tmp_path)
    with patch.object(page, "_measure", return_value=page_layout(1000, 566)):
        page._resized(SimpleNamespace(width=1000, height=566))
        app.update_idletasks()
        assert app._game_page is page
        pump(app, lambda: app._game_page is not page)


@pytest.mark.parametrize("geometry, scaling", [("1280x800", 1.0), ("1700x900", 1.5)])
def test_settings_open_beside_the_page_in_a_wide_window(window, tmp_path, geometry, scaling):
    app = window(geometry, scaling=scaling)
    open_page(app, tmp_path)
    app._open_settings()
    settle(app)
    assert app.settings_host.winfo_width() == 480 * scaling
    assert all(inside(widget, app.settings_host) for widget in app._settings_targets() if widget.winfo_ismapped())


# ------------------------------------------------------------ full-window Settings


@pytest.mark.parametrize("geometry, game_mode", [("1280x800", True), ("1060x680", False)], ids=["game-mode", "small"])
def test_the_footer_stays_visible_in_full_window_settings(window, geometry, game_mode):
    app = window(geometry, game_mode=game_mode)
    app._open_settings()
    settle(app)
    host = app.settings_host
    assert host.winfo_width() == app.winfo_width() and not app.header.winfo_ismapped()
    bottom = host.winfo_y() + host.winfo_height()
    for widget in (app.lbl_status, app.progress_bar):
        assert widget.winfo_ismapped()
        assert widget.winfo_rooty() - app.winfo_rooty() >= bottom
    assert app.btn_save.winfo_rooty() + app.btn_save.winfo_height() <= app.winfo_rooty() + bottom
    app._close_settings()
    settle(app)
    assert not host.winfo_ismapped() and app.header.winfo_ismapped()


def test_settings_follow_a_change_of_the_window_width(window):
    app = window("1280x800")
    app._open_settings()
    settle(app)
    for geometry, width in (("1000x700", 1000), ("1280x800", 480)):
        app.geometry(geometry)
        settle(app)
        assert app.settings_host.winfo_width() == width


def test_a_missing_folder_is_named_next_to_its_field(window, tmp_path):
    app = window("1060x680")
    app._open_settings()
    settle(app)
    assert not app.lbl_folder_error.winfo_ismapped()
    app.entry_local_path.insert(0, str(tmp_path / "missing"))
    app.save_settings()
    settle(app)
    label = app.lbl_folder_error
    assert "does not exist" in label.cget("text") and label.winfo_ismapped()
    assert label.winfo_rooty() > app.entry_local_path.winfo_rooty()

    app.entry_local_path.delete(0, "end")
    app.entry_local_path.insert(0, str(tmp_path))
    app.save_settings()
    settle(app)
    assert not label.winfo_ismapped()


def test_settings_name_the_folder_the_last_scan_could_not_read(window):
    from vnpatchmanager.scan_status import FAILED, ScanStatus

    app = window("1060x680")
    app.repo.scan_status = ScanStatus(state=FAILED, message="VNPM may not read the patch folder.")
    app._open_settings()
    assert app.lbl_folder_error.cget("text") == "VNPM may not read the patch folder."


# ------------------------------------------------------------ list rows


def test_list_rows_are_wide_after_the_posters(window, tmp_path):
    app = window("1280x800")
    show_library(app, {str(900001 + n): make_game(tmp_path, str(900001 + n)) for n in range(6)})
    settle(app)
    assert app._poster_col_count > 1
    app._select_view("List")
    settle(app)
    row, area = app._card_entries[0]["card"], app.scrollable_games
    assert row.winfo_width() >= area.winfo_width() - 40
    app._select_view("Posters")
    settle(app)
    assert app._card_entries[1]["card"].winfo_x() > app._card_entries[0]["card"].winfo_x()
