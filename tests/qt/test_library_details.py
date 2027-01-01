"""What a card, a line of the list and the top of the library show about a game."""

import struct
import zlib

import pytest

from furokuya.qt import errors
from furokuya.qt.constants import PLAY
from furokuya.qt.patch_run import PatchRun
from tests.qt.helpers import find, move_to, resize, wait_until
from tests.qt.test_library_use import CLEAN, MISSING, PATCHED, READY, drawn, filled, footer, games, hide, select, shelf  # noqa: F401

LONG = "The Very Long Sample Tale of the Lantern Keeper Who Counted Seven Paper Boats in the Rain at the End of the Summer"


def texts(item, found=None) -> list:
    """Every text that is drawn in an item, also in what a Loader made."""
    found = [] if found is None else found
    if item.isVisible():
        if item.property("lineCount") is not None:
            found.append(item)
        for child in item.childItems():
            texts(child, found)
    return found


def marks(window) -> dict:
    """The games whose card has a round sign on it."""
    def round_ones(item) -> int:
        own = item.property("radius")
        here = int(own is not None and own > 8 and abs(item.width() - 2 * own) < 1.5)
        return here + sum(round_ones(child) for child in item.childItems())

    return {app_id: round_ones(find(window, "card" + app_id)) > 0 for app_id in (READY, PATCHED, MISSING, CLEAN)}


def huge_png(width: int, height: int) -> bytes:
    """The start of a PNG that says it is this large."""
    def part(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) + part(
        b"IDAT", zlib.compress(b"\0" * 64))


@pytest.mark.parametrize("view", ["Posters", "List"])
def test_only_a_game_with_a_patch_has_a_sign(shelf, view):  # noqa: F811
    if view == "List":
        shelf.host.shell.switchView()
        wait_until(lambda: shelf.host.library.columns == 1)
    wait_until(lambda: marks(shelf) == {READY: True, PATCHED: True, MISSING: False, CLEAN: False})


def test_the_mouse_selects_a_row(shelf):  # noqa: F811
    shelf.host.shell.switchView()
    wait_until(lambda: shelf.host.library.columns == 1 and find(shelf, "card" + MISSING).height() > 0)
    move_to(find(shelf, "card" + MISSING))
    wait_until(lambda: shelf.host.stage._scene is not None and shelf.host.stage._scene.app_id == MISSING)


def long_shelf(window, monkeypatch, tmp_path):
    specs = games(tmp_path)
    specs[0]["title"] = LONG
    return filled(window, monkeypatch, tmp_path, specs)


def test_a_long_title_is_cut_in_the_list_and_has_two_lines_under_a_cover(empty, monkeypatch, tmp_path):
    window = long_shelf(empty, monkeypatch, tmp_path)
    window.host.shell.switchView()
    wait_until(lambda: window.host.library.columns == 1 and find(window, "card" + READY).height() > 0)
    (title,) = [text for text in texts(find(window, "card" + READY)) if text.property("text") == LONG]
    card = find(window, "card" + READY)
    wait_until(lambda: title.property("truncated"))
    assert title.mapToItem(card, title.boundingRect().bottomRight()).x() <= card.width() - 26 - 14
    window.host.shell.switchView()
    resize(window, 1280, 480)  # no room for the top: the covers have their titles below
    wait_until(lambda: not window.host.stage._shown_now() and find(window, "card" + READY).height() > 0)
    (title,) = [text for text in texts(find(window, "card" + READY)) if text.property("text") == LONG]
    wait_until(lambda: title.property("lineCount") == 2 and title.property("truncated"))


@pytest.mark.parametrize("width,height", [(1280, 800), (1000, 610)])
@pytest.mark.parametrize("view", ["Posters", "List"])
def test_the_words_about_the_selected_game_have_room(empty, monkeypatch, tmp_path, view, width, height):
    window = long_shelf(empty, monkeypatch, tmp_path)
    resize(window, width, height)
    if view == "List":
        window.host.shell.switchView()
    for app_id in (READY, PATCHED, MISSING, CLEAN):
        select(window, app_id)
        title, button = find(window, "stageTitle"), find(window, "stageButton")
        wait_until(lambda title=title: title.property("contentWidth") > 0 and title.property("contentWidth") <= title.width() + 1)
        top, start = title.mapToScene(title.boundingRect().topLeft()), button.mapToScene(button.boundingRect().topLeft())
        assert top.x() >= 0 and top.y() >= 0
        assert top.x() + title.property("contentWidth") <= width and top.y() + title.height() <= start.y(), "the title ends above the button"
        assert start.y() + button.height() <= height


def test_a_running_patch_is_said_on_the_stage(shelf):  # noqa: F811
    select(shelf, READY)
    shelf.host._patch_run = PatchRun(READY, "Sample A ready")
    shelf.host.stage.follow()
    wait_until(lambda: (shelf.host.stage.word, shelf.host.stage.button) == ("Patching", "Open"))
    shelf.host._patch_run = None
    assert select(shelf, PATCHED).button == PLAY


def test_a_game_that_cannot_be_kept_hidden_is_hidden_until_closing(shelf, monkeypatch):  # noqa: F811
    note = shelf.host.config_manager.note_hidden_game
    monkeypatch.setattr(shelf.host.config_manager, "note_hidden_game", lambda *args: note(*args) and False)
    hide(shelf, READY)
    assert drawn(shelf) == [PATCHED, MISSING, CLEAN]
    assert footer(shelf).endswith("That could not be saved and counts until Furokuya closes.")


@pytest.mark.parametrize("vndb, manifest, name", [
    ({"vn_title": "Sample Mystery Novel"}, {}, "Sample Mystery Novel"),
    ({"vn_title": "Sample Original", "steam_title": "Sample Part III"}, {}, "Sample Part III"),
    ({}, {"game_name": "Sample Chronicle"}, "Sample Chronicle"),
])
def test_a_game_steam_only_knows_by_number_gets_its_title(empty, vndb, manifest, name):
    host = empty.host
    host.repo.available_patches["990001"] = {"steam_app_id": "990001", **manifest}
    host.vndb_scanner.cache["990001"] = {"is_vn": True, "has_18plus_en_patch": True, **vndb}
    (game,) = host.library.build_supported({"990001": {"name": "Steam App #990001", "path": "", "is_installed": False}}).values()
    assert game["name"] == name
    for title in (name, vndb.get("vn_title", name)):
        assert title.casefold() in game["status_info"]["search_haystack"]


def test_the_library_gets_its_size_when_settings_close(shelf):  # noqa: F811
    shelf.host._open_settings()
    resize(shelf, 1000, 610)
    shelf.host.request_close_settings()
    wait_until(lambda: find(shelf, "card" + READY).width() > 0)
    last = find(shelf, "card" + CLEAN)
    wait_until(lambda: last.mapToScene(last.boundingRect().topRight()).x() <= 1000)
    assert shelf.host.stage._shown_now()


@pytest.mark.parametrize("view", ["Posters", "List"])
@pytest.mark.parametrize("broken", [huge_png(13000, 13000), b"cut off"], ids=["huge", "cut off"])
def test_a_broken_or_huge_cover_is_furoko(shelf, broken, view):  # noqa: F811
    """The first is a few kilobytes that would take hundreds of megabytes in memory."""
    manager = shelf.host.cover_manager
    path = manager.get_cached_path(READY)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(broken)
    if view == "List":
        shelf.host.shell.switchView()
    shelf.scan()

    def picture():
        found = [item for item in all_items(find(shelf, "card" + READY)) if item.property("retainWhileLoading")]
        return found[0] if found else None

    wait_until(lambda: picture() is not None and picture().property("source").toString().startswith("image://covers/"))
    wait_until(lambda: picture().property("paintedWidth") > 0)
    assert manager.set_custom_artwork(READY, path) is False
    # Qt says so in the log, once for each, and that is all that may be there.
    assert errors.qml_warnings() and all("Error decoding" in one for one in errors.qml_warnings())
    errors.clear_qml_warnings()


def all_items(item):
    yield item
    for child in item.childItems():
        yield from all_items(child)
