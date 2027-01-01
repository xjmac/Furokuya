"""Dragging the edge of the window: it goes through many sizes, and each one has to be cheap."""

from unittest.mock import MagicMock

import customtkinter as ctk
import pytest

from furokuya.gui import kept_fonts, look
from furokuya.gui.views import game_detail_view
from furokuya.gui.views.game_detail_view import GamePage
from tests._window import APP_ID, make_game, open_window, pump, show_library

STORY = "A long story about a small town. " * 40


@pytest.fixture
def app(temp_config_dir):
    with open_window("1300x800") as window:
        yield window


def open_page(app, tmp_path):
    game = make_game(tmp_path, vn_info={"description": STORY, "developer": "Sample", "released": "2020"})
    show_library(app, {APP_ID: game})
    page = app.open_game_detail(APP_ID, game)
    pump(app, lambda: page._picture_job is None and page.layout.width == 1300)
    return page


def resize(app, page, size):
    app.geometry(size)
    width = int(size.split("x")[0])
    pump(app, lambda: page.layout.width == width and page._picture_job is None)


def test_a_font_that_was_used_once_stays_loaded(app):
    kept = kept_fonts._of_window()
    assert look.text_width(ctk.CTkFont(size=37), "Sample") == ctk.CTkFont(size=37).measure("Sample")
    label = ctk.CTkLabel(app, text="Sample", font=ctk.CTkFont(size=37))
    held = len(kept._held)
    label.destroy()
    look.text_width(ctk.CTkFont(size=37), "Sample")
    kept_fonts.line_height(ctk.CTkFont(size=37))
    ctk.CTkLabel(app, text="Sample", font=ctk.CTkFont(size=37)).destroy()
    assert len(kept._held) == held and len(kept._canvas.find_all()) == held


def test_fonts_that_look_different_are_measured_apart(app):
    plain, bold = ctk.CTkFont(size=30), ctk.CTkFont(size=30, weight="bold")
    for font in (plain, bold, ctk.CTkFont(size=60)):
        assert look.text_width(font, "Sample novel") == font.measure("Sample novel")
        assert kept_fonts.line_height(font) == font.metrics("linespace")


def test_the_story_stays_while_the_window_is_resized(app, tmp_path):
    page = open_page(app, tmp_path)
    labels, more, held = dict(page._story_labels), page._btn_synopsis_more, len(kept_fonts._of_window()._held)
    assert {"title", "facts", "synopsis"} <= set(labels) and more is not None
    resize(app, page, "1400x860")
    assert page._story_labels == labels and page._btn_synopsis_more is more
    assert labels["synopsis"].cget("wraplength") == page.layout.story
    assert len(kept_fonts._of_window()._held) == held


def test_the_story_comes_back_in_order_after_the_details(app, tmp_path):
    page = open_page(app, tmp_path)
    page._toggle_details()
    page._toggle_details()
    assert page._story.pack_slaves() == [*page._story_labels.values(), page._btn_synopsis_more]
    page._toggle_synopsis()
    assert page._lbl_synopsis.cget("text") == STORY.strip() and page._btn_synopsis_more.cget("text") == "Show less"


def test_a_size_the_window_only_goes_through_builds_no_new_page(app, tmp_path, monkeypatch):
    page = open_page(app, tmp_path)
    again = MagicMock()
    monkeypatch.setattr(app, "_remount_game_page", again)
    monkeypatch.setattr(game_detail_view, "_OTHER_TEXTS_MS", 60_000)  # a busy computer resizes slower than in 0.2 s
    resize(app, page, "1000x700")  # small texts belong here
    assert page._other_texts_job is not None and not page.layout.compact
    resize(app, page, "1300x800")
    assert page._other_texts_job is None
    again.assert_not_called()


def test_the_old_page_stays_until_the_new_one_is_whole(app, tmp_path, monkeypatch):
    page, seen = open_page(app, tmp_path), []
    take_over = GamePage.take_over

    def watched(new, view):
        take_over(new, view)
        seen.append(page.winfo_exists() and page.winfo_ismapped())

    monkeypatch.setattr(GamePage, "take_over", watched)
    app._remount_game_page()
    assert seen == [True] and not page.winfo_exists()
    app.update()
    new = app._game_page
    assert new.winfo_viewable() and new.winfo_width() == app.winfo_width()
    assert app.winfo_containing(new.lbl_title.winfo_rootx() + 5, new.lbl_title.winfo_rooty() + 5).master is new.lbl_title


def test_the_picture_of_the_stage_is_not_drawn_for_every_size(app, tmp_path, monkeypatch):
    show_library(app, {APP_ID: make_game(tmp_path)})
    pump(app, lambda: app.stage._look is not None and app.stage._follow_job is None)
    fit = MagicMock(side_effect=app.stage.fit)
    monkeypatch.setattr(app.stage, "fit", fit)
    app.stage._fitted = 0
    for _ in range(5):
        app.stage.follow_window()
    assert fit.call_count == 1 and app.stage._follow_job is not None
    pump(app, lambda: app.stage._follow_job is None)
    assert fit.call_count == 2  # the last size counts


def test_the_library_gets_its_size_when_settings_close(app, tmp_path):
    show_library(app, {APP_ID: make_game(tmp_path)})
    pump(app, lambda: app.stage._look is not None)
    app._open_settings()
    before = app.stage._size
    app.geometry("1400x860")
    pump(app, lambda: app.library_host.winfo_width() == 1400)
    assert app.stage._size == before
    app._close_settings()
    pump(app, lambda: app.stage._size[0] == 1400)
