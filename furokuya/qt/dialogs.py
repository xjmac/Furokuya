"""In-window dialogs: confirms and messages, and the pages that sit over the window.

Nothing here blocks. Every answer arrives through a callback. A dialog keeps the
pad and the keyboard to itself, and a second one stacks on the first.
"""

from __future__ import annotations

import logging
import math
from typing import Any, Callable, List, Optional, Sequence, Tuple

from PySide6.QtCore import Property, QAbstractListModel, QModelIndex, QObject, Qt, Signal, Slot

from ..controller_manager import (
    ACTION_BACK,
    ACTION_DOWN,
    ACTION_LEFT,
    ACTION_RIGHT,
    ACTION_SCROLL_DOWN,
    ACTION_SCROLL_UP,
    ACTION_SELECT,
    ACTION_UP,
)
from .button_names import SIGNS, button_name
from .constants import COMPACT_BELOW
from .errors import report
from .look import Font, block_height, line_height, text_width
from .rows import AnyIndex
from .theme import STRIP_NOTICE, STRIP_PATCHED, STRIP_PROBLEM

logger = logging.getLogger(__name__)

STYLE_NORMAL = "normal"
STYLE_PRIMARY = "primary"
STYLE_DANGER = "danger"

WINDOW_MARGIN = 12
_MIN_TEXT_HEIGHT = 80
_MAX_TEXT, _MIN_TEXT = 640, 340
_HINT_BAR = 40
_TEXT_STEP = 2
_TEXT_PAGE = 8
_RING_SPACE = 5
EXTRA_LINES = 4  # the free space a restore needs, on a drive where it may not be enough

_STRIPS = {
    "info": STRIP_PATCHED,
    "question": STRIP_NOTICE,
    "warning": STRIP_NOTICE,
    "error": STRIP_PROBLEM,
}

_DIALOG_ROLES = (
    "title", "body", "strip", "ink", "beside", "margin", "space", "textWidth", "viewHeight",
    "scrolls", "buttonHeight", "titleSize", "bodySize", "buttonSize", "titlePad", "qrSource",
    "qrHeight", "extra", "extraHeight", "toggle", "buttons", "hints", "isTop", "backdrop", "stack",
)
_PAGE_ROLES = ("isTop", "stack", "view")

Option = Tuple[str, Any, str]


def open_overlays(app: Any) -> List["Overlay"]:
    """The pages and dialogs that are open over the window, oldest first."""
    return list(getattr(app, "_open_overlays", None) or [])


def open_dialogs(app: Any) -> List["Overlay"]:
    """The ones that wait for an answer."""
    return [overlay for overlay in open_overlays(app) if not overlay.is_page]


def open_pages(app: Any) -> List["Overlay"]:
    """The pages that add games, and the artwork browser."""
    return [overlay for overlay in open_overlays(app) if overlay.is_page]


class _Rows(QAbstractListModel):
    """One row per open dialog or page. Updates are per row, never a reset."""

    def __init__(self, names: Sequence[str], parent: QObject) -> None:
        super().__init__(parent)
        self._items: List[Any] = []
        self._roles = {Qt.ItemDataRole.UserRole + 1 + index: name.encode() for index, name in enumerate(names)}

    def roleNames(self) -> dict:
        return self._roles

    def rowCount(self, parent: AnyIndex = QModelIndex()) -> int:  # noqa: B008
        if parent.isValid():
            return 0
        return len(self._items)

    def data(self, index: AnyIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid() or not 0 <= index.row() < len(self._items):
            return None
        name = self._roles.get(role)
        if name is None:
            return None
        return self._items[index.row()].value(name.decode())

    def add(self, item: Any) -> None:
        at = len(self._items)
        self.beginInsertRows(QModelIndex(), at, at)
        self._items.append(item)
        self.endInsertRows()

    def drop(self, item: Any) -> None:
        if item not in self._items:
            return
        at = self._items.index(item)
        self.beginRemoveRows(QModelIndex(), at, at)
        del self._items[at]
        self.endRemoveRows()

    def refresh(self, item: Any) -> None:
        if item not in self._items:
            return
        at = self._items.index(item)
        index = self.index(at, 0)
        self.dataChanged.emit(index, index)

    def refresh_all(self) -> None:
        if not self._items:
            return
        self.dataChanged.emit(self.index(0, 0), self.index(len(self._items) - 1, 0))


class Overlay:
    """Covers the window and owns the pad's input while it is open."""

    is_page = False  # True for a page to work on: Furokuya may close while it is open
    fills = False  # it covers the whole window, whether or not it waits for an answer

    def __init__(self, app: Any, title: str) -> None:
        self.app = app
        self.title = title
        self.closed = False

    def fit(self) -> None:
        """Work out the size again."""

    def _take_input(self) -> None:
        registry = getattr(self.app, "_open_overlays", None)
        if registry is None:
            registry = []
            self.app._open_overlays = registry
        registry.append(self)
        stack = getattr(self.app, "_modal_controller_stack", None)
        if stack is None:
            stack = []
            self.app._modal_controller_stack = stack
        stack.append(self.handle_action)

    def alive(self) -> bool:
        return not self.closed

    def lift(self) -> None:
        registry = getattr(self.app, "_open_overlays", None) or []
        if self in registry:
            registry.remove(self)
            registry.append(self)
        stack = getattr(self.app, "_modal_controller_stack", None) or []
        if self.handle_action in stack:
            stack.remove(self.handle_action)
            stack.append(self.handle_action)
        dialogs = getattr(self.app, "dialogs", None)
        if dialogs is not None:
            dialogs.bands.refresh_all()
            dialogs.pages.refresh_all()

    def stop(self) -> None:
        """The window goes away: nothing of this may come later."""

    def close(self) -> None:
        """Remove the dialog without answering it."""
        if self.closed:
            return
        self.closed = True
        stack = getattr(self.app, "_modal_controller_stack", None)
        if stack is not None and self.handle_action in stack:
            stack.remove(self.handle_action)
        registry = getattr(self.app, "_open_overlays", None)
        if registry and self in registry:
            registry.remove(self)
        dialogs = getattr(self.app, "dialogs", None)
        if dialogs is not None:
            dialogs.closed(self)

    def handle_action(self, action: str) -> None:
        if not self.alive():
            self.close()
            dispatch = getattr(self.app, "_handle_controller_action", None)
            if dispatch is not None:
                dispatch(action)
            return
        self.on_action(action)

    def on_action(self, action: str) -> None:
        raise NotImplementedError

    def sync_hints(self) -> None:
        """A pad was connected or taken away."""

    def value(self, name: str) -> Any:
        return None

    def _top(self) -> bool:
        registry = getattr(self.app, "_open_overlays", None) or []
        return bool(registry) and registry[-1] is self

    def _stack(self) -> int:
        registry = getattr(self.app, "_open_overlays", None) or []
        return registry.index(self) if self in registry else 0


class ButtonDialog(Overlay):
    """A band across the window: the title on a coloured strip, then the text and the buttons."""

    def __init__(
        self,
        app: Any,
        title: str,
        body: str,
        options: Sequence[Option],
        on_result: Optional[Callable[[Any], None]],
        *,
        cancel_value: Any = None,
        focus_index: int = 0,
        level: str = "info",
    ) -> None:
        super().__init__(app, title)
        self.body = body
        self.on_result = on_result
        self.cancel_value = cancel_value
        self.options = list(options)
        self.level = level
        self.focus_index = max(0, min(focus_index, len(self.options) - 1)) if self.options else 0
        strip = _STRIPS.get(level, STRIP_NOTICE)
        self.strip_color, self.ink = strip
        self.beside = True
        self.margin, self.space = 48, 28
        self.text_width = _MAX_TEXT
        self.view_height = _MIN_TEXT_HEIGHT
        self.content_height = 0.0
        self.scroll_y = 0.0
        self.scrolls_now = False
        self.button_height, self.title_size, self.body_size, self.button_size = 56, 26, 17, 18
        self.title_pad = 26
        self.qr_source = ""
        self.qr_height = 0.0
        self.qr_block = 0
        self.extra = ""
        self.extra_block = 0
        self.toggle_block = 0
        self.backdrop = ""
        self._hint_rows: List[Tuple[str, str]] = []

    def value(self, name: str) -> Any:
        return {
            "title": self.title,
            "body": self.body,
            "strip": self.strip_color,
            "ink": self.ink,
            "beside": self.beside,
            "margin": self.margin,
            "space": self.space,
            "textWidth": self.text_width,
            "viewHeight": self.view_height,
            "scrolls": self.scrolls_now,
            "buttonHeight": self.button_height,
            "titleSize": self.title_size,
            "bodySize": self.body_size,
            "buttonSize": self.button_size,
            "titlePad": self.title_pad,
            "qrSource": self.qr_source,
            "qrHeight": self.qr_height,
            "extra": self.extra,
            "extraHeight": self.extra_block,
            "toggle": self.toggle_value(),
            "buttons": self._buttons(),
            "hints": self._hint_values(),
            "isTop": self._top(),
            "backdrop": self.backdrop,
            "stack": self._stack(),
        }.get(name)

    def toggle_value(self) -> Any:
        """A switch under the text, for a dialog that has one."""
        return None

    def toggle(self) -> None:
        """That switch was pressed."""

    def _buttons(self) -> List[dict]:
        font = Font(self.button_size, bold=True)
        rows = []
        for index, (text, _value, style) in enumerate(self.options):
            rows.append({
                "label": text,
                "kind": "plain" if style == STYLE_NORMAL else style,
                "buttonWidth": text_width(font, text) + 56,
                "focused": index == self.focus_index and self._top(),
            })
        return rows

    def _hint_values(self) -> List[dict]:
        held = self.app.held() if hasattr(self.app, "held") else "keys"
        rows = []
        for button, action in self._hint_rows:
            name = button_name(button, held)
            rows.append({"button": name, "action": action, "sign": SIGNS.get(name, "")})
        return rows

    def set_qr(self, source: str, height: float) -> None:
        self.qr_source = source
        self.qr_height = height
        self.qr_block = math.ceil(height) + 10 if height else 0
        self.fit()
        self._refresh()

    def set_extra(self, text: str) -> None:
        """A second, smaller text below the first. A worker can replace it later.

        It has room for four lines from the start, so the buttons do not move when it comes.
        """
        self.extra = text
        self.extra_block = EXTRA_LINES * line_height(Font(14))
        self.fit()
        self._refresh()

    def fit(self) -> None:
        """Keep the band inside the window: a long text scrolls, the rest stays in sight."""
        if not self.alive():
            return
        width, height = _window_size(self.app)
        compact = width < COMPACT_BELOW
        self.margin = 24 if compact else 48
        self.space = 18 if compact else 28
        self.title_size = 22 if compact else 26
        self.body_size = 16 if compact else 17
        self.button_size = 16 if compact else 18
        self.button_height = 50 if compact else 56
        self.title_pad = 16 if compact else 26
        font = Font(self.button_size, bold=True)
        buttons = sum(text_width(font, text) + 56 + 2 * _RING_SPACE + 2 for text, _value, _style in self.options)
        room = max(1, width - 2 * self.margin)
        self.beside = room - buttons - 40 >= _MIN_TEXT
        wrap = room - buttons - 40 if self.beside else room
        self.text_width = max(1, min(wrap, _MAX_TEXT))
        if self.body and self.content_height <= 0:
            self.content_height = float(block_height(Font(self.body_size), self.body, self.text_width))
        self._limit(width, height)
        self._paint_backdrop(width, height)
        self.sync_hints()

    def _limit(self, width: int, height: int) -> None:
        title_h = block_height(Font(self.title_size, bold=True), self.title, max(1, width - 2 * self.margin))
        title_h += 2 * self.title_pad
        button_block = self.button_height + 2 * _RING_SPACE
        if self.beside:
            rest = title_h + max(self.space * 2 + self.qr_block + self.extra_block + self.toggle_block, button_block + 2 * (self.space - _RING_SPACE))
        else:
            rest = title_h + self.space + self.qr_block + self.extra_block + self.toggle_block + 8 + button_block + (self.space - _RING_SPACE)
        most = height - 2 * (WINDOW_MARGIN + _HINT_BAR) - rest
        cap = max(most, _MIN_TEXT_HEIGHT)
        needed = self.content_height if self.content_height > 0 else float(_MIN_TEXT_HEIGHT)
        self.view_height = max(1, int(min(needed, cap)))
        self.scrolls_now = self.content_height > self.view_height + 1
        most_scroll = max(0.0, self.content_height - self.view_height)
        if self.scroll_y > most_scroll:
            self.scroll_y = most_scroll

    def _paint_backdrop(self, width: int, height: int) -> None:
        """The picture of the game whose page is behind this, far away. Otherwise the plain ground."""
        page = getattr(self.app, "_game_page", None)
        if width > 1 and page is not None:
            self.backdrop = page.banner.behind_dialog(page.app_id, (width, height)) or self.backdrop

    def note_content(self, height: float) -> None:
        if height < 1 or abs(self.content_height - height) < 1:
            return
        self.content_height = height
        width, window = _window_size(self.app)
        self._limit(width, window)
        self.sync_hints()
        self._refresh()

    def scroll_by(self, steps: float) -> bool:
        """Move a text that is too long for the window. False when the press is for the buttons."""
        if not self.scrolls_now or self.view_height <= 0:
            return False
        most = max(0.0, self.content_height - self.view_height)
        before = self.scroll_y
        self.scroll_y = min(most, max(0.0, before + steps * (self.view_height / 10.0)))
        if abs(self.scroll_y - before) < 0.5:
            return False
        dialogs = getattr(self.app, "dialogs", None)
        if dialogs is not None and self in dialogs.bands._items:
            dialogs.scrollTo.emit(dialogs.bands._items.index(self), self.scroll_y)
        return True

    def choose(self, value: Any) -> None:
        if self.closed:
            return
        self.close()
        if self.on_result is not None:
            self.on_result(value)

    def press(self, text: str) -> None:
        """Press the button with this label."""
        for _label, value, _style in self.options:
            if _label == text:
                self.choose(value)
                return
        raise KeyError(text)

    def button_texts(self) -> List[str]:
        return [text for text, _value, _style in self.options]

    def sync_hints(self) -> None:
        hints = [("A", self.options[self.focus_index][0])] if self.options else []
        cancel = next((text for text, value, _style in self.options if value == self.cancel_value), "")
        if cancel and (not hints or cancel != hints[0][1]):
            hints.append(("B", cancel))
        if self.scrolls_now:
            hints.append(("L2 R2", "Read on"))
        self._hint_rows = hints

    def on_action(self, action: str) -> None:
        if self._scroll_text(action):
            return
        if action in (ACTION_LEFT, ACTION_UP):
            self.focus_index = max(0, self.focus_index - 1)
        elif action in (ACTION_RIGHT, ACTION_DOWN):
            self.focus_index = min(len(self.options) - 1, self.focus_index + 1)
        elif action == ACTION_SELECT:
            if self.options:
                self.choose(self.options[self.focus_index][1])
            return
        elif action == ACTION_BACK:
            self.choose(self.cancel_value)
            return
        else:
            return
        self.sync_hints()
        self._refresh()

    def _scroll_text(self, action: str) -> bool:
        steps = {
            ACTION_UP: -_TEXT_STEP, ACTION_DOWN: _TEXT_STEP,
            ACTION_SCROLL_UP: -_TEXT_PAGE, ACTION_SCROLL_DOWN: _TEXT_PAGE,
        }.get(action)
        if steps is None or not self.body:
            return False
        return self.scroll_by(steps)

    def _refresh(self) -> None:
        dialogs = getattr(self.app, "dialogs", None)
        if dialogs is not None:
            dialogs.bands.refresh(self)


class Dialogs(QObject):
    """The open dialogs and page overlays. QML reads ``bands`` and ``pages``."""

    scrollTo = Signal(int, float)

    def __init__(self, host: Any) -> None:
        super().__init__(host)
        self._host = host
        self.bands = _Rows(_DIALOG_ROLES, self)
        self.pages = _Rows(_PAGE_ROLES, self)
        host._open_overlays = []
        host._modal_controller_stack = []

    def _size(self) -> Tuple[int, int]:
        return _window_size(self._host)

    def _show(self, overlay: Overlay) -> Overlay:
        shell = getattr(self._host, "shell", None)
        close_sort = getattr(shell, "closeSort", None)
        if callable(close_sort):
            close_sort()
        overlay._take_input()
        model = self.pages if overlay.fills else self.bands
        model.add(overlay)
        if not overlay.fills:
            overlay.fit()
        self.bands.refresh_all()
        self.pages.refresh_all()
        self._host.refresh_hints()
        return overlay

    def closed(self, overlay: Overlay) -> None:
        self.bands.drop(overlay)
        self.pages.drop(overlay)
        self.bands.refresh_all()
        self.pages.refresh_all()
        self._host.refresh_hints()
        # The dialog underneath has just become the top one and keeps the keys.
        if not open_overlays(self._host):
            self._host.refocus()

    def confirm(
        self,
        title: str,
        body: str,
        on_answer: Callable[[bool], None],
        *,
        yes_text: str = "OK",
        no_text: str = "Cancel",
        danger: bool = False,
        default_yes: bool = False,
    ) -> ButtonDialog:
        """Two-button question. ``on_answer(True)`` for the yes button; B or Cancel answer False."""
        dialog = ButtonDialog(
            self._host,
            title,
            body,
            [(no_text, False, STYLE_NORMAL), (yes_text, True, STYLE_DANGER if danger else STYLE_PRIMARY)],
            lambda value: on_answer(bool(value)),
            cancel_value=False,
            focus_index=1 if default_yes else 0,
            level="question",
        )
        self._show(dialog)
        return dialog

    def notify(
        self,
        title: str,
        body: str,
        *,
        level: str = "info",
        on_close: Optional[Callable[[], None]] = None,
        button_text: str = "OK",
    ) -> ButtonDialog:
        """Message with one button. A or B closes it."""
        dialog = ButtonDialog(
            self._host,
            title,
            body,
            [(button_text, None, STYLE_PRIMARY)],
            (lambda _value: on_close()) if on_close is not None else None,
            level=level,
        )
        self._show(dialog)
        return dialog

    def choose(
        self,
        title: str,
        body: str,
        options: Sequence[Tuple[str, Any]],
        on_choice: Callable[[Any], None],
        *,
        cancel_value: Any = None,
        focus_index: int = 0,
        danger_values: Sequence[Any] = (),
        level: str = "question",
    ) -> ButtonDialog:
        """Several buttons. B answers ``cancel_value``."""
        specs = [
            (text, value, STYLE_DANGER if value in danger_values else STYLE_NORMAL)
            for text, value in options
        ]
        dialog = ButtonDialog(
            self._host, title, body, specs, on_choice,
            cancel_value=cancel_value, focus_index=focus_index, level=level,
        )
        self._show(dialog)
        return dialog

    def show_page(self, page: Overlay) -> None:
        """Put a page with a column over the window."""
        self._show(page)

    def repaint(self) -> None:
        """The picture behind the open dialogs is ready."""
        width, height = _window_size(self._host)
        for dialog in self.bands._items:
            before = dialog.backdrop
            dialog._paint_backdrop(width, height)
            if dialog.backdrop != before:
                self.bands.refresh(dialog)

    def fit_all(self) -> None:
        for dialog in list(self.bands._items):
            dialog.fit()
            self.bands.refresh(dialog)
        for page in list(self.pages._items):
            page.fit()

    def top(self) -> Optional[ButtonDialog]:
        for overlay in reversed(open_overlays(self._host)):
            if isinstance(overlay, ButtonDialog) and overlay.alive():
                return overlay
        return None

    @Slot(int, float)
    def noteContent(self, row: int, height: float) -> None:
        try:
            if 0 <= row < len(self.bands._items):
                self.bands._items[row].note_content(height)
        except Exception as exc:
            logger.error("Could not measure a dialog", exc_info=True)
            report(exc)

    @Slot(int, float)
    def noteScroll(self, row: int, y: float) -> None:
        try:
            if not 0 <= row < len(self.bands._items):
                return
            dialog = self.bands._items[row]
            if abs(dialog.scroll_y - y) < 0.5:
                return
            dialog.scroll_y = y
        except Exception as exc:
            logger.error("Could not follow the dialog scroll", exc_info=True)
            report(exc)

    @Slot(int, int)
    def press(self, row: int, button: int) -> None:
        try:
            if not 0 <= row < len(self.bands._items):
                return
            dialog = self.bands._items[row]
            if not dialog.alive() or not 0 <= button < len(dialog.options):
                return
            dialog.choose(dialog.options[button][1])
        except Exception as exc:
            logger.error("Could not press a dialog button", exc_info=True)
            report(exc)

    @Slot(int)
    def pressToggle(self, row: int) -> None:
        try:
            if 0 <= row < len(self.bands._items) and self.bands._items[row].alive():
                self.bands._items[row].toggle()
        except Exception as exc:
            logger.error("Could not press the switch of a dialog", exc_info=True)
            report(exc)

    @Property(QObject, constant=True)
    def bandModel(self) -> QObject:
        return self.bands

    @Property(QObject, constant=True)
    def pageModel(self) -> QObject:
        return self.pages


def _window_size(app: Any) -> Tuple[int, int]:
    shell = getattr(app, "shell", None)
    width = int(getattr(shell, "width", 0) or 0)
    height = int(getattr(shell, "height", 0) or 0)
    if width <= 1 or height <= 1:
        return 1280, 800
    return width, height


def _named(app: Any, hints: Sequence[Tuple[str, str]]) -> List[dict]:
    held = app.held() if hasattr(app, "held") else "keys"
    rows = []
    for button, action in hints:
        name = button_name(button, held)
        rows.append({"button": name, "action": action, "sign": SIGNS.get(name, "")})
    return rows


def open_dialog(app: Any, dialog: ButtonDialog) -> None:
    """Show a dialog that has more than a text and buttons."""
    app.dialogs._show(dialog)


def confirm(app: Any, title: str, body: str, on_answer: Callable[[bool], None], **kwargs: Any) -> ButtonDialog:
    return app.dialogs.confirm(title, body, on_answer, **kwargs)


def notify(app: Any, title: str, body: str, **kwargs: Any) -> ButtonDialog:
    return app.dialogs.notify(title, body, **kwargs)


def choose(app: Any, title: str, body: str, options: Sequence[Tuple[str, Any]], on_choice: Callable[[Any], None], **kwargs: Any) -> ButtonDialog:
    return app.dialogs.choose(title, body, options, on_choice, **kwargs)
