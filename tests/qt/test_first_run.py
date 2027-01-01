"""The page shown until a patch folder is chosen."""

import itertools

import pytest

from furokuya.qt.first_run import HELP, LEGAL, QUESTION, TAGLINE, arrange
from furokuya.qt.look import Font, text_width

from tests.qt.helpers import click, find, resize, wait_until
from tests.qt.test_window_layout import seek_title

SIZES = [(760, 480), (800, 520), (1000, 610), (1280, 800), (1000, 1000), (1920, 1080)]
_HER_RATIO = 1576 / 1024


def _show(window):
    window.host.refresh_data()
    wait_until(lambda: window.host.firstRun.is_drawn())


@pytest.mark.parametrize("size", SIZES)
def test_the_first_page_fits(size):
    width, height = size
    her, _logo, texts, buttons = arrange(width, height)
    left, top, wide = her
    assert top >= 0
    sprite_h = round(wide * _HER_RATIO)
    assert top + sprite_h * 0.45 <= height
    joined = " ".join(line for text in texts for line in text.lines)
    assert TAGLINE in joined and QUESTION in joined and HELP in joined
    if width >= 1000 and height >= 610:
        assert LEGAL in joined
    ends = [
        text.x + max(text_width(Font(text.size, bold=text.bold), line) for line in text.lines)
        for text in texts
    ]
    assert max(ends) <= left
    choose = next(button for button in buttons if button["itemName"] == "firstChoose")
    share = next(button for button in buttons if button["itemName"] == "firstShare")
    add = next(button for button in buttons if button["itemName"] == "firstAdd")
    taken = [(text.y, text.y + len(text.lines) * text.step) for text in texts]
    taken += [
        (choose["placeY"], choose["placeY"] + choose["high"]),
        (add["placeY"], add["placeY"] + add["high"]),
    ]
    ordered = sorted(taken)
    assert all(above[1] <= below[0] + 1 for above, below in itertools.pairwise(ordered))
    assert share["placeX"] >= choose["placeX"] + choose["wide"]
    for button in buttons:
        assert button["high"] >= 44
        assert button["placeX"] >= 0
        assert button["placeY"] >= 0
        assert button["placeX"] + button["wide"] <= width
        assert button["placeY"] + button["high"] <= height


def test_the_page_offers_every_button(empty):
    _show(empty)
    host = empty.host
    assert host._empty_folder
    assert host.shell.libraryBar is False
    assert find(empty, "chipAll").isVisible() is False
    assert host.input.focusName == "choose folder"
    assert host.input.focusItem == "firstChoose"
    assert host.shell._hint_rows == [("A", "Choose folder")]
    assert host.status.message == ""
    for name in ("firstSettings", "firstChoose", "firstShare", "firstAdd"):
        button = find(empty, name)
        assert button.isVisible()
        assert button.height() >= 44
    assert find(empty, "firstChoose").property("text") == "Choose folder"
    assert find(empty, "firstShare").property("text") == "Use a network share"
    assert find(empty, "firstAdd").property("text") == "Add a game that is not from Steam"
    assert find(empty, "firstSettings").property("text") == "Settings"

    host.handleAction("QUICK_ACTION")
    host.handleAction("NEXT_TAB")
    assert host.input.zone == "LIBRARY"
    assert host.shell.filter == "all"
    assert host.status.message == ""
    seen = []
    for action in ("UP", "UP", "DOWN", "RIGHT", "DOWN", "DOWN", "UP"):
        host.handleAction(action)
        seen.append(host.input.focusName)
    assert seen == ["settings", "settings", "choose folder", "network share", "add", "add", "choose folder"]
    assert host.shell._hint_rows == [("A", "Choose folder")]

    host.handleAction("SELECT")
    picker, = host._open_overlays
    assert picker.title == "Where are your patches?" and picker._form is None
    host.handleAction("BACK")
    wait_until(lambda: not host._open_overlays)
    click(find(empty, "firstShare"))
    wait_until(lambda: host._open_overlays)
    assert host._open_overlays[0]._form is not None
    host.handleAction("BACK")
    assert not host._open_overlays
    click(find(empty, "firstSettings"))
    wait_until(lambda: host.pages.settingsOpen)
    host.request_close_settings()
    wait_until(lambda: host.pages.settingsOpen is False)
    click(find(empty, "firstAdd"))
    assert seek_title(empty) == "Which game do you want to add?"
    host._open_overlays[-1].cancel()
    assert not host._open_overlays
    assert host.firstRun.shown


def test_the_page_fits_the_window(empty):
    _show(empty)
    for width, height in ((1000, 610), (1280, 800), (1920, 1080)):
        resize(empty, width, height)
        wait_until(lambda: empty.host.firstRun.is_drawn() and empty.host.firstRun._size[0] == width)
        page = empty.host.firstRun
        her_left, her_top, wide = page.her
        assert her_top >= 0
        assert her_top + round(wide * _HER_RATIO) * 0.45 <= page._size[1]
        for block in page.blocks():
            assert block[2] <= her_left + 1
            assert 0 <= block[1] and block[3] <= page._size[1]
        words = find(empty, "firstRunPage")
        for name in ("firstChoose", "firstShare", "firstAdd"):
            button = find(empty, name)
            assert button.y() + button.height() <= words.height() + 1
            assert button.x() >= 0
            assert button.x() + button.width() <= min(her_left, words.width()) + 1
