"""The picture across the top of a game's page, and Furoko in front of it.

Both are made on one worker thread. The window only shows them, so opening a page and
resizing the window never wait for a picture.
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, NamedTuple, Optional, Tuple

from PIL import Image
from PySide6.QtCore import QObject, Qt, Signal, Slot
from PySide6.QtGui import QImage

from . import furoko
from .look import dimmed
from .provider import as_qimage
from .stage import across

logger = logging.getLogger(__name__)

_KEPT = 6
Size = Tuple[int, int]


class Wanted(NamedTuple):
    """One picture. ``pose`` is empty when Furoko does not stand in front of it."""

    app_id: str
    size: Size  # of the screen, not of QML
    pose: str = ""
    behind: Size = (0, 0)  # the window, for the picture far behind a dialog
    ratio: float = 1.0  # how many dots of the screen a pixel of QML is


class Made(NamedTuple):
    wanted: Wanted
    picture: QImage
    her: Optional[QImage]
    her_edge: int  # how wide her shadow is
    behind: Optional[QImage]


def art_files(manager: Any, app_id: str) -> Tuple[Path, Path]:
    return manager.get_cached_hero_path(app_id), manager.get_cached_path(app_id)


def _stamp(manager: Any, app_id: str) -> Tuple[int, ...]:
    found = []
    for path in art_files(manager, app_id):
        try:
            found.append(path.stat().st_mtime_ns)
        except OSError:
            found.append(0)
    return tuple(found)


class BannerMaker(QObject):
    """Makes the last picture that was asked for. What was asked for before that is left out."""

    made = Signal(object)

    def __init__(self, host: Any, on_made: Any) -> None:
        super().__init__(host)
        self._host = host
        self._lock = threading.Condition()
        self._next: Optional[Wanted] = None
        self._thread: Optional[threading.Thread] = None
        self._over = False
        self._kept: "OrderedDict[Tuple[Any, ...], Image.Image]" = OrderedDict()
        self._source: Tuple[Any, Optional[Image.Image]] = (None, None)
        self.made.connect(on_made, Qt.ConnectionType.QueuedConnection)

    def ask(self, wanted: Wanted) -> None:
        with self._lock:
            self._next = wanted
            if self._thread is None and not self._over:
                self._thread = threading.Thread(target=self._work, name="FurokuyaBanner", daemon=True)
                self._thread.start()
            self._lock.notify()

    def stop(self) -> None:
        with self._lock:
            self._over = True
            self._lock.notify()

    def _work(self) -> None:
        while True:
            with self._lock:
                while self._next is None and not self._over:
                    self._lock.wait()
                if self._over or self._next is None:
                    return
                wanted, self._next = self._next, None
            try:
                result = self._make(wanted)
                with self._lock:
                    late = self._next is not None or self._over
                if not late:
                    self._host.to_window.send(self.made, result)
            except Exception:
                logger.warning("Could not prepare the picture of a game", exc_info=True)

    def _make(self, wanted: Wanted) -> Made:
        # Without art the picture is Furoko's own. She is not in it twice.
        picture, own = self._across(wanted.app_id, wanted.size, not wanted.pose, wanted.ratio)
        her, edge = None, 0
        if wanted.pose and wanted.size[1] >= furoko.LEAST_HEIGHT:
            her, edge = furoko.in_front(wanted.pose, wanted.size[1])
        behind = None
        if own and wanted.behind[0] > 1:
            behind = self._behind(wanted.app_id, wanted.behind, wanted.ratio)
        # Turned into Qt's pictures here as well, so the window only has to show them.
        return Made(
            wanted, as_qimage(picture), None if her is None else as_qimage(her), edge,
            None if behind is None else as_qimage(behind),
        )

    def _keep(self, key: Tuple[Any, ...], make: Any) -> Image.Image:
        found = self._kept.get(key)
        if found is None:
            found = make()
            self._kept[key] = found
            while len(self._kept) > _KEPT:
                self._kept.popitem(last=False)
        self._kept.move_to_end(key)
        return found

    def _across(self, app_id: str, size: Size, with_her: bool, ratio: float) -> Tuple[Image.Image, bool]:
        """The picture, and whether it is wide art of the game itself."""
        manager = self._host.cover_manager
        stamp = _stamp(manager, app_id)
        for path, changed in zip(art_files(manager, app_id), stamp):
            if not changed:
                continue
            try:
                picture = self._keep(
                    (path, changed, size, ratio), lambda p=path, c=changed: across(self._whole(p, c), size, ratio),
                )
                return picture, bool(stamp[0])
            except Exception as exc:
                logger.warning("Could not use %s for the page of a game: %s", path, exc)
        return self._keep((app_id, size, with_her), lambda: furoko.backdrop(app_id, size, with_her=with_her)), False

    def _whole(self, path: Path, changed: int) -> Image.Image:
        """The file, kept while the window is resized: every size needs it."""
        key = (path, changed)
        if self._source[0] != key or self._source[1] is None:
            with Image.open(path) as picture:
                self._source = (key, picture.convert("RGB"))
        assert self._source[1] is not None
        return self._source[1]

    def _behind(self, app_id: str, size: Size, ratio: float) -> Image.Image:
        changed = _stamp(self._host.cover_manager, app_id)
        return self._keep(
            ("behind", app_id, size, ratio, changed), lambda: dimmed(self._across(app_id, size, True, ratio)[0], 0.72),
        )


class Banner(QObject):
    """What the page shows of it: addresses for QML."""

    changed = Signal()

    def __init__(self, host: Any) -> None:
        super().__init__(host)
        self._host = host
        self._maker = BannerMaker(host, self._show)
        self._wanted: Optional[Wanted] = None
        self.shown: Dict[str, Any] = {"url": "", "herUrl": "", "herWidth": 0.0, "herHeight": 0.0, "herRight": 0.0}
        self.behind: Tuple[str, Size] = ("", (0, 0))
        self._scale = 1.0

    def ask(self, app_id: str, size: Size, pose: str, window: Size, scale: float) -> None:
        real = (max(round(size[0] * scale), 1), max(round(size[1] * scale), 1))
        wanted = Wanted(str(app_id), real, pose, (round(window[0] * scale), round(window[1] * scale)), scale)
        if wanted == self._wanted:
            return
        before, self._wanted, self._scale = self._wanted, wanted, scale
        if before is None or before.app_id != wanted.app_id:
            self._forget()
        elif not pose:
            self.shown["herUrl"] = ""
        self._maker.ask(wanted)
        self.changed.emit()

    def again(self) -> None:
        """The files of this game changed."""
        if self._wanted is not None:
            self._maker.ask(self._wanted)

    def leave(self) -> None:
        self._wanted = None
        self._forget()
        self.changed.emit()

    def stop(self) -> None:
        self._maker.stop()

    def behind_dialog(self, app_id: str, size: Size) -> str:
        """The picture of the open game, far away, when there is one for a window of this size."""
        wanted, real = self._wanted, (round(size[0] * self._scale), round(size[1] * self._scale))
        return self.behind[0] if wanted is not None and wanted.app_id == str(app_id) and self.behind[1] == real else ""

    def _forget(self) -> None:
        self.shown.update(url="", herUrl="")
        self.behind = ("", (0, 0))

    @Slot(object)
    def _show(self, made: Made) -> None:
        pictures = self._host.pictures
        if made.wanted != self._wanted or pictures is None or self._host.closed:
            return
        self.shown["url"] = "image://picture/" + pictures.put("banner", made.picture)
        if made.her is None:
            self.shown["herUrl"] = ""
        else:
            scale, height = self._scale, made.wanted.size[1]
            self.shown.update(
                herUrl="image://picture/" + pictures.put("her", made.her), herWidth=made.her.width() / scale,
                herHeight=made.her.height() / scale, herRight=(round(height * 0.17) - made.her_edge) / scale,
            )
        if made.behind is not None:
            self.behind = ("image://picture/" + pictures.put("behind", made.behind), made.wanted.behind)
        self.changed.emit()
