"""Icons for QML, drawn at the size that is asked for.

A picture that was drawn small and then stretched goes soft. The provider
draws again at the pixel size Qt asks for, so the lines stay sharp.
"""

from PySide6.QtCore import QSize
from PySide6.QtGui import QImage
from PySide6.QtQml import QQmlImageProviderBase
from PySide6.QtQuick import QQuickImageProvider

from .icons import drawing
from .theme import COLOR_TEXT_PRIMARY


def _ink(text: str) -> str:
    color = text if text.startswith("#") else f"#{text}"
    if len(color) == 7:
        try:
            int(color[1:], 16)
        except ValueError:
            return COLOR_TEXT_PRIMARY
        return color
    return COLOR_TEXT_PRIMARY


def as_qimage(image) -> QImage:
    """A copy Qt owns. The Pillow buffer would die with the Python object."""
    if isinstance(image, QImage):
        return image
    rgba = image.convert("RGBA")
    raw = rgba.tobytes()
    wrapped = QImage(raw, rgba.width, rgba.height, rgba.width * 4, QImage.Format.Format_RGBA8888)
    return wrapped.copy()


class PictureProvider(QQuickImageProvider):
    """``image://picture/<key>``. A new key is a new picture: Qt does not keep the old one."""

    def __init__(self) -> None:
        super().__init__(QQmlImageProviderBase.ImageType.Image)
        self._images: dict[str, QImage] = {}
        self._version = 0

    def put(self, name: str, image) -> str:
        self._version += 1
        key = f"{name}/{self._version}"
        self._images[key] = as_qimage(image)
        # Keep the picture that is still on screen, and drop the ones before it.
        prefix = name + "/"
        older = [item for item in self._images if item.startswith(prefix) and item != key]
        older.sort(key=lambda item: int(item.rsplit("/", 1)[-1]))
        for item in older[:-1]:
            del self._images[item]
        return key

    def requestImage(self, image_id: str, size: QSize, requested: QSize) -> QImage:
        del requested
        image = self._images.get(image_id)
        if image is None:
            image = QImage(1, 1, QImage.Format.Format_RGBA8888)
            image.fill(0)
        size.setWidth(image.width())
        size.setHeight(image.height())
        return image

    def forget(self, start: str) -> None:
        """Drop the pictures whose names begin like this."""
        for key in [key for key in self._images if key.startswith(start)]:
            del self._images[key]

    def clear(self) -> None:
        self._images.clear()


class IconProvider(QQuickImageProvider):
    """``image://furokuya/<name>/<pixels>/<ink>``."""

    def __init__(self) -> None:
        super().__init__(QQmlImageProviderBase.ImageType.Image)

    def requestImage(self, image_id: str, size: QSize, requested: QSize) -> QImage:
        parts = [part for part in image_id.split("/") if part != ""]
        name = parts[0] if parts else "close"
        pixels = requested.width() if requested.width() > 0 else 0
        ink = COLOR_TEXT_PRIMARY
        if len(parts) >= 2 and parts[1].isdigit():
            if pixels <= 0:
                pixels = int(parts[1])
            if len(parts) >= 3:
                ink = _ink(parts[2])
        elif len(parts) >= 2:
            ink = _ink(parts[1])
        if pixels <= 0:
            pixels = 24
        image = as_qimage(drawing(name, pixels, ink))
        size.setWidth(image.width())
        size.setHeight(image.height())
        return image
