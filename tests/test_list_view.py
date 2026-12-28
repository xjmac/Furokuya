"""The library as a list: names on the left, and the selected game large beside them."""

import pytest
from PIL import Image, ImageDraw

from tests._window import make_game, open_window, pump, show_library, texts
from furokuya.controller_manager import ACTION_DOWN
from furokuya.cover_art_manager import CoverArtManager
from furokuya.gui.library_layout import list_layout_for
from furokuya.gui.look import beside_picture, fullest_part, stage_ground
from furokuya.gui.theme import COLOR_CANVAS

WORDS = {"900001": "Ready", "900002": "Patched", "900003": "Missing", "900004": "Clean"}
LONG = "A Very Long Title of a Sample VN That Goes On and On Until Nobody Reads It Any More"


@pytest.fixture(params=["1280x800", "1000x610", "800x520"])
def app(request, temp_config_dir):
    with open_window(request.param) as window:
        window._select_view("List")
        yield window


def settle(app):
    pump(app, lambda: not app._other_sizes_needed() and app._active_render_job is None and app._resize_job is None)
    app.update()


@pytest.fixture
def games(app, tmp_path):
    app._resize_job = None
    names = {**{app_id: f"{word} VN" for app_id, word in WORDS.items()}, "900003": LONG}
    found = {app_id: make_game(tmp_path, app_id, names[app_id], word) for app_id, word in WORDS.items()}
    app.sort_var.set("Ready first")  # the order of WORDS
    show_library(app, found)
    settle(app)
    return found


def select(app, app_id):
    app._focus_card_of(app_id)
    app._focused_zone = "LIBRARY"
    app._apply_focus_visuals()
    pump(app, lambda: app.stage.scene is not None and app.stage.scene.app_id == app_id)
    app.update()


def right_end(widget):
    return widget.winfo_rootx() + widget.winfo_width()


def test_the_list_and_the_selected_game_share_the_window(app, games):
    host, stage, area = app.library_host, app.stage, app.scrollable_games._parent_frame
    assert stage.winfo_ismapped() and stage.beside == app._library_layout.list_width
    assert area.winfo_rooty() - host.winfo_rooty() < 10, "the list begins right below the bar"
    assert right_end(area) <= stage.winfo_rootx() + 1
    assert abs(right_end(stage) - right_end(host)) <= 1
    assert abs(stage.winfo_height() - host.winfo_height()) <= 1
    assert right_end(app._card_entries[0]["card"]) <= stage.winfo_rootx()


def test_the_words_about_the_selected_game_have_room(app, games):
    canvas = app.stage._canvas_area
    for app_id in WORDS:
        select(app, app_id)
        boxes = [canvas.bbox(item) for item in (app.stage._title, app.stage._word, app.stage._line)]
        for left, top, right, bottom in boxes:
            assert left >= 0 and top >= 0
            assert right <= app.stage.winfo_width() and bottom <= app.stage.winfo_height()
        assert boxes[0][3] <= app.stage.button.winfo_y(), "the title ends above the button"
        assert app.stage.button.winfo_x() + app.stage.button.winfo_width() <= boxes[1][0]


def test_a_long_title_ends_before_the_sign_and_is_whole_beside_the_list(app, games):
    row = next(one for one in app._card_entries if one["app_id"] == "900003")["card"]
    title = next(child for child in row.winfo_children() if child.cget("text"))
    assert title.cget("text").endswith("…") and LONG.startswith(title.cget("text")[:-1])
    assert title.winfo_x() + title.winfo_width() < row.winfo_width() - 26
    select(app, "900003")
    assert app.stage._canvas_area.itemcget(app.stage._title, "text").replace("\n", " ").startswith(LONG[:40])


def test_only_a_game_with_a_patch_has_a_sign(app, games):
    pictures = {
        one["app_id"]: sum(child.cget("image") is not None for child in one["card"].winfo_children())
        for one in app._card_entries
    }
    assert pictures == {"900001": 2, "900002": 2, "900003": 1, "900004": 1}


def test_down_selects_the_next_game_and_the_rows_take_its_colour(app, games):
    for app_id, color in (("900001", "#CC3322"), ("900002", "#2244CC")):
        Image.new("RGB", (1920, 620), color).save(app.cover_manager.get_cached_hero_path(app_id), format="JPEG")
    select(app, "900003")
    select(app, "900001")
    red = app.stage.ground
    app._handle_controller_action(ACTION_DOWN)
    pump(app, lambda: app.stage.scene.app_id == "900002" and app.stage.ground != red)
    assert app.stage.ground != COLOR_CANVAS
    assert {one["card"].cget("fg_color") for one in app._card_entries} == {app.stage.ground}
    assert app.scrollable_games.cget("fg_color") == app.stage.ground


def test_the_covers_and_the_list_take_turns(app, games):
    for view, beside in (("Posters", False), ("List", True), ("Posters", False)):
        app._select_view(view)
        settle(app)
        assert bool(app.stage.beside) == beside
        area = app.scrollable_games._parent_frame
        assert (area.winfo_width() > app.library_host.winfo_width() * 0.9) != beside
        assert len(app._card_entries) == len(WORDS)


def test_a_filter_without_games_gives_the_note_the_whole_width(app, games):
    app._select_filter("backup")
    app.update()
    assert not app.stage.winfo_ismapped() and "Nothing matches this filter." in texts(app.scrollable_games)
    assert app.scrollable_games._parent_frame.winfo_width() > app.library_host.winfo_width() * 0.9
    app._select_filter("all")
    settle(app)
    assert app.stage.winfo_ismapped() and app.stage.beside


def test_the_mouse_selects_a_row(app, games):
    app._card_entries[2]["banner_label"]._label.event_generate("<Motion>", x=2, y=2)
    pump(app, lambda: app.stage.scene.app_id == "900003")


def test_the_list_keeps_its_sizes_while_the_window_changes_a_little():
    assert list_layout_for(1280) == list_layout_for(1281) == list_layout_for(1920)
    assert list_layout_for(1000) == list_layout_for(1100)
    assert list_layout_for(800).list_width < list_layout_for(1000).list_width < list_layout_for(1280).list_width


# ------------------------------------------------------------ the picture


def test_the_picture_ends_in_the_colour_of_the_list():
    picture = Image.new("RGB", (720, 756), "#FFFFFF")
    ground = stage_ground(Image.new("RGB", (10, 10), "#3366CC"))
    shown = beside_picture(picture, ground)
    plain = Image.new("RGB", (1, 1), ground).getpixel((0, 0))
    for at in ((0, 0), (0, 400), (360, 755)):
        assert all(abs(one - two) <= 3 for one, two in zip(shown.getpixel(at), plain))
    assert min(shown.getpixel((600, 300))) > 240


@pytest.mark.parametrize("left", [100, 900, 1600])
def test_a_wide_picture_is_cut_where_it_shows_something(tmp_path, left):
    picture = Image.new("RGB", (1920, 620), "#203040")
    draw = ImageDraw.Draw(picture)
    for step in range(0, 200, 20):
        draw.rectangle((left + step, 200, left + step + 10, 500), fill="#F0D0E0")
    begin = fullest_part(picture, (720, 756)) * (1920 - 620 * 720 / 756)
    assert begin <= left and left + 200 <= begin + 620 * 720 / 756
    assert fullest_part(picture, (1280, 382)) == 0.5, "nothing is cut off at the sides"


def test_a_cover_fills_the_place_without_its_title(tmp_path):
    cover = Image.new("RGB", (600, 900), "#406080")
    draw = ImageDraw.Draw(cover)
    for line in range(560, 800, 24):
        draw.rectangle((60, line, 540, line + 11), fill="#FFFFFF")
    manager = CoverArtManager(cache_dir=tmp_path)
    cover.save(manager.get_cached_path("900001"), quality=95)
    shown = manager.banner_picture("900001", size=(720, 756)).convert("L")
    assert shown.size == (720, 756)
    lower = shown.crop((200, 480, 520, 640)).resize((1, 160), Image.Resampling.BOX).tobytes()
    assert max(abs(one - two) for one, two in zip(lower, lower[1:])) < 6
