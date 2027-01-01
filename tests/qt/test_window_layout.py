"""Header, footer, and which bar is visible on which page."""

from PySide6.QtCore import QPointF

from furokuya.qt.theme import COLOR_HINT_BAR, COLOR_PRIMARY

from tests.qt.helpers import click, color_of, find, resize, seek, wait_until


def test_the_header_holds_the_filters_and_the_bare_buttons(empty):
    resize(empty, 1280, 800)
    wait_until(lambda: empty.host.shell.words and find(empty, "btnSearch").property("text") == "Search")
    for name in ("chipAll", "chipReady", "chipPatched", "chipMissing", "chipBackup"):
        chip = find(empty, name)
        assert chip.isVisible()
        assert chip.height() >= 44
    hidden = find(empty, "chipHidden")
    assert hidden.isVisible() is False
    assert hidden.width() == 0
    for name in ("btnSearch", "btnView", "btnScan", "btnAdd", "btnSettings"):
        button = find(empty, name)
        assert button.isVisible()
        assert button.height() >= 44
    sort = find(empty, "btnSort")
    assert sort.isVisible()
    assert sort.height() == 44
    assert find(empty, "btnSearch").property("text") == "Search"
    assert find(empty, "btnScan").property("text") == "Scan"
    assert find(empty, "btnAdd").property("text") == "Add"
    assert find(empty, "btnSettings").property("text") == ""
    assert find(empty, "btnView").property("text") == ""
    assert empty.host.shell.searchShown is False
    assert find(empty, "searchField").isVisible() is False


def test_search_opens_under_the_header_and_the_close_clears_it(empty):
    click(find(empty, "btnSearch"))
    wait_until(lambda: empty.host.shell.searchShown)
    assert find(empty, "searchHint").property("text") == "Search titles"
    assert find(empty, "searchHint").isVisible()
    field = find(empty, "searchField")
    field.setProperty("text", "Sample")
    wait_until(lambda: empty.host.shell.searchText == "Sample")
    button = find(empty, "btnCloseSearch")
    wait_until(lambda: button.isVisible() and button.mapToScene(QPointF(1, 1)).y() > 40)
    click(button)
    wait_until(lambda: empty.host.shell.searchText == "" and empty.host.shell.searchShown is False)


def test_the_footer_is_the_hint_bar_and_a_thin_progress_line(empty):
    bar = find(empty, "hintBar")
    assert bar.height() == 40
    assert color_of(bar) == COLOR_HINT_BAR.lower()
    assert find(empty, "progressBar").height() == 4
    assert empty.host.shell._hint_rows == [
        ("A", "Open"), ("Y", "Search"), ("L1 R1", "Filter"), ("Menu", "Scan"),
    ]
    assert find(empty, "noticeUpdate").property("visible") is False
    assert find(empty, "noticeVndb").property("visible") is False
    assert find(empty, "noticeUpdate").height() == 0


def test_a_chosen_chip_is_a_pink_line_and_the_filter_follows_the_pad(empty):
    click(find(empty, "chipReady"))
    wait_until(lambda: empty.host.shell.filter == "ready")
    assert find(empty, "chipReady").property("chosen") is True
    empty.host.handleAction("NEXT_TAB")
    assert empty.host.shell.filter == "patched"
    empty.host.handleAction("PREV_TAB")
    assert empty.host.shell.filter == "ready"
    chip = find(empty, "chipReady")
    assert color_of(chip.property("background").childItems()[0]) == COLOR_PRIMARY.lower()


def test_a_game_hides_the_header_and_back_returns_to_the_library(empty):
    empty.host.pages.openGame("900001", "Sample VN")
    wait_until(lambda: find(empty, "gamePage").isVisible())
    assert find(empty, "chipAll").isVisible() is False
    assert find(empty, "gameBack").property("text") == "Library"
    assert empty.host.pages.gameTitle == "Sample VN"
    assert empty.host.shell._hint_rows[-1] == ("B", "Back to library")
    click(find(empty, "gameBack"))
    wait_until(lambda: empty.host.pages.gameOpen is False)
    assert find(empty, "chipAll").isVisible()
    assert empty.host.shell._hint_rows[0] == ("A", "Open")


def test_settings_cover_the_header_and_leave_the_footer(empty):
    empty.host.pages.openGame("900001", "Sample VN")
    empty.host.openSettings()
    wait_until(lambda: find(empty, "settingsPage").isVisible())
    assert find(empty, "chipAll").isVisible() is False
    assert find(empty, "gamePage").isVisible()
    settings = find(empty, "settingsPage")
    bar = find(empty, "hintBar")
    assert settings.mapToScene(QPointF(0, settings.height())).y() <= bar.mapToScene(QPointF(0, 0)).y() + 1
    assert empty.host.shell._hint_rows == [("A", "Choose a folder"), ("L1 R1", "Change section"), ("B", "Back to the game")]
    assert "\nFurokuya " in find(empty, "pageLines").property("text")
    click(find(empty, "strip done"))
    wait_until(lambda: empty.host.pages.settingsOpen is False)
    assert empty.host.pages.gameOpen is True
    assert empty.host.shell._hint_rows[-1] == ("B", "Back to library")
    empty.host.pages.closeGame()
    empty.host.openSettings()
    wait_until(lambda: empty.host.shell._hint_rows[-1][1] == "Back to the library")


def test_the_first_run_hides_the_library_bar(empty):
    empty.host.pages.setEmptyFolder(True)
    wait_until(lambda: find(empty, "chipAll").isVisible() is False)
    assert empty.host.shell._hint_rows == [("A", "Select")]


def test_the_sort_list_is_inside_the_window_and_the_view_is_not_saved(empty, monkeypatch):
    saved = []
    monkeypatch.setattr(empty.host.config_manager, "update_and_save", lambda data: saved.append(dict(data)))
    click(find(empty, "btnSort"))
    wait_until(lambda: find(empty, "sortMenu").isVisible())
    empty.host.handleAction("SELECT")
    assert find(empty, "sortMenu").isVisible()
    assert saved == []
    empty.host.shell.moveSort(2)
    empty.host.shell.acceptSort()
    wait_until(lambda: empty.host.shell.sortOpen is False)
    assert empty.host.shell.sortValue == "Rating"
    assert saved == [{"library_sort": "Rating"}]
    assert empty.host.shell.viewName == "Posters"
    click(find(empty, "btnView"))
    wait_until(lambda: empty.host.shell.viewName == "List")
    assert saved == [{"library_sort": "Rating"}]


def test_add_and_artwork_are_pages_in_this_window(empty, monkeypatch):
    monkeypatch.setattr(empty.host.steamgriddb_client, "get_fallback_assets", lambda **_kw: [])
    empty.host.openAddGame()
    assert seek_title(empty) == "Which game do you want to add?"
    empty.host._open_overlays[-1].cancel()
    empty.host.run_custom_artwork("900001", {"name": "Sample VN"})
    assert seek_title(empty) == "Artwork"
    wait_until(lambda: seek(empty, "strip done") is not None)
    click(find(empty, "strip done"))
    wait_until(lambda: not empty.host._open_overlays)
    empty.host.run_custom_artwork("900001", {"name": "Sample VN"})
    empty.host.handleAction("BACK")
    # A page overlay takes the pad. Back on it closes the page.
    wait_until(lambda: not empty.host._open_overlays)


def seek_title(window):
    overlays = getattr(window.host, "_open_overlays", None) or []
    return overlays[-1].title if overlays else ""
