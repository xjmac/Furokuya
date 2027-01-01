"""Whether everything on the page of a game has room, and what stays where it is when something changes."""

import pytest

from furokuya.qt import patch_question
from furokuya.qt.patch_question import options
from furokuya.scan_status import COMPLETE, ScanStatus
from tests.qt.helpers import find, resize, seek, wait_until
from tests.qt.test_game_page import COPIES, ONE, STORY, change, host, question, settle, show, status  # noqa: F401
from tests.qt.test_luna_settings import app  # noqa: F401
from tests.qt.test_patching import press  # noqa: F401
from tests.qt.test_settings_page import opened

SIZES = [(1280, 800), (1000, 610), (1920, 1080), (800, 480)]


def place(item):
    return item.mapRectToScene(item.boundingRect())


@pytest.mark.parametrize("word", ["Ready", "Patched", "Missing", "Clean"])
@pytest.mark.parametrize("size", SIZES)
def test_everything_on_the_page_has_room(host, size, word):  # noqa: F811
    resize(host.box, *size)
    info = status(word, has_clean_backup=True, vn={"description": STORY})
    change(host, ONE, info)
    page = show(host, ONE)
    wait_until(lambda: page.layout.width == size[0])
    story, actions, strip = (find(host.box, name) for name in ("gameStory", "gameActions", "gameStrip"))
    settle(actions)
    settle(story)
    window = host.box.window
    strip_buttons = [find(host.box, "game " + key) for key in [row["key"] for row in page._models["strip"].rows]]
    for button in strip_buttons:
        edge = place(button)
        assert 0 <= edge.left() and edge.right() <= window.width() and edge.bottom() <= window.height()
    for name in ("gameWord", "gameLine1", "gameLine2"):
        text = seek(host.box, name)
        if text is not None and text.isVisible():
            assert place(text).left() + text.property("contentWidth") <= place(strip_buttons[0]).left()
            assert place(text).bottom() <= place(strip).bottom() + 1 and not text.property("truncated"), name
    for before, after in zip(strip_buttons, strip_buttons[1:]):
        assert place(before).right() <= place(after).left()
    assert place(story).right() <= place(actions).left() and place(actions).right() <= window.width()


@pytest.mark.parametrize("size", [(1280, 800), (1920, 1080)])
def test_the_page_needs_no_scrolling_in_a_large_window(host, size):  # noqa: F811
    resize(host.box, *size)
    page = show(host, ONE, has_clean_backup=True)
    page.status_info["vn_info"]["description"] = STORY
    page._changed(hold=False)
    scroll = find(host.box, "gameScroll")
    wait_until(lambda: page.layout.width == size[0] and seek(host.box, "gameSynopsis").property("truncated"))
    wait_until(lambda: 0 < scroll.property("contentHeight") <= scroll.height())


def test_an_open_page_follows_the_size_of_the_window(host):  # noqa: F811
    resize(host.box, 1280, 800)
    page = show(host, ONE, has_clean_backup=True)
    actions = find(host.box, "gameActions")
    wait_until(lambda: place(actions).right() > 1100)
    resize(host.box, 1000, 610)
    wait_until(lambda: page.layout.width == 1000 and place(actions).right() <= 1000)


def test_the_place_in_a_long_text_stays(host):  # noqa: F811
    page = show(host, ONE)
    page.status_info["vn_info"]["description"] = STORY * 5
    page._synopsis_open = True
    page._changed(hold=False)
    scroll = find(host.box, "gameScroll")
    wait_until(lambda: scroll.property("contentHeight") > 3 * scroll.height())
    for _press in range(4):
        host.handleAction("SCROLL_DOWN")
    settle_scroll(scroll)
    before = scroll.property("contentY")
    assert before > 50
    change(host, ONE, status(has_clean_backup=True, vn={"description": STORY * 5}))  # one more button
    settle_scroll(scroll)
    assert scroll.property("contentY") == pytest.approx(before, abs=2)


def settle_scroll(scroll) -> None:
    seen = []

    def still() -> bool:
        seen.append(scroll.property("contentY"))
        return len(seen) > 5 and len(set(seen[-5:])) == 1

    wait_until(still)


@pytest.mark.parametrize("gone", ["the copies", "the game"])
def test_a_line_goes_when_it_no_longer_holds(host, gone):  # noqa: F811
    page = show(host, ONE)
    page._show_left_copies(COPIES)
    page._press("copies")
    assert page.view.value("left") == "copies"
    if gone == "the copies":
        page._show_left_copies([])
    else:
        change(host, ONE, status("Clean", is_installed=False), is_installed=False, path="")
        wait_until(lambda: page._left_copies == [])
    assert page._models["lines"].rows == [] and page.view.value("left") == "story"


# -- the covers of a question


def test_equal_names_can_be_told_apart_and_many_games_scroll(host, monkeypatch):  # noqa: F811
    names = ["Sample VN", "Sample VN"] + [f"Tale {number}" for number in range(10)]
    asked = {**question(), "candidates": [{"app_id": str(at), "name": name} for at, name in enumerate(names)]}
    assert [name for name, _value in options(asked)][:3] == ["Sample VN (App 0)", "Sample VN (App 1)", "Tale 0"]
    resize(host.box, 1000, 610)
    page = show(host, ONE)
    patch_question.ask(host, asked)
    rows = page._models["covers"].rows
    assert len(rows) == 13 and rows[-1]["name"] == "None of these games"
    last, scroll = find(host.box, "game cover "), find(host.box, "gameScroll")
    wait_until(lambda: place(last).top() > place(scroll).bottom())
    press(host, *["DOWN"] * 8, *["RIGHT"] * 4)
    assert page.focused_name() == "cover "
    wait_until(lambda: place(last).bottom() <= place(scroll).bottom() + 1)
    press(host, *["UP"] * 8, "SELECT")  # Cancel, in the strip
    assert not page.confirming and asked["answer"] is None


@pytest.mark.parametrize("fits,line", [
    ([2], "1 patch fits more than one game. Open the game to choose."),
    ([2, 3], "2 patches fit more than one game. Open the game to choose."),
    ([1], "1 patch may be for a game in your list. Open the game to answer."),
    ([1, 2], "2 patches may be for a game in your list. Open the game to answer."),
    ([], ""),
])
def test_the_footer_says_more_than_one_game_only_when_it_is_so(host, monkeypatch, fits, line):  # noqa: F811
    questions = [
        {"patch": f"p{at}", "name": f"p{at}", "answer": None,
         "candidates": [{"app_id": f"90000{number}", "name": f"Sample VN {number}"} for number in range(1, count + 1)]}
        for at, count in enumerate(fits)
    ]
    elsewhere = {"patch": "x", "name": "x", "answer": None, "candidates": [{"app_id": "900077", "name": "a"}, {"app_id": "900078", "name": "b"}]}
    host.repo.scan_status, host.repo.questions = ScanStatus(COMPLETE), [*questions, elsewhere]  # that one has no page
    host.library.show_scan_note()
    assert host.status.message == line
    resize(host.box, 1000, 610)
    host.library.apply()
    assert host.status.message == line


# -- the lake


@pytest.mark.parametrize("section", ["patches", "library", "backups", "artwork", "luna", "advanced"])
def test_every_section_of_the_settings_shows_the_lake(app, section):  # noqa: F811
    opened(app, section)
    lake = find(app.box, "pageLake")
    wait_until(lambda: lake.property("opacity") == 1)
    assert lake.isVisible() and lake.width() == app.box.window.width()
