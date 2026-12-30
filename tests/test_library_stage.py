"""The selected game is shown large above the covers."""

import tkinter
from unittest.mock import MagicMock

import pytest
from PIL import Image, ImageStat

from tests._window import make_game, open_window, pump, show_library, texts
from furokuya.controller_manager import ACTION_QUICK_ACTION, ACTION_RIGHT, ACTION_SEARCH
from furokuya.gui import furoko, games_tab, stage
from furokuya.gui.library_layout import RING_SPACE, layout_for, stage_height
from furokuya.gui.look import stage_ground, stage_picture
from furokuya.gui.theme import COLOR_CANVAS, STRIP_NOTICE, STRIP_READY, ink_of

WORDS = {"900001": "Ready", "900002": "Patched", "900003": "Missing", "900004": "Clean"}


@pytest.fixture(params=["1280x800", "1000x610"])
def app(request, temp_config_dir):
    with open_window(request.param) as window:
        yield window


@pytest.fixture
def deck(temp_config_dir):
    with open_window() as window:
        yield window


def library(app, tmp_path, **status):
    games = {
        app_id: make_game(tmp_path, app_id, f"{word} VN", word, vn_info={"vn_id": f"v{app_id}"}, **status)
        for app_id, word in WORDS.items()
    }
    app.sort_var.set("Ready first")  # the order of WORDS
    show_library(app, games)
    pump(app, lambda: app._library_layout == app._fitting_layout() and app._active_render_job is None)
    return games


def select(app, app_id):
    app._focus_card_of(app_id)
    app._focused_zone = "LIBRARY"
    app._apply_focus_visuals()
    pump(app, lambda: app.stage.scene is not None and app.stage.scene.app_id == app_id)
    return app.stage.scene


def entry(app, app_id):
    return next(one for one in app._card_entries if one["app_id"] == app_id)


# ------------------------------------------------------------ sizes


@pytest.mark.parametrize("width, height", [(1280, 800), (1000, 610)])
def test_a_deck_and_a_desktop_window_have_a_stage_and_a_whole_row_of_covers(width, height):
    layout = layout_for(width, height)
    assert layout.staged and layout.columns == 7
    assert stage_height(width, height) + layout.cover[1] + 2 * RING_SPACE < height


def test_a_low_window_keeps_the_covers_with_titles():
    assert layout_for(1280, 480) == layout_for(1280)
    assert not layout_for(1280).staged


def test_the_stage_ends_where_the_layout_says_and_the_covers_begin_there(app, tmp_path):
    library(app, tmp_path)
    app.update()
    end = app.stage.winfo_rooty() + app.stage.winfo_height() - app.winfo_rooty()
    assert abs(end - stage_height(app.winfo_width(), app.winfo_height())) <= 1
    assert app.scrollable_games._parent_canvas.winfo_rooty() - app.winfo_rooty() >= end


def test_the_search_box_moves_nothing_below_it(deck, tmp_path):
    library(deck, tmp_path)
    before = deck.scrollable_games._parent_canvas.winfo_rooty()
    deck._handle_controller_action(ACTION_SEARCH)
    pump(deck, lambda: deck.search_row.winfo_ismapped())
    pump(deck, lambda: deck.scrollable_games._parent_canvas.winfo_rooty() == before)


def test_the_picture_and_the_title_are_there_again_when_the_stage_comes_back(deck, tmp_path):
    library(deck, tmp_path)
    backdrops = [canvas for frame, canvas, _item in deck.stage.backdrop._parts if frame in (deck, deck.stage)]
    assert all(canvas.winfo_ismapped() for canvas in backdrops)
    deck._select_filter("backup")  # no game has one
    pump(deck, lambda: not deck.stage.winfo_ismapped())
    assert deck.empty_page.is_drawn()
    deck._select_filter("all")
    pump(deck, lambda: deck.stage.winfo_ismapped() and deck._active_render_job is None)
    assert all(canvas.winfo_ismapped() for canvas in backdrops)


# ------------------------------------------------------------ what it says


def test_the_stage_follows_the_selected_card(app, tmp_path):
    library(app, tmp_path)
    assert app.stage.scene.app_id == "900001"
    app._focused_zone = "LIBRARY"
    app._handle_controller_action(ACTION_RIGHT)
    pump(app, lambda: app.stage.scene.app_id == "900002")
    assert app.stage._canvas_area.itemcget(app.stage._title, "text") == "Patched VN"


def test_every_status_has_its_words_and_its_button(deck, tmp_path):
    library(deck, tmp_path)
    said = {app_id: (select(deck, app_id).word, deck.stage.button.cget("text")) for app_id in WORDS}
    assert said == {
        "900001": ("Ready to patch", "Apply patch"),
        "900002": ("Patched", "Play"),
        "900003": ("Patch missing", "Get the patch"),
        "900004": ("No patch known", "Play"),
    }


def test_a_game_that_is_not_installed_cannot_be_patched_from_here(deck, tmp_path):
    library(deck, tmp_path, is_installed=False)
    scene = select(deck, "900001")
    assert scene.button == "Open" and scene.line == "Install the game in Steam first."
    assert select(deck, "900004").button == "Open"  # and it cannot be played


def test_x_does_what_the_button_says_and_the_hint_names_it(deck, tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr(games_tab, "open_link", lambda _app, url: opened.append(url))
    deck.run_play = MagicMock()
    games = library(deck, tmp_path)
    for app_id, step in {"900001": "Apply patch", "900002": "Play", "900003": "Get the patch", "900004": "Play"}.items():
        assert select(deck, app_id).button == step
        assert step in deck.lbl_prompt_hints.cget("text")
    for app_id in ("900002", "900004"):
        select(deck, app_id)
        deck._handle_controller_action(ACTION_QUICK_ACTION)
        deck.run_play.assert_called_with(app_id, games[app_id])
        deck.stage.button.invoke()
    assert deck.run_play.call_count == 4 and deck._game_page is None
    select(deck, "900003")
    deck._handle_controller_action(ACTION_QUICK_ACTION)
    assert opened == ["https://vndb.org/v900003"]


def test_without_a_next_step_x_opens_the_page_and_has_no_hint(deck, tmp_path):
    library(deck, tmp_path, is_installed=False)
    select(deck, "900004")
    hint = deck.lbl_prompt_hints.cget("text")
    assert "Open" in hint and "Play" not in hint and "Apply patch" not in hint
    deck._handle_controller_action(ACTION_QUICK_ACTION)
    assert deck._game_page is not None


def test_a_cover_still_opens_the_page_of_a_game_that_can_be_played(deck, tmp_path):
    deck.run_play = MagicMock()
    games = library(deck, tmp_path)
    deck.press_card("900004", games["900004"])
    assert deck._game_page is not None
    deck.run_play.assert_not_called()


def test_a_patch_that_may_be_for_the_game_is_mentioned(deck, tmp_path):
    deck.repo.questions_for = lambda app_id: [{"answer": None}]
    library(deck, tmp_path)
    scene = select(deck, "900003")
    assert (scene.word, scene.button, scene.ink) == ("Is this your patch?", "Open", ink_of(STRIP_NOTICE))
    assert select(deck, "900001").ink == ink_of(STRIP_READY)


def test_a_running_patch_is_said_on_the_stage(deck, tmp_path):
    library(deck, tmp_path)
    select(deck, "900001")
    deck._patch_run = MagicMock(app_id="900001")
    deck._follow_on_stage()
    pump(deck, lambda: deck.stage.button.cget("text") == "Open")
    assert deck.stage.scene.word == "Patching"


def test_the_button_is_for_the_game_on_the_stage(deck, tmp_path):
    library(deck, tmp_path)
    deck.run_play = MagicMock()
    select(deck, "900002")
    deck._focus_card_of("900004")  # the stage follows a moment later
    deck.stage.button.invoke()
    assert deck.run_play.call_args.args[0] == "900002"


# ------------------------------------------------------------ the covers


def test_only_covers_with_a_patch_have_a_badge(deck, tmp_path):
    library(deck, tmp_path, has_clean_backup=True)

    def corner(app_id):
        cover = entry(deck, app_id)["banner_label"].cget("image").cget("light_image")
        place = (cover.width - 36, cover.height - 36, cover.width - 8, cover.height - 8)
        return cover.crop(place).tobytes(), furoko.cover(app_id, cover.size).crop(place).tobytes()

    assert all(not [text for text in texts(entry(deck, app_id)["card"]) if text] for app_id in WORDS)
    marked = {app_id: corner(app_id)[0] != corner(app_id)[1] for app_id in WORDS}
    assert marked == {"900001": True, "900002": True, "900003": False, "900004": False}
    deck._refresh_banner("900001")  # new art keeps it
    assert corner("900001")[0] != corner("900001")[1]


# ------------------------------------------------------------ the buttons on the picture


def test_the_buttons_of_the_bar_show_the_picture_behind_them(app, tmp_path):
    library(app, tmp_path)
    app.update()
    pictures = set()
    for button in (*app._chip_buttons[:-1], app.btn_search, app._sort_frame, app.btn_settings, app.stage.button):
        assert button.face.winfo_ismapped()
        pictures.add(button.face.itemcget(button.face.behind, "image"))
        left, top = button.face.coords(button.face.behind)
        assert (left, top) == (app.winfo_rootx() - button.winfo_rootx(), app.winfo_rooty() - button.winfo_rooty())
    assert len(pictures) == 1 and "" not in pictures


def test_a_click_on_a_clear_button_presses_it(deck, tmp_path):
    library(deck, tmp_path)
    deck.update()
    face = deck._chip_buttons[1].face
    face.event_generate("<ButtonRelease-1>", x=-5, y=5)  # let go beside it
    assert deck._canonical_filter() == "all"
    face.event_generate("<ButtonRelease-1>", x=5, y=5)
    assert deck._canonical_filter() == "ready"


def test_a_disabled_clear_button_does_nothing(deck, tmp_path):
    library(deck, tmp_path)
    deck.update()
    pressed = MagicMock()
    deck.btn_refresh.configure(command=pressed, state="disabled")
    deck.btn_refresh.face.event_generate("<ButtonRelease-1>", x=5, y=5)
    pressed.assert_not_called()


def test_the_order_on_the_bar_follows_the_menu(deck, tmp_path):
    library(deck, tmp_path)
    deck.update()
    deck.sort_var.set("Z-A")
    face = deck._sort_frame.face
    assert "Z-A" in [face.itemcget(item, "text") for item in face.find_withtag("drawn") if face.type(item) == "text"]


# ------------------------------------------------------------ when there is none



def test_no_match_has_no_stage(deck, tmp_path):
    library(deck, tmp_path)
    deck.search_var.set("nothing like this")
    pump(deck, lambda: not deck.stage.shown)
    deck.search_var.set("")
    pump(deck, lambda: deck.stage.shown)


# ------------------------------------------------------------ the mouse


def test_a_card_under_a_resting_mouse_is_selected(deck, tmp_path):
    library(deck, tmp_path)
    for app_id in ("900002", "900003"):
        below = entry(deck, app_id)["card"]
        while below.winfo_children():
            below = below.winfo_children()[-1]  # the text on the strip, or the cover
        below.event_generate("<Motion>", x=5, y=5)
    pump(deck, lambda: deck.stage.scene.app_id == "900003")
    assert deck._selected_entry()["app_id"] == "900003"


def test_the_mouse_leaves_the_search_box_alone(deck, tmp_path):
    library(deck, tmp_path)
    deck._search_has_keyboard = lambda: True
    zone, card = deck._focused_zone, deck._focused_card_idx
    deck._point_at("900003")
    pump(deck, lambda: deck._point_job is None)
    assert (deck._focused_zone, deck._focused_card_idx) == (zone, card)


# ------------------------------------------------------------ the picture


@pytest.mark.parametrize("color", ["#FFFFFF", "#FF3010", "#20FF40", "#000000"])
def test_white_text_is_readable_on_the_ground_and_on_the_left_of_the_picture(color):
    art = Image.new("RGB", (640, 212), color)
    ground = stage_ground(art)
    assert sum(ImageStat.Stat(Image.new("RGB", (1, 1), ground)).mean) / 3 < 80
    picture = stage_picture(art, ground)
    assert max(ImageStat.Stat(picture.crop((0, 100, 200, 212))).mean) < 150
    below = Image.new("RGB", (1, 1), ground).getpixel((0, 0))
    assert all(abs(one - other) <= 2 for one, other in zip(picture.getpixel((600, 211)), below))


def test_new_art_replaces_the_picture(deck, tmp_path):
    library(deck, tmp_path)
    before, path = deck.stage._painted, deck.cover_manager.get_cached_hero_path("900001")
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (1920, 620), "#204080").save(path, format="JPEG")
    deck._refresh_banner("900001")
    pump(deck, lambda: deck.stage._painted != before)


# ------------------------------------------------------------ from one game to the next


def art(deck, app_id, color):
    path = deck.cover_manager.get_cached_hero_path(app_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (1920, 620), color).save(path, format="JPEG")


def spy(deck, monkeypatch):
    """What the stage and the ground around the covers look like at every step."""
    seen, show = [], deck.stage._show

    def look(shown, settled=True):
        show(shown, settled)
        grounds = {deck.scrollable_games.cget("fg_color"), deck.library_host.cget("fg_color")}
        grounds |= {one["card"].cget("fg_color") for one in deck._entries_in_view()}
        seen.append((shown.picture.getpixel((shown.picture.width - 5, 150)), shown.ground, grounds))

    monkeypatch.setattr(deck.stage, "_show", look)
    return seen


def at_rest(deck, app_id):
    return deck.stage.scene.app_id == app_id and deck.stage._fade_job is None and deck.stage._job is None


def test_the_picture_and_the_colour_around_the_covers_fade_together(deck, tmp_path, monkeypatch):
    art(deck, "900001", "#C02020")
    art(deck, "900002", "#2020C0")
    library(deck, tmp_path)
    pump(deck, lambda: at_rest(deck, "900001"))
    monkeypatch.setattr(stage, "_FADE_S", 1.0)  # several steps on a slow machine too
    red, seen = deck.stage.ground, spy(deck, monkeypatch)
    select(deck, "900002")
    pump(deck, lambda: at_rest(deck, "900002"))
    assert len(seen) > 2
    assert all(grounds == {ground} for _pixel, ground, grounds in seen)
    blues = [pixel[2] for pixel, _ground, _grounds in seen]
    assert blues == sorted(blues) and blues[0] < blues[-1]
    assert seen[-1][1] not in (red, seen[0][1])
    assert {one["ground"] for one in deck._card_entries} == {deck.stage.ground}


def test_a_fade_goes_on_from_what_is_seen_when_another_game_is_selected(deck, tmp_path, monkeypatch):
    for app_id, color in {"900001": "#C02020", "900002": "#2020C0", "900003": "#20C020"}.items():
        art(deck, app_id, color)
    library(deck, tmp_path)
    pump(deck, lambda: at_rest(deck, "900001"))
    monkeypatch.setattr(stage, "_FADE_S", 60.0)
    select(deck, "900002")
    seen = spy(deck, monkeypatch)
    pump(deck, lambda: seen)
    monkeypatch.setattr(stage, "_FADE_S", 0.2)
    select(deck, "900003")
    pump(deck, lambda: at_rest(deck, "900003"))
    assert seen[-1][0][1] > max(seen[-1][0][0], seen[-1][0][2])  # green, and nothing of the first fade came after it


def test_a_fade_ends_when_the_stage_goes_away(deck, tmp_path, monkeypatch):
    art(deck, "900002", "#2020C0")
    library(deck, tmp_path)
    monkeypatch.setattr(stage, "_FADE_S", 60.0)
    select(deck, "900002")
    pump(deck, lambda: deck.stage._fade_job is not None)
    deck.search_var.set("nothing like this")
    pump(deck, lambda: not deck.stage.shown)
    assert deck.stage._fade_job is None
    deck.search_var.set("")
    pump(deck, lambda: deck.stage.shown and deck.stage._look is not None and deck._active_render_job is None)


def test_behind_a_button_that_becomes_wider_is_not_the_colour_of_an_empty_page(deck, tmp_path):
    library(deck, tmp_path)
    pump(deck, lambda: at_rest(deck, "900001"))
    ground = deck.stage.ground
    select(deck, "900003")
    assert tkinter.Misc.cget(deck.stage.button, "background") == ground != COLOR_CANVAS


def test_a_fade_moves_nothing(deck, tmp_path, monkeypatch):
    """A widget that asks for another size on the way would lay the library out again at every step."""
    library(deck, tmp_path)
    pump(deck, lambda: at_rest(deck, "900001"))
    fit = MagicMock(side_effect=deck.stage.fit)
    monkeypatch.setattr(deck.stage, "fit", fit)
    select(deck, "900002")
    pump(deck, lambda: at_rest(deck, "900002"))
    fit.assert_not_called()


def test_the_hints_that_stay_are_not_made_anew(deck, tmp_path):
    library(deck, tmp_path)
    select(deck, "900001")
    before = deck.lbl_prompt_hints.winfo_children()
    select(deck, "900002")
    assert "Play" in deck.lbl_prompt_hints.cget("text") and "Play" in texts(deck.lbl_prompt_hints)
    assert deck.lbl_prompt_hints.winfo_children() == before


@pytest.mark.parametrize("page", ["game", "settings"])
def test_another_window_size_does_not_bring_the_bar_back_over_a_page(deck, tmp_path, page):
    games = library(deck, tmp_path)
    if page == "game":
        deck.open_game_detail("900003", games["900003"])
    else:
        deck._open_settings()
    for size, compact in (("1000x610", True), ("1280x800", False), ("1000x610", True)):
        deck.geometry(size)
        pump(deck, lambda: deck._header_shape[0] is compact)
        assert not deck.header.grid_info()
    if page == "game":
        deck._game_page._go_back()
    else:
        deck._close_settings()
    pump(deck, lambda: deck.header.winfo_ismapped())
    assert deck.header.grid_info()["padx"] == 24  # the margin of the small window
