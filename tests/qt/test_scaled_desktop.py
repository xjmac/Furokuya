"""On a desktop scaled to 125%, a picture needs 1.25 times as many dots as pixels of QML. With fewer it looks soft."""

import pytest
from PIL import Image
from PySide6.QtCore import QCoreApplication, QEvent

from furokuya.qt import links
from furokuya.qt.stage import across
from tests.qt.helpers import close, find, opened, wait_until
from tests.qt.test_game_page import ONE, game, host, status  # noqa: F401
from tests.qt.test_library import arm

RATIO = 1.25


def sharp(item) -> bool:
    """One dot of the picture for each dot of the screen, give or take the rounding."""
    dots = item.property("sourceSize")
    return (
        item.width() > 1
        and abs(dots.width() - item.width() * RATIO) < 1
        and abs(dots.height() - item.height() * RATIO) < 1
    )


@pytest.fixture
def scaled():
    window = opened(opening=True)
    window.host.shell.note_pixel_ratio(RATIO)
    try:
        yield window
    finally:
        close(window)


def test_the_opening_and_the_first_page_have_a_dot_for_each_dot_of_the_screen(scaled):
    page = scaled.window.contentItem()
    picture = find(scaled, "openingPicture")
    assert sharp(picture)
    assert abs(picture.width() - page.width()) < 1 and abs(picture.height() - page.height()) < 1
    scaled.host.refresh_data()
    wait_until(lambda: not scaled.host.opening.shown)
    picture = find(scaled, "firstRunPicture")
    assert sharp(picture)
    assert abs(picture.width() - page.width()) < 1


def test_the_empty_library_has_too(scaled, tmp_path):
    host = scaled.host  # noqa: F811
    host.config_manager.config.update(mode="local", local_path=str(tmp_path))
    host.library.populate({})
    wait_until(lambda: host.emptyPage.is_drawn())
    assert sharp(find(scaled, "emptyPicture"))


def test_the_stage_is_made_again_for_another_screen(scaled, monkeypatch, tmp_path):
    specs = [{"id": "900001", "title": "Sample VN", "path": str(tmp_path)}]
    _owned, scan = arm(scaled, monkeypatch, tmp_path, specs)
    scan()
    stage = scaled.host.stage

    def size():
        current = stage._current
        return current and (current[0].width(), current[0].height())

    wait_until(lambda: size() == scaled.host.shell.dots(*stage._picture_size))
    scaled.host.shell.note_pixel_ratio(2.0)
    wait_until(lambda: size() == tuple(side * 2 for side in stage._picture_size))


def test_the_page_of_a_game_is_made_again_for_another_screen(host):  # noqa: F811
    host.game_page.open(ONE, game(ONE, "Sample Lantern", status()), status())
    banner = host.game_page.banner
    wait_until(lambda: banner.shown["url"])
    before = banner._wanted
    host.shell.note_pixel_ratio(2.0)
    assert banner._wanted.size == (before.size[0] * 2, before.size[1] * 2)
    assert banner._wanted.behind == (before.behind[0] * 2, before.behind[1] * 2)


def test_the_window_tells_when_it_comes_to_another_screen(scaled):
    window = scaled.window
    QCoreApplication.sendEvent(window, QEvent(QEvent.Type.DevicePixelRatioChange))
    assert scaled.host.shell.pixelRatio == window.devicePixelRatio() == 1.0
    assert scaled.host.opening._size == (scaled.host.shell.width, scaled.host.shell.height)


def test_a_qr_code_has_whole_dots(scaled):
    scaled.host.opening.close()
    dialog = links.show_link_dialog(scaled.host, "https://vndb.org/v900001")
    wait_until(lambda: find(scaled, "qrCode").property("sourceSize").width() > 1)
    assert sharp(find(scaled, "qrCode"))
    assert dialog.qr_height <= links.QR_PIXELS


def test_wide_art_stays_wide_art_on_a_large_scaled_screen():
    """More dots must not turn it into a small picture in front of itself."""
    art = Image.new("RGB", (1920, 620), "#804020")
    assert across(art, (3840, 900), 2.0).getpixel((40, 450)) == (128, 64, 32)


def test_covers_are_read_with_enough_dots(scaled, monkeypatch, tmp_path):
    """From a file Qt reads as many as ``sourceSize`` says. It asks Python for more on a scaled desktop by itself."""
    _owned, scan = arm(scaled, monkeypatch, tmp_path, [{"id": "900001", "title": "Sample VN", "path": str(tmp_path)}])
    art = scaled.host.cover_manager.get_cached_path("900001")
    art.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (600, 900), "#804020").save(art)
    scaled.host.shell.note_pixel_ratio(2.0)
    scan()
    found = []

    def look(item):
        if item.property("steppedWidth") and item.isVisible():
            found.append(item)
        for child in item.childItems():
            look(child)

    wait_until(lambda: found or look(scaled.window.contentItem()) or found)
    picture = found[0].childItems()[0]
    wait_until(lambda: picture.property("source").toString().startswith("file:"))
    assert picture.property("sourceSize").width() >= found[0].width() * 2
