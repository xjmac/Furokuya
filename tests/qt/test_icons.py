"""Icons are the same drawing as the old window, at the size that was asked for."""

from PySide6.QtCore import QSize

from furokuya.gui.icons import drawing as old_drawing
from furokuya.qt.icons import NAMES, drawing
from furokuya.qt.provider import IconProvider
from furokuya.qt.theme import COLOR_TEXT_PRIMARY


def _pixels(image):
    image = image.convert("RGBA")
    flattened = getattr(image, "get_flattened_data", None)
    if flattened is not None:
        return list(flattened())
    return list(image.getdata())


def test_a_drawing_is_not_the_cached_picture():
    one = drawing("search", 20)
    one.putpixel((0, 0), (1, 2, 3, 4))
    two = drawing("search", 20)
    assert one is not two
    assert two.getpixel((0, 0)) != (1, 2, 3, 4)


def test_drawings_match_the_old_icons():
    for name in NAMES:
        assert _pixels(drawing(name, 24)) == _pixels(old_drawing(name, 24)), name
    assert _pixels(drawing("no-such-icon", 24)) == _pixels(old_drawing("no-such-icon", 24))


def test_provider_draws_at_the_requested_size():
    provider = IconProvider()
    size = QSize()
    image = provider.requestImage("search/48/" + COLOR_TEXT_PRIMARY[1:], size, QSize(48, 48))
    assert image.width() == 48
    assert image.height() == 48
    assert size.width() == 48
    drawn = drawing("search", 48, COLOR_TEXT_PRIMARY)
    assert image.pixel(24, 10) == _qcolor(drawn.getpixel((24, 10)))


def _qcolor(pixel) -> int:
    from PySide6.QtGui import QColor

    red, green, blue, alpha = pixel
    return QColor(red, green, blue, alpha).rgba()
