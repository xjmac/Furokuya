"""In-window dialogs: confirms and messages, and what they share with the file picker.

Tk's native message boxes and file dialogs are separate windows the gamepad
cannot drive, and while one waits, pad presses still reach the window behind
it. The dialogs here are frames placed over the window (or page) they belong
to. While one is open it sits on top of the app's modal controller stack, so
pad and keyboard actions go to it and nowhere else; mouse and touch use the
same buttons. Nothing here blocks: every answer arrives through a callback.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, List, Optional, Sequence, Tuple

import customtkinter as ctk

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
from .constants import COLOR_BG_BLACK
from .look import dimmed
from .page_layout import PageLayout, page_layout
from .parts import ButtonHints
from .picker_parts import RING_SPACE, PageButton
from .scroll_focus import FittedScrollFrame
from .theme import (
    COLOR_ELEVATION_1,
    COLOR_HINT_BAR,
    COLOR_TEXT_PRIMARY,
    DANGER_BUTTON,
    PLAIN_BUTTON,
    PRIMARY_BUTTON,
    STRIP_NOTICE,
    STRIP_PATCHED,
    STRIP_PROBLEM,
)
from .touch import bind_tap_recursive

logger = logging.getLogger(__name__)

STYLE_NORMAL = "normal"
STYLE_PRIMARY = "primary"
STYLE_DANGER = "danger"

# Free space between a dialog and the edge of the window.
WINDOW_MARGIN = 12
# A long text keeps at least this much height.
_MIN_TEXT_HEIGHT = 80
# The widest text, and the least that is left for it beside the buttons. With less they go below it.
_MAX_TEXT, _MIN_TEXT = 640, 340
_HINT_BAR = 40
# Steps of the pad through a long text, in tenths of what is in sight.
_TEXT_STEP = 2
_TEXT_PAGE = 8

# What a dialog is about decides the colour of its strip: (strip, title).
_STRIPS = {
    "info": STRIP_PATCHED,
    "question": STRIP_NOTICE,
    "warning": STRIP_NOTICE,
    "error": STRIP_PROBLEM,
}

_BUTTON_STYLES = {
    STYLE_NORMAL: PLAIN_BUTTON,
    STYLE_PRIMARY: PRIMARY_BUTTON,
    STYLE_DANGER: DANGER_BUTTON,
}


# ---------------------------------------------------------------- shared look


class DialogText(ctk.CTkFrame):
    """The text of a dialog. It scrolls when ``limit`` leaves it less height than it needs."""

    def __init__(self, parent: Any, text: str, wraplength: int, size: int):
        super().__init__(parent, fg_color="transparent")
        self._view = FittedScrollFrame(self, width=wraplength, height=0)
        self._view.pack(fill="both", expand=True)
        self._label = ctk.CTkLabel(
            self._view,
            text=text,
            wraplength=wraplength,
            justify="left",
            text_color=COLOR_TEXT_PRIMARY,
            font=ctk.CTkFont(size=size),
        )
        self._label.pack(anchor="w")
        bind_tap_recursive(self._label, lambda: None, self._view._parent_canvas)  # a finger drags it

    def cget(self, attribute_name: str) -> Any:
        return self._label.cget("text") if attribute_name == "text" else super().cget(attribute_name)

    def wrap(self, wraplength: int) -> None:
        if self._label.cget("wraplength") != wraplength:
            self._label.configure(wraplength=wraplength)

    def height(self) -> int:
        """Pixels it has now."""
        return round(float(self._view._parent_canvas.cget("height")))

    def needed(self) -> int:
        return int(self._label.winfo_reqheight())

    def limit(self, pixels: int) -> None:
        canvas = self._view._parent_canvas
        size = {"width": self._label.winfo_reqwidth(), "height": max(1, min(pixels, self.needed()))}
        if any(round(float(canvas.cget(key))) != value for key, value in size.items()):
            canvas.configure(**size)

    def scroll(self, steps: int) -> bool:
        return self._view.scroll(steps)

    def scrolls(self) -> bool:
        return self.height() < self.needed()


# ---------------------------------------------------------------- bookkeeping


def open_overlays(app: Any) -> List["Overlay"]:
    """The pages and dialogs that are open over the window, oldest first."""
    return list(getattr(app, "_open_overlays", None) or [])


def open_dialogs(app: Any) -> List["Overlay"]:
    """The ones that wait for an answer."""
    return [overlay for overlay in open_overlays(app) if not overlay.is_page]


def open_pages(app: Any) -> List["Overlay"]:
    """The page that adds a game, and the artwork browser."""
    return [overlay for overlay in open_overlays(app) if overlay.is_page]


def raise_open(app: Any) -> None:
    """Keep what is open above the views the layout code lifts (Settings)."""
    for overlay in open_overlays(app):
        overlay.lift()


# ---------------------------------------------------------------- overlays


class Overlay:
    """Covers ``host`` (the main window or a page over it) and owns the pad's input while it is open."""

    is_page = False  # True for a page to work on: VNPM may close while it is open

    def __init__(self, app: Any, host: Any, title: str, color: str):
        self.app = app
        self.host = host if host is not None else app
        self.title = title
        self.closed = False
        self.scrim = ctk.CTkFrame(self.host, fg_color=color, corner_radius=0)
        self.scrim.place(relx=0, rely=0, relwidth=1, relheight=1)

    def _take_input(self) -> None:
        registry = getattr(self.app, "_open_overlays", None)
        if registry is None:
            registry = []
            self.app._open_overlays = registry
        registry.append(self)
        pusher = getattr(self.app, "push_modal_controller_handler", None)
        if pusher is not None:
            pusher(self.handle_action)
        self.lift()
        try:
            # Keys go to the dialog, not to an entry under it.
            self.host.focus_set()
        except Exception:
            pass

    # -- state

    def alive(self) -> bool:
        if self.closed:
            return False
        try:
            return bool(self.scrim.winfo_exists())
        except Exception:
            return False

    def lift(self) -> None:
        try:
            if self.scrim.winfo_exists():
                self.scrim.lift()
        except Exception:
            pass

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
        try:
            if self.scrim.winfo_exists():
                self.scrim.destroy()
        except Exception:
            pass
        if self.host is self.app and not open_overlays(self.app):
            refresh = getattr(self.app, "_apply_focus_visuals", None)
            if refresh is not None:
                try:
                    refresh()
                except Exception:
                    logger.debug("Could not repaint focus after a dialog", exc_info=True)

    # -- input

    def handle_action(self, action: str) -> None:
        if not self.alive():
            # The window under the dialog went away: drop it and pass the press on.
            self.close()
            dispatch = getattr(self.app, "_handle_controller_action", None)
            if dispatch is not None:
                dispatch(action)
            return
        self.on_action(action)

    def on_action(self, action: str) -> None:  # pragma: no cover - overridden
        raise NotImplementedError

    def sync_hints(self) -> None:
        """A pad was connected or taken away."""


class ButtonDialog(Overlay):
    """A band across the window: the title on a strip in the colour of the matter, below it the text and the buttons.

    Each button answers with its value.
    """

    qr_label: Optional[ctk.CTkLabel] = None
    _backdrop: Optional[ctk.CTkLabel] = None

    def __init__(
        self,
        app: Any,
        title: str,
        body: str,
        options: Sequence[Tuple[str, Any, str]],
        on_result: Optional[Callable[[Any], None]],
        *,
        cancel_value: Any = None,
        focus_index: int = 0,
        level: str = "info",
        host: Any = None,
    ):
        super().__init__(app, host, title, COLOR_BG_BLACK)
        self.on_result = on_result
        self.cancel_value = cancel_value
        self.values = [value for _text, value, _style in options]
        self._fit_job: Any = None
        self._picture_size = (0, 0)
        layout = self._layout()
        sized = layout.sized
        self.card = ctk.CTkFrame(self.scrim, fg_color=COLOR_ELEVATION_1, corner_radius=0)
        self.card.place(relx=0, rely=0.5, relwidth=1, anchor="w")
        self.card.grid_columnconfigure(0, weight=1)
        strip, ink = _STRIPS.get(level, STRIP_NOTICE)
        self.strip = ctk.CTkFrame(self.card, fg_color=strip, corner_radius=0)
        self.strip.grid(row=0, column=0, columnspan=2, sticky="ew")
        self._title = ctk.CTkLabel(
            self.strip, text=title, font=ctk.CTkFont(size=sized(26, 22), weight="bold"), text_color=ink, justify="left"
        )
        self._title.pack(anchor="w", pady=sized(26, 16))
        left = self._left = ctk.CTkFrame(self.card, fg_color="transparent")
        left.grid(row=1, column=0, sticky="w")
        self.text: Optional[DialogText] = DialogText(left, body, _MAX_TEXT, sized(17, 16)) if body else None
        if self.text is not None:
            self.text.pack(anchor="w")
        # Takes no height until something is put in it.
        self.content = ctk.CTkFrame(left, fg_color="transparent", width=0, height=0)
        self.content.pack(anchor="w")
        self.button_row = ctk.CTkFrame(self.card, fg_color="transparent")
        self._parts = []
        for index, (text, _value, style) in enumerate(options):
            part = PageButton(
                self.button_row, text, lambda i=index: self.choose(self.values[i]), height=sized(56, 50), size=sized(18, 16),
                style=_BUTTON_STYLES.get(style, PLAIN_BUTTON), ground=COLOR_ELEVATION_1,
            )
            part.pack(side="left", padx=(0 if index == 0 else 2, 0))
            self._parts.append(part)
        self.buttons = [part.button for part in self._parts]
        self.bar = ctk.CTkFrame(self.scrim, fg_color=COLOR_HINT_BAR, corner_radius=0, height=_HINT_BAR)
        self.bar.pack_propagate(False)
        self.hints = ButtonHints(self.bar)
        self.hints.pack(side="left", padx=(sized(32, 24), 0))
        self.focus_index = max(0, min(focus_index, len(self.buttons) - 1))
        for part in (self.scrim, self.card):
            part.bind("<Configure>", self._fit_soon, add="+")
        self._take_input()
        self.fit()
        self.paint()

    def close(self) -> None:
        if self._fit_job is not None:
            self.app.after_cancel(self._fit_job)
            self._fit_job = None
        super().close()

    # -- size

    def _layout(self) -> PageLayout:
        scaling = self.scrim._get_widget_scaling()
        width, height = (
            max(getattr(self.scrim, name)(), getattr(self.host, name)()) for name in ("winfo_width", "winfo_height")
        )
        return page_layout(width / scaling, height / scaling) if width > 1 else page_layout(1280, 800)

    def _fit_soon(self, _event: Any = None) -> None:
        if self._fit_job is None and not self.closed:
            self._fit_job = self.app.after_idle(self.fit)

    def fit(self) -> None:
        """Keep the band inside the window: a long text scrolls, the rest stays in sight."""
        self._fit_job = None
        if not self.alive():
            return
        layout = self._layout()
        margin, space = layout.margin, layout.sized(28, 18)
        room = layout.width - 2 * margin
        buttons = sum(int(part.button.cget("width")) + 2 * RING_SPACE + 2 for part in self._parts)
        beside = room - buttons - 40 >= _MIN_TEXT
        self._title.configure(wraplength=room)
        self._title.pack_configure(padx=margin)
        if self.text is not None:
            self.text.wrap(min(room - buttons - 40 if beside else room, _MAX_TEXT))
        self._left.grid(padx=margin, pady=(space, space if beside else 0))
        self.button_row.grid(
            row=1 if beside else 2, column=1 if beside else 0, sticky="se" if beside else "e",
            padx=margin - RING_SPACE, pady=(space - RING_SPACE if beside else 8, space - RING_SPACE),
        )
        self.card.update_idletasks()
        scaling = self.card._get_widget_scaling()
        window = max(self.scrim.winfo_height(), self.host.winfo_height())
        if self.text is not None:
            needed = self.text.needed()
            if window > 1:  # else it is not drawn yet, and a <Configure> follows
                rest = self.card.winfo_reqheight() - self.text.height()
                most = window - round(2 * (WINDOW_MARGIN + _HINT_BAR) * scaling) - rest
                needed = min(needed, max(most, round(_MIN_TEXT_HEIGHT * scaling)))
            self.text.limit(needed)
        self._paint_backdrop()
        self.sync_hints()

    def _paint_backdrop(self) -> None:
        """The picture of the game whose page is behind this, far away. Otherwise the plain ground."""
        size = (self.scrim.winfo_width(), self.scrim.winfo_height())
        page, manager = getattr(self.app, "_game_page", None), getattr(self.app, "cover_manager", None)
        if size == self._picture_size or size[0] <= 1 or page is None or manager is None or self.host is not self.app:
            return
        self._picture_size = size
        try:
            if not manager.get_cached_hero_path(str(page.app_id)).is_file():
                return
            picture = dimmed(manager.banner_picture(page.app_id, size=size), 0.72)
        except Exception:
            logger.debug("No picture behind the dialog", exc_info=True)
            return
        scaling = self.scrim._get_widget_scaling()
        shown = ctk.CTkImage(light_image=picture, dark_image=picture, size=(size[0] / scaling, size[1] / scaling))
        if self._backdrop is None:
            self._backdrop = ctk.CTkLabel(self.scrim, text="", corner_radius=0)
            self._backdrop.place(relx=0, rely=0, relwidth=1, relheight=1)
            self._backdrop.lower(self.card)
        self._backdrop.configure(image=shown)

    def choose(self, value: Any) -> None:
        if self.closed:
            return
        self.close()
        if self.on_result is not None:
            self.on_result(value)

    def press(self, text: str) -> None:
        """Press the button with this label (tests and touch use the same path)."""
        for index, button in enumerate(self.buttons):
            if button.cget("text") == text:
                self.choose(self.values[index])
                return
        raise KeyError(text)

    def button_texts(self) -> List[str]:
        return [button.cget("text") for button in self.buttons]

    def paint(self) -> None:
        for index, part in enumerate(self._parts):
            part.paint(index == self.focus_index)
        self.sync_hints()

    def sync_hints(self) -> None:
        """What the pad's buttons do, while there is a pad to use them with."""
        shows = getattr(self.app, "_should_show_hints", None)
        if shows is None or not shows():
            self.bar.place_forget()
            return
        hints = [("A", self.buttons[self.focus_index].cget("text"))] if self.buttons else []
        cancel = next((button.cget("text") for button, value in zip(self.buttons, self.values) if value == self.cancel_value), "")
        if cancel and cancel != hints[0][1]:
            hints.append(("B", cancel))
        if self.text is not None and self.text.scrolls():
            hints.append(("L2 R2", "Read on"))
        self.hints.show(hints)
        self.bar.place(relx=0, rely=1, relwidth=1, anchor="sw")

    def _scroll_text(self, action: str) -> bool:
        """Move a text that is too long for the window. False when the press is for the buttons."""
        steps = {
            ACTION_UP: -_TEXT_STEP, ACTION_DOWN: _TEXT_STEP, ACTION_SCROLL_UP: -_TEXT_PAGE, ACTION_SCROLL_DOWN: _TEXT_PAGE,
        }.get(action)
        if steps is None or self.text is None:
            return False
        return self.text.scroll(steps)

    def on_action(self, action: str) -> None:
        if self._scroll_text(action):
            return
        if action in (ACTION_LEFT, ACTION_UP):
            self.focus_index = max(0, self.focus_index - 1)
        elif action in (ACTION_RIGHT, ACTION_DOWN):
            self.focus_index = min(len(self.buttons) - 1, self.focus_index + 1)
        elif action == ACTION_SELECT:
            if self.buttons:
                self.choose(self.values[self.focus_index])
            return
        elif action == ACTION_BACK:
            self.choose(self.cancel_value)
            return
        else:
            # Every other press is dropped while the dialog is open.
            return
        self.paint()


def confirm(
    app: Any,
    title: str,
    body: str,
    on_answer: Callable[[bool], None],
    *,
    yes_text: str = "OK",
    no_text: str = "Cancel",
    danger: bool = False,
    default_yes: bool = False,
    host: Any = None,
) -> ButtonDialog:
    """Two-button question. ``on_answer(True)`` for the yes button; B or Cancel answer False."""
    return ButtonDialog(
        app,
        title,
        body,
        [(no_text, False, STYLE_NORMAL), (yes_text, True, STYLE_DANGER if danger else STYLE_PRIMARY)],
        lambda value: on_answer(bool(value)),
        cancel_value=False,
        focus_index=1 if default_yes else 0,
        level="question",
        host=host,
    )


def notify(
    app: Any,
    title: str,
    body: str,
    *,
    level: str = "info",
    on_close: Optional[Callable[[], None]] = None,
    host: Any = None,
    button_text: str = "OK",
) -> ButtonDialog:
    """Message with one OK button (A or B closes it)."""
    return ButtonDialog(
        app,
        title,
        body,
        [(button_text, None, STYLE_PRIMARY)],
        (lambda _value: on_close()) if on_close is not None else None,
        level=level,
        host=host,
    )


def choose(
    app: Any,
    title: str,
    body: str,
    options: Sequence[Tuple[str, Any]],
    on_choice: Callable[[Any], None],
    *,
    cancel_value: Any = None,
    focus_index: int = 0,
    danger_values: Sequence[Any] = (),
    level: str = "question",
    host: Any = None,
) -> ButtonDialog:
    """Several buttons; B answers ``cancel_value``."""
    specs = [
        (text, value, STYLE_DANGER if value in danger_values else STYLE_NORMAL)
        for text, value in options
    ]
    return ButtonDialog(
        app,
        title,
        body,
        specs,
        on_choice,
        cancel_value=cancel_value,
        focus_index=focus_index,
        level=level,
        host=host,
    )
