"""The order of the library, its sizes, and the colours around the selected game."""

import pytest
from PIL import Image, ImageDraw, ImageStat
from PySide6.QtCore import QPointF

from furokuya.config_manager import ConfigManager
from furokuya.qt.library_layout import RING_SPACE
from furokuya.qt.library_layout import layout_for, list_layout_for, stage_height
from furokuya.qt.look import beside_picture, fullest_part, letter_cover, stage_ground, stage_picture
from tests.qt.helpers import close, find, opened, resize, wait_until
from tests.qt.test_library_details import all_items
from tests.qt.test_library_use import CLEAN, MISSING, PATCHED, READY, drawn, filled, games, hints, select, shelf, tabs  # noqa: F401

# -- the order


def test_the_order_used_last_is_there_at_the_next_start():
    for before, chosen in (("A-Z", "Rating"), ("Rating", "Ready first")):
        window = opened()
        try:
            assert window.host.shell.sortValue == before
            window.host.shell.selectSort(chosen)
        finally:
            close(window)
    assert ConfigManager().config["library_sort"] == "Ready first"


@pytest.mark.parametrize("stored", [["Newest"], "Newest", 3, None])
def test_an_order_furokuya_does_not_know_means_a_to_z(stored):
    ConfigManager().update_and_save({"library_sort": stored})
    window = opened()
    try:
        assert window.host.shell.sortValue == "A-Z"
    finally:
        close(window)


def test_games_that_can_be_patched_now_come_first(empty, monkeypatch, tmp_path):
    specs = [
        {"id": "900001", "title": "Sample A"},
        {"id": "900002", "title": "Sample B", "patch": True},  # not installed
        {"id": "900003", "title": "Sample C", "patch": True, "path": str(tmp_path)},
    ]
    window = filled(empty, monkeypatch, tmp_path, specs)
    window.host.shell.selectSort("Ready first")
    wait_until(lambda: window.host.library.shown.ids() == ["900003", "900002", "900001"])


def test_typing_filters_the_library_once(shelf, monkeypatch):  # noqa: F811
    applied, apply = [], shelf.host.library.apply
    monkeypatch.setattr(shelf.host.library, "apply", lambda *args, **more: (applied.append(1), apply(*args, **more))[1])
    for typed in ("s", "sa", "sample", "sample b"):
        shelf.host.shell.setSearchText(typed)
    assert applied == [] and shelf.host.library._search_timer.interval() == 60
    assert drawn(shelf) == [PATCHED] and applied == [1]


@pytest.mark.parametrize("words", ["destiny", "900004", "V9004", "  delta "])
def test_a_game_is_found_by_either_title_and_either_number(empty, monkeypatch, tmp_path, words):
    specs = [
        {"id": "900004", "title": "Sample Delta", "vn_id": "v9004", "aliases": ["Wings of Destiny"]},
        {"id": "900001", "title": "Sample Alpha", "vn_id": "v9001"},
    ]
    window = filled(empty, monkeypatch, tmp_path, specs)
    window.host.shell.setSearchText(words)
    assert drawn(window) == ["900004"]


# -- the sizes


@pytest.mark.parametrize("width,height", [(1280, 756), (1000, 566), (1920, 1036)])
def test_a_deck_and_a_desktop_window_have_a_stage_and_a_whole_row_of_covers(width, height):
    layout = layout_for(width, height)
    assert layout.staged and layout.columns >= 7
    assert stage_height(width, height) + layout.cover[1] + 2 * RING_SPACE < height


def test_a_low_window_keeps_the_covers_with_titles():
    assert layout_for(1280, 480) == layout_for(1280)
    assert not layout_for(1280).staged and layout_for(1280).columns == 6


@pytest.mark.parametrize("width", [800, 1000, 1280, 1920])
def test_the_covers_fill_the_library_and_stay_inside(width):
    for layout in (layout_for(width), layout_for(width, 1000)):
        used = layout.columns * (layout.cover[0] + 2 * RING_SPACE + layout.gap[0]) - layout.gap[0]
        room = width - 2 * layout.margin + 2 * RING_SPACE
        assert room - layout.columns < used <= room


def test_the_list_keeps_its_sizes_while_the_window_changes_a_little():
    assert list_layout_for(1280) == list_layout_for(1281) == list_layout_for(1920)
    assert list_layout_for(1000) == list_layout_for(1100)
    assert list_layout_for(800).list_width < list_layout_for(1000).list_width < list_layout_for(1280).list_width


# -- the list


def test_the_list_and_the_selected_game_share_the_window(shelf):  # noqa: F811
    shelf.host.shell.switchView()
    for width in (1280, 1000):
        resize(shelf, width, 800 if width == 1280 else 610)
        beside = list_layout_for(width).list_width
        wait_until(lambda beside=beside: shelf.host.library.columns == 1 and shelf.host.stage.listWidth == beside)
        card = find(shelf, "card" + READY)
        margin = list_layout_for(width).margin
        cover = next(item for item in all_items(card) if item.property("retainWhileLoading") is not None)
        wait_until(lambda cover=cover, margin=margin: cover.mapToScene(QPointF(0, 0)).x() == margin)
        # The ring of the row ends before the scroll bar begins.
        bar = find(shelf, "listBar")
        end, start = card.mapToScene(QPointF(card.width(), 0)).x(), bar.mapToScene(QPointF(bar.property("leftPadding"), 0)).x()
        assert 300 < end < start
        assert bar.mapToScene(QPointF(bar.width(), 0)).x() <= beside
        words = find(shelf, "stageTitle")
        wait_until(lambda words=words, beside=beside: words.mapToScene(words.boundingRect().topLeft()).x() >= beside)
    shelf.host.shell.selectFilter("backup")  # Furoko has the whole width
    wait_until(lambda: not shelf.host.stage.shown and shelf.host.emptyPage.shown)
    shelf.host.shell.selectFilter("all")
    wait_until(lambda: shelf.host.stage.shown)


# -- the colours


@pytest.mark.parametrize("color", ["#FFFFFF", "#FFE0A0", "#3366CC", "#101010", "#FF2020"])
def test_white_text_is_readable_on_the_ground_and_on_the_left_of_the_picture(color):
    art = Image.new("RGB", (640, 212), color)
    ground = stage_ground(art)
    assert sum(ImageStat.Stat(Image.new("RGB", (1, 1), ground)).mean) / 3 < 80
    picture = stage_picture(art, ground)
    assert max(ImageStat.Stat(picture.crop((0, 100, 200, 212))).mean) < 150
    below = Image.new("RGB", (1, 1), ground).getpixel((0, 0))
    assert all(abs(one - other) <= 2 for one, other in zip(picture.getpixel((600, 211)), below))


def test_the_picture_ends_in_the_colour_of_the_list():
    ground = stage_ground(Image.new("RGB", (10, 10), "#3366CC"))
    shown = beside_picture(Image.new("RGB", (720, 756), "#FFFFFF"), ground)
    plain = Image.new("RGB", (1, 1), ground).getpixel((0, 0))
    for at in ((0, 0), (0, 400), (360, 755)):
        assert all(abs(one - two) <= 3 for one, two in zip(shown.getpixel(at), plain))
    assert min(shown.getpixel((600, 300))) > 240


@pytest.mark.parametrize("left", [100, 900, 1600])
def test_a_wide_picture_is_cut_where_it_shows_something(left):
    picture = Image.new("RGB", (1920, 620), "#203040")
    draw = ImageDraw.Draw(picture)
    for step in range(0, 200, 20):
        draw.rectangle((left + step, 200, left + step + 10, 500), fill="#F0D0E0")
    begin = fullest_part(picture, (720, 756)) * (1920 - 620 * 720 / 756)
    assert begin <= left and left + 200 <= begin + 620 * 720 / 756
    assert fullest_part(picture, (1280, 382)) == 0.5, "nothing is cut off at the sides"


@pytest.mark.parametrize("size", [(150, 225), (460, 215)])
def test_a_cover_that_is_not_loaded_shows_the_first_letter(size):
    cover = letter_cover("Synthetic VN", size)
    assert cover.size == size
    # "The" is skipped, and so is what is no letter or digit. A title without any gives an empty cover.
    assert letter_cover("The Synthetic VN", size).tobytes() == cover.tobytes()
    assert letter_cover("\"synthetic\" VN", size).tobytes() == cover.tobytes()
    assert letter_cover("Another VN", size).tobytes() != cover.tobytes()
    assert len(letter_cover("...", size).getcolors()) == 1
