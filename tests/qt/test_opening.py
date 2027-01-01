"""The picture while Furokuya starts: there first, on top meanwhile, and gone when there is something to see."""

from unittest.mock import MagicMock

import pytest
from PIL import ImageStat

from furokuya.controller_manager import ACTION_UP
from furokuya.qt.opening import (
    GAMES_FOUND,
    LIBRARY_READ,
    WINDOW_BUILT,
    _LONGEST_SHOWN_MS,
    closed_picture,
    picture,
)

from tests.qt.helpers import close, find, opened, resize, wait_until
from tests.qt.test_library import arm


@pytest.fixture
def loading():
    window = opened(opening=True)
    try:
        yield window
    finally:
        close(window)


def _sample(tmp_path, count=1):
    specs = []
    for number in range(count):
        folder = tmp_path / f"game{number}"
        folder.mkdir()
        specs.append({
            "id": str(900001 + number),
            "title": f"Sample VN {number + 1}",
            "path": str(folder),
        })
    return specs


@pytest.mark.parametrize("size", [(1280, 800), (1060, 680), (760, 480), (700, 900), (1920, 1080), (3840, 2160)])
def test_the_picture_fills_a_window_of_any_shape_and_has_the_words(size):
    shown = picture(size)
    assert shown.size == size
    width, height = size
    scale = min(width / 1280, height / 800)
    name = shown.crop((round(44 * scale), round(height - 135 * scale), round(310 * scale), round(height - 85 * scale)))
    low, high = name.convert("L").getextrema()
    assert high > 230 and low < 90
    assert min(ImageStat.Stat(shown).stddev) > 20


def test_closed_picture_is_the_workshop_with_a_bar():
    image, bar = closed_picture((1280, 800), "1.2.3")
    assert image.size == (1280, 800)
    left, top, wide = bar
    assert 0 <= left < 1280 and 0 <= top < 800 and wide > 40


def test_it_is_up_before_the_scan_and_covers_the_window(loading):
    host = loading.host
    shade = find(loading, "openingScreen")
    assert host.opening.shown
    assert host.opening.done == WINDOW_BUILT
    assert host.opening.cover == 1
    assert host.opening.url.startswith("image://picture/opening")
    assert shade.property("z") == 200
    assert shade.isVisible()
    assert shade.height() == loading.window.contentItem().height()
    assert find(loading, "openingPicture").isVisible()
    assert find(loading, "openingBar").width() > find(loading, "openingTrack").width() * 0.3


def test_the_library_is_ready_while_the_picture_is_still_up(loading, monkeypatch, tmp_path):
    host = loading.host
    _owned, scan = arm(loading, monkeypatch, tmp_path, _sample(tmp_path, 3))
    arrived = []
    host.library.shown.rowsInserted.connect(lambda *_args: arrived.append(host.opening.cover))
    covers = []
    host.opening.changed.connect(lambda: covers.append((host.opening.cover, host.opening.url)))
    scan()
    assert arrived and arrived[0] == 1
    assert host.library.shown.rowCount() == 3
    wait_until(lambda: not host.opening.shown)
    shrinking = [cover for cover, _url in covers if cover < 1]
    assert len(shrinking) > 5
    assert shrinking == sorted(shrinking, reverse=True)
    rolled = [url for cover, url in covers if cover < 1]
    assert rolled and len(set(rolled)) == 1


def test_it_goes_when_there_is_no_game(loading, tmp_path):
    host = loading.host
    host.config_manager.config["mode"] = "local"
    host.config_manager.config["local_path"] = str(tmp_path)
    host.library.populate({})
    wait_until(lambda: host.emptyPage.is_drawn())
    assert host.opening.shown
    wait_until(lambda: not host.opening.shown)
    assert host.emptyPage.shown
    assert host.library.shown.rowCount() == 0


def test_it_goes_for_the_first_page_only_after_that_page_is_drawn(loading):
    host = loading.host
    host.refresh_data()
    assert host.firstRun.shown and host.opening.shown
    assert not host.firstRun.is_drawn()
    wait_until(lambda: host.firstRun.is_drawn() and host.opening.shown)
    wait_until(lambda: not host.opening.shown)
    assert host.firstRun.is_drawn()
    assert find(loading, "chipAll").isVisible() is False


def test_it_goes_when_the_scan_fails(loading, monkeypatch, tmp_path):
    host = loading.host
    host.config_manager.config["mode"] = "local"
    host.config_manager.config["local_path"] = str(tmp_path)
    monkeypatch.setattr(
        host.steam_scanner, "get_installed_games", MagicMock(side_effect=OSError("the drive is gone")),
    )
    host.refresh_data()
    wait_until(lambda: not host.opening.shown)
    assert "the drive is gone" in host.status.message


def test_the_bar_moves_with_the_scan_and_never_back(loading, monkeypatch, tmp_path):
    host = loading.host
    host.opening.close_when_drawn = lambda *_args, **_kwargs: None
    _owned, scan = arm(loading, monkeypatch, tmp_path, _sample(tmp_path))
    scan()
    assert host.opening.done == LIBRARY_READ
    host.opening.step(GAMES_FOUND)
    assert host.opening.done == LIBRARY_READ
    assert host.opening.shown


def test_a_pad_press_closes_it_at_once(loading):
    host = loading.host
    host._input.app_focused = True
    host._handle_pad_action(ACTION_UP)
    assert not host.opening.shown
    host.handleAction("DOWN")
    assert not host.opening.shown


def test_it_follows_the_size_of_the_window(loading):
    resize(loading, 1000, 700)
    wait_until(lambda: loading.host.opening._size == (1000, 700))
    assert loading.host.opening.url.startswith("image://picture/opening")


def test_furokuya_starts_without_the_picture_too(monkeypatch, tmp_path):
    monkeypatch.setattr("furokuya.qt.opening.PICTURES", tmp_path)
    window = opened(opening=True)
    try:
        assert not window.host.opening.shown
        _owned, scan = arm(window, monkeypatch, tmp_path, _sample(tmp_path))
        scan()
        assert window.host.library.shown.rowCount() == 1
    finally:
        close(window)


def test_it_gets_out_of_the_way_after_the_longest_wait(loading):
    limit = loading.host.opening._limit
    assert limit.interval() == _LONGEST_SHOWN_MS
    limit.stop()
    limit.setInterval(1)
    limit.start()
    wait_until(lambda: not loading.host.opening.shown)


def test_it_stays_until_the_page_behind_it_is_drawn(loading):
    opening, looks = loading.host.opening, []
    opening.close_when_drawn(lambda: looks.append(opening.cover) or len(looks) > 4)
    wait_until(lambda: not opening.shown)
    assert looks[:5] == [1, 1, 1, 1, 1]
