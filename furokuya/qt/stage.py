"""The selected game, large above the covers or beside the list.

The picture and the colour under it are prepared away from the window. The
window only shows them, and fades from one game to the next in the same step
so a colour is never seen without its picture.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections import OrderedDict
from typing import Any, Dict, NamedTuple, Optional, Tuple

from PIL import Image, ImageOps
from PySide6.QtCore import Property, QObject, QTimer, Signal, Slot
from PySide6.QtGui import QImage

from .furoko import backdrop
from .library_layout import STAGE_STATUS, LibraryLayout, is_compact, stage_height
from .look import (
    Font,
    beside_picture,
    first_lines,
    fullest_part,
    in_front_of_itself,
    line_height,
    soft_below,
    stage_ground,
    stage_picture,
    text_width,
    wrapped,
)
from .provider import as_qimage
from .theme import COLOR_CANVAS, COLOR_ON_PRIMARY, COLOR_SELECTED_HOVER, mixed

logger = logging.getLogger(__name__)

_KEPT_PIXELS = 14_000_000  # at most 56 MB: more than a row of games in a large window
_KEPT_AT_LEAST = 6
_STEP_MS = 60  # a held direction changes the game this often at most
_FADE_S = 0.2
_QUICK_S = 0.08  # the fade while the selection moves on
_HURRY_S = 0.03
_FOLLOW_MS = 60
_FOOTER = 44

Size = Tuple[int, int]


class Scene(NamedTuple):
    """What the stage says about one game."""

    app_id: str
    title: str
    facts: str
    ink: str
    word: str
    line: str
    button: str


def across(picture: Image.Image, size: Size, ratio: float = 1.0) -> Image.Image:
    """The wide picture for this place. An upright one is shown whole, in front of itself.

    ``size`` is in dots of the screen, and ``ratio`` how many of them a pixel of QML is."""
    upright, shape = picture.width < picture.height, size[0] / max(size[1], 1)
    if shape < 1.3 and upright:
        fitted = ImageOps.fit(picture, size, method=Image.Resampling.BICUBIC, centering=(0.5, 0.3))
        return soft_below(fitted)
    if upright or picture.width < size[0] / ratio * 0.55:
        return in_front_of_itself(picture, size)
    if shape < 2:
        centering = (fullest_part(picture, size), 0.4)
        return ImageOps.fit(picture, size, method=Image.Resampling.BICUBIC, centering=centering)
    return ImageOps.fit(picture, size, method=Image.Resampling.BICUBIC, centering=(0.5, 0.4))


class Stage(QObject):
    """Picture, ground and words for the selected game."""

    changed = Signal()
    groundChanged = Signal()
    fadingChanged = Signal()
    ready = Signal(object, object, str)

    def __init__(self, host: Any) -> None:
        super().__init__(host)
        self._host = host
        self._scene: Optional[Scene] = None
        self._pending: Optional[Scene] = None
        self._shown = False
        self._listing = False
        self._layout = LibraryLayout(False, 32, 3, (160, 215), (0, 0))
        self._picture_size: Size = (0, 0)
        self._pane = 0
        self._cover_top = 0
        self._list_width = 0
        self._picture_height = 0
        self._compact = False
        self._text_stamp: Any = None
        self._ground = COLOR_CANVAS
        self._base = ""
        self._top = ""
        self._fade = 0.0
        self._title = ""
        self._facts = ""
        self._word = ""
        self._line = ""
        self._button = ""
        self._ink = COLOR_ON_PRIMARY
        self._hover = COLOR_ON_PRIMARY
        self._title_size = 34
        self._facts_size = 15
        self._word_size = 20
        self._line_size = 14
        self._button_w = 44
        self._button_h = 44
        self._margin = 32
        self._gap = 22
        self._across = 648
        self._lowest = 24
        self._status_h = 72
        self._most = 2
        self._new_art: Dict[str, int] = {}
        self._cache: "OrderedDict[Any, Tuple[QImage, str]]" = OrderedDict()
        self._current: Optional[Tuple[QImage, str, str]] = None
        self._fade_from: Optional[Tuple[QImage, str, str]] = None
        self._fade_to: Optional[Tuple[QImage, str, str]] = None
        self._fade_t0 = 0.0
        self._fading = False
        self._fade_s = _FADE_S
        self._fading_to: Any = None
        self._after: Optional[Tuple[QImage, str, Any]] = None
        self._changed_at = 0.0
        self._ended_at = 0.0
        self._asked: Any = None
        self._showing: Any = None
        self._target: Any = None
        self.last_fade = 0.0
        self.worker_ident = 0
        self._look_gen = 0
        self._lock = threading.Lock()
        self._halt = threading.Event()
        self._queue: "queue.Queue[Any]" = queue.Queue()
        self._last_fit = 0.0
        self._settle = QTimer(self)
        self._settle.setSingleShot(True)
        self._settle.setInterval(_STEP_MS)
        self._settle.timeout.connect(self._settled)
        self._follow = QTimer(self)
        self._follow.setSingleShot(True)
        self._follow.setInterval(_FOLLOW_MS)
        self._follow.timeout.connect(self._fitted)
        self.ready.connect(self._on_ready)
        self._thread = threading.Thread(target=self._loop, name="stage", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._halt.set()
        self._settle.stop()
        self._follow.stop()
        self._queue.put(None)

    # -- what QML reads

    def _shown_now(self) -> bool:
        return self._shown

    def _list_width_now(self) -> int:
        return self._list_width if self._shown else 0

    def _picture_height_now(self) -> int:
        return self._picture_height if self._shown else 0

    def _cover_top_now(self) -> int:
        return self._cover_top if self._shown and not self._listing else 0

    shown = Property(bool, _shown_now, notify=changed)
    listWidth = Property(int, _list_width_now, notify=changed)
    pictureHeight = Property(int, _picture_height_now, notify=changed)
    coverTop = Property(int, _cover_top_now, notify=changed)
    ground = Property(str, lambda self: self._ground, notify=groundChanged)
    fading = Property(bool, lambda self: self._fading, notify=fadingChanged)
    fade = Property(float, lambda self: self._fade, notify=groundChanged)
    baseUrl = Property(str, lambda self: self._base, notify=changed)
    topUrl = Property(str, lambda self: self._top, notify=changed)
    title = Property(str, lambda self: self._title, notify=changed)
    facts = Property(str, lambda self: self._facts, notify=changed)
    word = Property(str, lambda self: self._word, notify=changed)
    line = Property(str, lambda self: self._line, notify=changed)
    button = Property(str, lambda self: self._button, notify=changed)
    ink = Property(str, lambda self: self._ink, notify=changed)
    buttonHover = Property(str, lambda self: self._hover, notify=changed)
    titleSize = Property(int, lambda self: self._title_size, notify=changed)
    factsSize = Property(int, lambda self: self._facts_size, notify=changed)
    wordSize = Property(int, lambda self: self._word_size, notify=changed)
    lineSize = Property(int, lambda self: self._line_size, notify=changed)
    buttonWidth = Property(int, lambda self: self._button_w, notify=changed)
    buttonHeight = Property(int, lambda self: self._button_h, notify=changed)
    textMargin = Property(int, lambda self: self._margin, notify=changed)
    textGap = Property(int, lambda self: self._gap, notify=changed)
    textAcross = Property(int, lambda self: self._across, notify=changed)
    textLowest = Property(int, lambda self: self._lowest, notify=changed)
    statusHeight = Property(int, lambda self: self._status_h, notify=changed)

    @Slot()
    def press(self) -> None:
        """The button. It belongs to the game on the stage, also when the focus has just moved."""
        try:
            scene = self._scene
            if scene is None:
                return
            game = self._host._all_supported_games.get(scene.app_id)
            if game is None:
                return
            self._host.library.run_card(scene.app_id, game, scene.button)
        except Exception:
            logger.exception("Could not press the stage")

    # -- place and selection

    def fit(self, layout: LibraryLayout, count: int, listing: bool) -> None:
        """The window, the list or the number of games changed."""
        self._layout = layout
        self._listing = listing
        want = count > 0 and (listing or layout.staged)
        self._measure(want)
        self._shown = want
        self.changed.emit()
        now = time.monotonic()
        if self._last_fit and (now - self._last_fit) * 1000 < _FOLLOW_MS:
            self._follow.start()
            return
        self._last_fit = now
        self._fitted()

    def rows_changed(self) -> None:
        """A row above the stage came or went. Only the room between the bars and the covers follows."""
        self._measure(self._shown)
        if self._shown and self._scene is not None:
            self._text_stamp = None  # the title may take a smaller size in a lower room
            self._show_scene(self._scene)
        else:
            self.changed.emit()

    @Slot()
    def _fitted(self) -> None:
        self._last_fit = time.monotonic()
        if self._settle.isActive():
            return
        self._show_scene(self._read())

    def follow(self) -> None:
        """The selected game may have changed. The newest one is shown at the next step."""
        scene = self._read()
        if self._scene is None or scene is None or scene == self._scene:
            self._settle.stop()
            self._show_scene(scene)
            return
        self._pending = scene
        if self._settle.isActive():
            return
        since = (time.monotonic() - self._changed_at) * 1000
        if since >= _STEP_MS:
            self._show_scene(scene)
        else:
            self._settle.start(int(_STEP_MS - since) + 1)

    def note_art(self, app_id: str) -> None:
        """A new picture arrived for this game. The footer is left as it is."""
        app_id = str(app_id)
        self._new_art[app_id] = self._new_art.get(app_id, 0) + 1
        self._cache = OrderedDict((key, value) for key, value in self._cache.items() if key[0] != app_id)
        if self._scene is not None and self._scene.app_id == app_id:
            self._asked = None
            self._showing = None
            self._request()

    @Slot()
    def _settled(self) -> None:
        try:
            self._show_scene(self._pending)
        except Exception:
            logger.exception("Could not show the selected game")

    def _read(self) -> Optional[Scene]:
        library = getattr(self._host, "library", None)
        if library is None or not self._shown:
            return None
        return library.scene_of()

    def _show_scene(self, scene: Optional[Scene]) -> None:
        if not self._shown or scene is None:
            self._clear()
            return
        if self._scene is None or self._scene.app_id != scene.app_id:
            self._changed_at = time.monotonic()
        stamp = (self._pane, self._picture_size, self._compact, self._listing, scene)
        if stamp != self._text_stamp:
            self._scene = scene
            self._compose()
            self._text_stamp = (self._pane, self._picture_size, self._compact, self._listing, scene)
            self.changed.emit()
        else:
            self._scene = scene
        self._request()

    def _clear(self) -> None:
        self._settle.stop()
        self._set_fading(False)
        self._after = None
        self._scene = None
        self._current = None
        self._showing = None
        self._asked = None
        self._text_stamp = None
        self._title = self._facts = self._word = self._line = self._button = ""
        self._base = self._top = ""
        self._fade = 0.0
        self._ground = COLOR_CANVAS
        with self._lock:
            self._look_gen += 1
        self.changed.emit()
        self.groundChanged.emit()

    def _measure(self, want: bool) -> None:
        shell = self._host.shell
        width = max(int(getattr(shell, "width", 0) or 0), 1)
        height = max(int(getattr(shell, "height", 0) or 0), 1)
        self._compact = is_compact(width)
        chrome = self._chrome()
        if not want:
            self._picture_size = (0, 0)
            self._picture_height = 0
            self._cover_top = 0
            self._pane = 0
            self._list_width = 0
            return
        if self._listing:
            self._list_width = self._layout.list_width
            picture_h = max(height - _FOOTER, 1)
            self._picture_size = (max(width - self._list_width, 1), picture_h)
            self._picture_height = picture_h
            self._cover_top = 0
            self._pane = max(height - chrome - _FOOTER, 1)
            return
        self._list_width = 0
        picture_h = stage_height(width, height)
        self._picture_size = (width, max(picture_h, 1))
        self._picture_height = picture_h
        self._cover_top = max(picture_h - chrome, 0)
        self._pane = self._cover_top

    def _chrome(self) -> int:
        shell = self._host.shell
        top = 44 + int(shell.padTop) + int(shell.padBottom)
        if shell.tabsShown:
            top += 44
        if shell.searchShown:
            top += 52
        return top

    def _compose(self) -> None:
        scene = self._scene
        if scene is None:
            return
        compact = self._compact
        beside = self._listing
        margin, gap, across = (24, 16, 560) if compact else (32, 22, 648)
        largest, smaller, most, lowest = (34, 26, 2, 12) if compact else (52, 36, 2, 24)
        if beside:
            across = self._picture_size[0] - margin
            largest, smaller, most, lowest = (30, 26, 3, 20) if compact else (46, 36, 3, 32)
        status_h = STAGE_STATUS[compact]
        button_size = 16 if compact else 18
        button_w = text_width(Font(button_size, bold=True), scene.button) + 52
        button_h = 44 if compact else 48
        across = max(1, min(across, self._picture_size[0]))
        room = max(1, across - margin)
        large = Font(largest, bold=True)
        lines = wrapped(large, scene.title, room)
        size = largest
        if len(lines) > 1:
            size = smaller
            large = Font(smaller, bold=True)
            lines = wrapped(large, first_lines(large, scene.title, room, most), room)
        facts = scene.facts
        facts_size = 15 if compact else 17
        above = 28 if compact else 34
        top = max(self._pane - lowest - status_h, 0)
        under = top - gap
        if facts and under - above < len(lines) * line_height(large):
            facts = ""
        if not facts and under < len(lines) * line_height(large):
            size = 22
            large = Font(22, bold=True)
            lines = [first_lines(large, scene.title, room, 1)]
        self._title = "\n".join(lines)
        self._facts = facts
        self._word = scene.word
        self._line = scene.line
        self._button = scene.button
        self._ink = scene.ink
        self._hover = mixed(scene.ink, COLOR_SELECTED_HOVER, 0.4)
        self._title_size = size
        self._facts_size = facts_size
        self._word_size = 20 if compact else 24
        self._line_size = 14 if compact else 15
        self._button_w = max(button_w, 44)
        self._button_h = button_h
        self._margin = margin
        self._gap = gap
        self._across = across
        self._lowest = lowest
        self._status_h = status_h
        self._most = 1 if size == 22 else most

    # -- the picture

    def _dots(self) -> Size:
        """The size of the picture on the screen."""
        wide, high = self._host.shell.dots(*self._picture_size)
        return wide, high

    def _request(self) -> None:
        scene = self._scene
        size = self._dots()
        if scene is None or size[0] < 2 or size[1] < 2 or not self._shown:
            return
        key = (scene.app_id, size, self._listing)
        self._target = key
        cached = self._cache.get(key)
        if cached is not None:
            self._cache.move_to_end(key)
            self._asked = None
            self._begin(cached[0], cached[1], key)
            self._look_ahead()
            return
        if key == self._asked:
            return
        self._asked = key
        with self._lock:
            self._look_gen += 1
            gen = self._look_gen
        self._queue.put((gen, key, self._new_art.get(key[0], 0)))

    def _look_ahead(self) -> None:
        """The games beside this one, nearest first, so that their pictures are there when the selection moves on."""
        size = self._dots()
        near = [
            (app_id, size, self._listing)
            for app_id in self._host.library.beside(self._scene.app_id if self._scene else "")
        ]
        near = [key for key in near[: self._most_kept() - 1] if key not in self._cache]
        if not near:
            return
        with self._lock:
            self._look_gen += 1
            gen = self._look_gen
        for key in near:
            self._queue.put((gen, key, self._new_art.get(key[0], 0)))

    def _most_kept(self) -> int:
        size = self._dots()
        return max(_KEPT_AT_LEAST, min(_KEPT_PIXELS // max(size[0] * size[1], 1), 24))

    @Slot(object, object, str)
    def _on_ready(self, made: Any, image: object, ground: str) -> None:
        try:
            art, key = made
            if art != self._new_art.get(key[0], 0):
                return  # made before its new picture came
            if not isinstance(image, QImage) or key[1:] != (self._dots(), self._listing):
                return
            self._cache[key] = (image, ground)
            while len(self._cache) > self._most_kept():
                self._cache.popitem(last=False)
            if self._scene is None or key[0] != self._scene.app_id:
                return
            self._asked = None
            self._begin(image, ground, key)
            self._look_ahead()
        except Exception:
            logger.exception("Could not show a prepared picture")

    def _begin(self, image: QImage, ground: str, key: Any) -> None:
        current = self._current
        if current is None or current[0].size() != image.size():
            self._snap(image, ground, key)
        elif self._fading:
            self._next(image, ground, key)
        elif self._showing != key:
            quick = time.monotonic() - self._ended_at < 2 * _FADE_S
            self._start_fade(current, image, ground, key, _QUICK_S if quick else _FADE_S)

    def _snap(self, image: QImage, ground: str, key: Any) -> None:
        self._set_fading(False)
        self._after = None
        url = self._put(image)
        self._current = (image, ground, url)
        self._showing = key
        self._pair(url, "", 0.0, ground)

    def _start_fade(self, current: Tuple[QImage, str, str], image: QImage, ground: str, key: Any, length: float) -> None:
        url = self._put(image)
        self._fade_from = current
        self._fade_to = (image, ground, url)
        self._fading_to = key
        self._fade_s = length
        self._fade_t0 = time.monotonic()
        self._set_fading(True)
        self._pair(current[2], url, 0.0, current[1])

    def _set_fading(self, fading: bool) -> None:
        if fading != self._fading:
            self._fading = fading
            self.fadingChanged.emit()

    @Slot()
    def tick(self) -> None:
        """QML calls this once for each frame it draws, so a fade is as smooth as the screen."""
        try:
            if self._fade_from is None or self._fade_to is None:
                return
            share = (time.monotonic() - self._fade_t0) / self._fade_s
            if share >= 1:
                self._finish()
                return
            share = share * share * (3 - 2 * share)
            ground = mixed(self._fade_from[1], self._fade_to[1], share)
            self._pair(self._fade_from[2], self._fade_to[2], share, ground)
        except Exception:
            logger.exception("Could not fade the stage")
            self._set_fading(False)

    def _finish(self) -> None:
        self.last_fade = time.monotonic() - self._fade_t0
        if self._fade_to is None:
            self._set_fading(False)
            return
        image, ground, url = self._fade_to
        self._current = (image, ground, url)
        self._showing = self._fading_to
        self._ended_at = time.monotonic()
        after, self._after = self._after, None
        if after is not None and after[0].size() == image.size():
            self._start_fade(self._current, after[0], after[1], after[2], _QUICK_S)
            return
        self._set_fading(False)
        self._pair(url, "", 0.0, ground)

    def _next(self, image: QImage, ground: str, key: Any) -> None:
        """A picture for a game that was selected during a fade.

        The running one ends at once instead of being cut off, so each game is seen for a moment while the selection
        moves along a row. Only the newest picture waits behind it.
        """
        if self._fade_to is not None and key == self._fading_to and image is self._fade_to[0]:  # not when its art is new
            self._after = None
            return
        self._after = (image, ground, key)
        now = time.monotonic()
        done = min((now - self._fade_t0) / self._fade_s, 0.99)
        hurried = _HURRY_S / (1 - done)
        if hurried < self._fade_s:
            self._fade_s, self._fade_t0 = hurried, now - done * hurried

    def _pair(self, base: str, top: str, fade: float, ground: str) -> None:
        urls = (base, top) != (self._base, self._top)
        self._base, self._top, self._fade = base, top, fade
        if ground != self._ground:
            self._ground = ground
        self.groundChanged.emit()
        if urls:
            self.changed.emit()

    def _put(self, image: QImage) -> str:
        pictures = getattr(self._host, "pictures", None)
        if pictures is None:
            return ""
        return "image://picture/" + pictures.put("stage", image)

    def _loop(self) -> None:
        while not self._halt.is_set():
            job = self._queue.get()  # ``stop`` puts None
            if job is None:
                return
            try:
                self._run(job)
            except Exception:
                logger.exception("Could not prepare the stage")

    def _run(self, job: tuple) -> None:
        gen, key, art = job
        if gen != self._look_gen:
            return
        image, ground = self._make(*key)
        self._host.to_window.send(self.ready, (art, key), as_qimage(image), ground)

    def _make(self, app_id: str, size: Size, beside: bool) -> Tuple[Image.Image, str]:
        self.worker_ident = threading.get_ident()
        art = self._art(app_id, size)
        ground = stage_ground(art)
        shown = beside_picture(art, ground) if beside else stage_picture(art, ground)
        return shown.convert("RGB"), ground

    def _art(self, app_id: str, size: Size) -> Image.Image:
        manager = getattr(self._host, "cover_manager", None)
        if manager is not None:
            for path in (manager.get_cached_hero_path(str(app_id)), manager.get_cached_path(str(app_id))):
                try:
                    if path.is_file() and path.stat().st_size > 0:
                        with Image.open(path) as picture:
                            return across(picture.convert("RGB"), size, self._host.shell.pixelRatio)
                except Exception:
                    logger.debug("Could not use %s for the stage", path, exc_info=True)
        return backdrop(str(app_id), size, with_her=True)
