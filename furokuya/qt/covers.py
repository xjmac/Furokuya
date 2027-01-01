"""Covers for the library.

Qt reads the cover files itself, in its own thread, so the window does not wait for them. The file's mtime is part
of the address: a new file is a new address, and Qt does not keep the previous picture. A game without art gets
``image://covers/<pose>``, which is Furoko.
"""

from __future__ import annotations

import functools
import logging
import queue
import threading
from typing import Any, Callable, Dict, Iterable, Tuple

from PySide6.QtCore import QSize, Qt, QUrl
from PySide6.QtGui import QImage
from PySide6.QtQml import QQmlImageProviderBase
from PySide6.QtQuick import QQuickImageProvider

from ..cover_art_manager import DOWNLOAD_POOL_SIZE
from ..types import LibraryGame
from .furoko import look_name, saying
from .provider import as_qimage

logger = logging.getLogger(__name__)


def _mtime(path: Any) -> int:
    try:
        if path.is_file() and path.stat().st_size > 0:
            return path.stat().st_mtime_ns
    except OSError:
        return 0
    return 0


def cover_version(host: Any, app_id: str) -> int:
    """0 is Furoko. Anything else is the cover file's mtime."""
    manager = getattr(host, "cover_manager", None)
    if manager is None:
        return 0
    return _mtime(manager.get_cached_path(str(app_id)))


def cover_url(host: Any, app_id: str) -> str:
    """The address of the cover, for ``Cover.qml``."""
    version = cover_version(host, app_id)
    if not version:
        return f"image://covers/{look_name(app_id)}"
    url = QUrl.fromLocalFile(str(host.cover_manager.get_cached_path(str(app_id))))
    url.setQuery(f"{version}&{look_name(app_id)}")  # also what ``Cover.qml`` shows when the file is broken
    return url.toString(QUrl.ComponentFormattingOption.FullyEncoded)


@functools.lru_cache(maxsize=24)
def _stand_in(look: str, width: int, height: int) -> QImage:
    fills = Qt.AspectRatioMode.KeepAspectRatioByExpanding
    return as_qimage(saying(look)).scaled(width, height, fills, Qt.TransformationMode.SmoothTransformation)


def draw_ahead(host: Any, app_ids: Iterable[str]) -> None:
    """What she says on these games' covers, drawn in the thread of the scan. The window would stand still for it."""
    for look in {look_name(app_id) for app_id in app_ids if not cover_version(host, app_id)}:
        saying(look)


class CoverProvider(QQuickImageProvider):
    """Furoko, for the games without art, by the name of her pose."""

    def __init__(self) -> None:
        super().__init__(QQmlImageProviderBase.ImageType.Image)

    def requestImage(self, image_id: str, size: QSize, requested: QSize) -> QImage:
        width, height = max(requested.width(), 0) or 160, max(requested.height(), 0) or 240
        image = _stand_in(image_id, width, height)
        size.setWidth(image.width())
        size.setHeight(image.height())
        return image


def prefetch(
    host: Any,
    games: Dict[str, LibraryGame],
    cancel: threading.Event,
    on_cover: Callable[[str], None],
) -> None:
    """Download missing art. ``on_cover`` runs on this worker; the library moves it to the window thread."""
    if not games:
        return
    try:
        host.cover_manager.begin_scan()
    except Exception:
        logger.debug("Could not start a cover scan", exc_info=True)

    pending: "queue.Queue[Tuple[str, Any]]" = queue.Queue()
    for item in games.items():
        pending.put(item)

    def _cancelled() -> bool:
        return cancel.is_set()

    def _fetch(item: Tuple[str, Any]) -> None:
        app_id, gdata = item
        if _cancelled():
            return
        try:
            offline = host.vndb_scanner.is_offline() is True
        except Exception:
            offline = False
        if offline:
            return
        before = cover_version(host, app_id)
        try:
            host.cover_manager.download_cover(str(app_id), game_data=dict(gdata))
        except Exception as exc:
            logger.warning("Cover prefetch failed for app %s: %s", app_id, exc, exc_info=True)
        if _cancelled():
            return
        if cover_version(host, app_id) != before:
            on_cover(str(app_id))
        hero = getattr(host.cover_manager, "download_hero", None)
        if hero is None or _cancelled():
            return
        try:
            if hero(str(app_id), game_data=dict(gdata)):
                found = str(app_id)
                host.run_on_main_thread(lambda found=found: host.follow_stage(found))
        except Exception as exc:
            logger.warning("Hero prefetch failed for app %s: %s", app_id, exc, exc_info=True)

    def _drain() -> None:
        while not _cancelled():
            try:
                item = pending.get_nowait()
            except queue.Empty:
                return
            _fetch(item)

    workers = [threading.Thread(target=_drain, daemon=True) for _ in range(min(DOWNLOAD_POOL_SIZE, len(games)))]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
