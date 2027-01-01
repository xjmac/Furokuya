"""Resizing does not drop the game page or put the library bar back on it."""

from tests.qt.helpers import find, resize, wait_until


def test_the_game_stays_and_the_header_stays_hidden(empty):
    empty.host.pages.openGame("900001", "Sample VN")
    wait_until(lambda: find(empty, "gamePage").isVisible())
    for width, height in ((1280, 800), (1000, 610), (860, 520)):
        resize(empty, width, height)
        assert empty.host.pages.gameOpen is True
        assert empty.host.pages.gameTitle == "Sample VN"
        assert find(empty, "chipAll").isVisible() is False
        assert find(empty, "gamePage").isVisible()


def test_the_library_comes_back_at_the_same_scroll(empty):
    empty.host.pages.libraryContentHeight = 2400
    flick = find(empty, "libraryContent")
    wait_until(lambda: flick.property("contentHeight") >= 2400)
    flick.setProperty("contentY", 180)
    wait_until(lambda: empty.host.pages._library_y == 180)
    empty.host.pages.openGame("900001", "Sample VN")
    resize(empty, 1280, 800)
    empty.host.pages.closeGame()
    wait_until(lambda: flick.property("contentY") == 180)
    assert empty.host.pages.gameOpen is False
    assert find(empty, "chipAll").isVisible()


def test_settings_stay_over_the_header_when_the_window_changes_size(empty):
    empty.host.openSettings()
    wait_until(lambda: find(empty, "settingsPage").isVisible())
    resize(empty, 1280, 800)
    assert empty.host.pages.settingsOpen is True
    assert find(empty, "chipAll").isVisible() is False
    assert find(empty, "hintBar").isVisible()
    resize(empty, 1000, 610)
    assert find(empty, "settingsPage").isVisible()
    assert find(empty, "chipAll").isVisible() is False
