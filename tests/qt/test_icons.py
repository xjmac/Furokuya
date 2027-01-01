"""Every name has an icon, drawn at the size that was asked for."""

from PySide6.QtCore import QSize

from furokuya.qt.icons import NAMES, drawing
from furokuya.qt.provider import IconProvider
from furokuya.qt.theme import COLOR_TEXT_PRIMARY


def test_a_drawing_is_not_the_cached_picture():
    one = drawing("search", 20)
    one.putpixel((0, 0), (1, 2, 3, 4))
    two = drawing("search", 20)
    assert one is not two
    assert two.getpixel((0, 0)) != (1, 2, 3, 4)


def test_every_name_has_a_drawing_of_its_own():
    drawn = {name: drawing(name, 24) for name in NAMES}
    assert all(image.size == (24, 24) and image.getbbox() for image in drawn.values())
    assert len({image.tobytes() for image in drawn.values()}) == len(drawn)
    assert drawing("no-such-icon", 24).size == (24, 24)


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
