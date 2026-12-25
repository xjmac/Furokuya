"""The parts of the window at the sizes people use: wide desktop, small window, Game Mode."""

from unittest.mock import patch

import customtkinter as ctk
import pytest

from tests._window import APP_ID, make_game, open_window, show_library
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


# ------------------------------------------------------------ panels beside the library


@pytest.mark.parametrize(
    "geometry, scaling", [("1280x800", 1.0), ("1100x700", 1.0), ("1700x900", 1.5)], ids=["1280", "1100", "scaled"]
)
def test_the_panels_beside_the_library_have_room_for_their_text(window, tmp_path, geometry, scaling):
    app = window(geometry, scaling=scaling)
    page = open_page(app, tmp_path, vn_info={"description": "A long story. " * 30})
    assert app.library_host.winfo_ismapped()
    assert app.detail_host.winfo_width() == 420 * scaling
    assert inside(page.lbl_title, app.detail_host)
    assert inside(page._lbl_synopsis, app.detail_host)
    assert all(inside(button, app.detail_host) for button in page._action_buttons)

    app._open_settings()
    settle(app)
    assert app.settings_host.winfo_width() == 480 * scaling
    assert all(inside(widget, app.settings_host) for widget in app._settings_targets() if widget.winfo_ismapped())


def test_a_scaled_window_without_room_for_two_panels_shows_one(window, tmp_path):
    app = window("1280x800", scaling=1.5)
    open_page(app, tmp_path)
    assert app._use_full_page() and not app.library_host.winfo_ismapped()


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
