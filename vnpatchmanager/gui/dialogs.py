"""In-window dialogs: confirms, messages and a folder/file picker.

Tk's native message boxes and file dialogs are separate windows the gamepad
cannot drive, and while one waits, pad presses still reach the window behind
it. The dialogs here are frames placed over the window (or modal) they belong
to. While one is open it sits on top of the app's modal controller stack, so
pad and keyboard actions go to it and nowhere else; mouse and touch use the
same buttons. Nothing here blocks: every answer arrives through a callback.

The folder picker lists the home folder, removable drives under /run/media and
the Steam library folders. Outside Game Mode it also offers the system picker;
cancelling that returns to this picker and never opens a second dialog.
"""

from __future__ import annotations

import contextlib
import fnmatch
import logging
import os
from pathlib import Path
from typing import Any, Callable, Iterator, List, Optional, Sequence, Tuple

import customtkinter as ctk

from ..controller_manager import (
    ACTION_BACK,
    ACTION_DOWN,
    ACTION_LEFT,
    ACTION_QUICK_ACTION,
    ACTION_RIGHT,
    ACTION_SCROLL_DOWN,
    ACTION_SCROLL_UP,
    ACTION_SELECT,
    ACTION_UP,
)
from ..steam_paths import library_folders
from ..steamos_helper import SteamOSHelper
from ..utils import user_folder
from .constants import COLOR_BG_BLACK
from .scroll_focus import FittedScrollFrame, scroll_into_view
from .theme import (
    COLOR_BORDER_1,
    COLOR_BORDER_2,
    COLOR_BORDER_FOCUSED,
    COLOR_DANGER_HOVER,
    COLOR_DANGER_RED,
    COLOR_ELEVATION_1,
    COLOR_ELEVATION_2,
    COLOR_ELEVATION_3,
    COLOR_PRIMARY_BLUE,
    COLOR_PRIMARY_HOVER,
    COLOR_STATUS_READY,
    COLOR_TEXT_MUTED,
    COLOR_TEXT_PRIMARY,
    COLOR_TEXT_SECONDARY,
    MIN_TOUCH_TARGET,
)
from .touch import bind_tap_recursive

logger = logging.getLogger(__name__)

STYLE_NORMAL = "normal"
STYLE_PRIMARY = "primary"
STYLE_DANGER = "danger"

PICK_FOLDER = "folder"
PICK_FILE = "file"
PICK_FOLDER_OR_FILE = "folder_or_file"

MEDIA_ROOT = Path("/run/media")
MAX_LISTED = 400
# More stacked buttons than this scroll, also in a high window.
MAX_STACKED = 7
_STACKED_HEIGHT = MIN_TOUCH_TARGET + 8
_PAGE_STEP = 8
# Free space between a card and the edge of the window.
WINDOW_MARGIN = 12
# Of a long text and a list that do not both fit, each keeps at least this much.
_MIN_TEXT_HEIGHT = 80
_MIN_LIST_HEIGHT = 2 * _STACKED_HEIGHT
# Steps of the pad through a long text, in tenths of what is in sight.
_TEXT_STEP = 2
_TEXT_PAGE = 8

_TITLE_COLORS = {
    "info": COLOR_TEXT_PRIMARY,
    "warning": COLOR_STATUS_READY,
    "error": COLOR_DANGER_RED,
}

_BUTTON_COLORS = {
    STYLE_NORMAL: (COLOR_ELEVATION_2, COLOR_ELEVATION_3),
    STYLE_PRIMARY: (COLOR_PRIMARY_BLUE, COLOR_PRIMARY_HOVER),
    STYLE_DANGER: (COLOR_DANGER_RED, COLOR_DANGER_HOVER),
}


# ---------------------------------------------------------------- shared look


class DialogText(ctk.CTkFrame):
    """The text of a dialog. It scrolls when ``limit`` leaves it less height than it needs."""

    def __init__(self, parent: Any, text: str, wraplength: int):
        super().__init__(parent, fg_color="transparent")
        self._view = FittedScrollFrame(self, width=wraplength, height=0)
        self._view.pack(fill="both", expand=True)
        self._label = ctk.CTkLabel(
            self._view,
            text=text,
            wraplength=wraplength,
            justify="left",
            text_color=COLOR_TEXT_SECONDARY,
            font=ctk.CTkFont(size=14),
        )
        self._label.pack(anchor="w")
        bind_tap_recursive(self._label, lambda: None, self._view._parent_canvas)  # a finger drags it

    def cget(self, attribute_name: str) -> Any:
        return self._label.cget("text") if attribute_name == "text" else super().cget(attribute_name)

    def height(self) -> int:
        """Pixels it has now."""
        return int(self._view._parent_canvas.cget("height"))

    def needed(self) -> int:
        return int(self._label.winfo_reqheight())

    def limit(self, pixels: int) -> None:
        canvas = self._view._parent_canvas
        size = {"width": self._label.winfo_reqwidth(), "height": max(1, min(pixels, self.needed()))}
        if any(int(canvas.cget(key)) != value for key, value in size.items()):
            canvas.configure(**size)

    def scroll(self, steps: int) -> bool:
        return self._view.scroll(steps)


def dialog_card(parent: Any, title: str, body: str, *, level: str = "info", wraplength: int = 440) -> Tuple[Any, Any, Any]:
    """Card frame with a title and body. Returns (card, content frame, button row).

    The content frame takes no height until something is put in it.
    """
    card = ctk.CTkFrame(parent, fg_color=COLOR_ELEVATION_1, border_color=COLOR_BORDER_1, border_width=1, corner_radius=12)
    ctk.CTkLabel(
        card,
        text=title,
        font=ctk.CTkFont(size=20, weight="bold"),
        text_color=_TITLE_COLORS.get(level, COLOR_TEXT_PRIMARY),
        wraplength=wraplength,
        justify="left",
    ).pack(padx=20, pady=(16, 4), anchor="w")
    if body:
        DialogText(card, body, wraplength).pack(padx=20, pady=(0, 12), anchor="w")
    content = ctk.CTkFrame(card, fg_color="transparent", width=0, height=0)
    content.pack(fill="both", expand=True, padx=16)
    buttons = ctk.CTkFrame(card, fg_color="transparent")
    buttons.pack(padx=16, pady=(8, 16))
    return card, content, buttons


def dialog_button(row: Any, text: str, command: Callable[[], None], style: str = STYLE_NORMAL) -> Any:
    fg, hover = _BUTTON_COLORS.get(style, _BUTTON_COLORS[STYLE_NORMAL])
    button = ctk.CTkButton(
        row,
        text=text,
        height=MIN_TOUCH_TARGET,
        font=ctk.CTkFont(size=15),
        fg_color=fg,
        hover_color=hover,
        text_color=COLOR_TEXT_PRIMARY,
        border_width=0,
        border_color=COLOR_BORDER_FOCUSED,
        command=command,
    )
    button.pack(side="left", padx=4)
    return button


def paint_focus(buttons: Sequence[Any], index: int) -> None:
    for idx, button in enumerate(buttons):
        try:
            if button.winfo_exists():
                button.configure(border_width=3 if idx == index else 0, border_color=COLOR_BORDER_FOCUSED)
        except Exception:
            pass


# ---------------------------------------------------------------- bookkeeping


def open_dialogs(app: Any) -> List["OverlayDialog"]:
    """Dialogs open on this app, oldest first."""
    return list(getattr(app, "_open_dialogs", None) or [])


def raise_open(app: Any) -> None:
    """Keep open panels, then dialogs, above views the layout code lifts (Settings)."""
    for scrim in open_panels(app):
        try:
            if scrim.winfo_exists():
                scrim.lift()
        except Exception:
            pass
    for dialog in open_dialogs(app):
        dialog.lift()


def open_panels(app: Any) -> List[Any]:
    """Full-window panels (Add and artwork modals) open on this app, oldest first."""
    return list(getattr(app, "_open_panels", None) or [])


def open_panel(
    app: Any,
    *,
    width: Optional[int] = None,
    height: Optional[int] = None,
    fg_color: str = COLOR_ELEVATION_1,
) -> Tuple[Any, Any]:
    """In-window replacement for a separate Toplevel. Returns (scrim, card).

    The scrim covers the whole window, so mouse and touch cannot reach what is
    behind it; the card holds the content. ``width`` and ``height`` centre a card
    of that size, or a smaller one when the window is smaller; without them it
    fills most of the window.
    """
    scrim = ctk.CTkFrame(app, fg_color=COLOR_BG_BLACK, corner_radius=0)
    scrim.place(relx=0, rely=0, relwidth=1, relheight=1)
    size = {"width": width, "height": height} if width and height else {}
    card = ctk.CTkFrame(
        scrim, fg_color=fg_color, corner_radius=12, border_width=1, border_color=COLOR_BORDER_1, **size
    )
    if size:
        card.place(relx=0.5, rely=0.5, anchor="center")
        card.pack_propagate(False)

        def _fit(event: Any) -> None:
            scaling = card._get_widget_scaling()
            card.configure(
                width=min(size["width"], int(event.width / scaling) - 2 * WINDOW_MARGIN),
                height=min(size["height"], int(event.height / scaling) - 2 * WINDOW_MARGIN),
            )

        scrim.bind("<Configure>", _fit, add="+")
    else:
        card.place(relx=0.5, rely=0.5, anchor="center", relwidth=0.97, relheight=0.96)
        card.pack_propagate(False)
    registry = getattr(app, "_open_panels", None)
    if registry is None:
        registry = []
        app._open_panels = registry
    registry.append(scrim)
    scrim.lift()
    return scrim, card


def close_panel(app: Any, scrim: Any) -> None:
    registry = getattr(app, "_open_panels", None)
    if registry and scrim in registry:
        registry.remove(scrim)
    try:
        if scrim.winfo_exists():
            scrim.destroy()
    except Exception:
        pass


def native_dialog_active(app: Any) -> bool:
    return int(getattr(app, "_native_dialog_depth", 0) or 0) > 0


@contextlib.contextmanager
def native_dialog(app: Any) -> Iterator[None]:
    """Mark a native Tk dialog as open. Pad actions and VNPM's global keys are
    dropped meanwhile, so nothing acts on the window behind it."""
    app._native_dialog_depth = int(getattr(app, "_native_dialog_depth", 0) or 0) + 1
    try:
        yield
    finally:
        app._native_dialog_depth = max(0, int(getattr(app, "_native_dialog_depth", 1) or 1) - 1)


# ---------------------------------------------------------------- overlays


class OverlayDialog:
    """A dialog drawn over ``host`` (the main window or a modal) that owns pad input while open."""

    def __init__(self, app: Any, host: Any, title: str, body: str, *, level: str = "info", wraplength: int = 440):
        self.app = app
        self.host = host if host is not None else app
        self.title = title
        self.closed = False
        self.buttons: List[Any] = []
        self.focus_index = 0
        self.scrim = ctk.CTkFrame(self.host, fg_color=COLOR_BG_BLACK, corner_radius=0)
        self.scrim.place(relx=0, rely=0, relwidth=1, relheight=1)
        self.card, self.content, self.button_row = dialog_card(
            self.scrim, title, body, level=level, wraplength=wraplength
        )
        self.card.place(relx=0.5, rely=0.5, anchor="center")
        self.text: Optional[DialogText] = next(
            (child for child in self.card.winfo_children() if isinstance(child, DialogText)), None
        )
        # The one part besides the text that may get lower: a list, and the height it would like.
        self._list: Any = None
        self._list_height = 0
        self._fit_job: Any = None
        for part in (self.scrim, self.content, self.button_row):
            part.bind("<Configure>", self._fit_soon, add="+")
        registry = getattr(app, "_open_dialogs", None)
        if registry is None:
            registry = []
            app._open_dialogs = registry
        registry.append(self)
        pusher = getattr(app, "push_modal_controller_handler", None)
        if pusher is not None:
            pusher(self.handle_action)
        self.lift()
        try:
            # Keys go to the dialog, not to an entry under it.
            self.host.focus_set()
        except Exception:
            pass

    # -- size

    def _fit_soon(self, _event: Any = None) -> None:
        if self._fit_job is None and not self.closed:
            self._fit_job = self.app.after_idle(self.fit)

    def fit(self) -> None:
        """Keep the card inside the window: a long text and the list scroll, the rest stays in sight."""
        self._fit_job = None
        if not self.alive():
            return
        self.card.update_idletasks()
        scaling = self.card._get_widget_scaling()
        window = max(self.scrim.winfo_height(), self.host.winfo_height())
        text = self.text.needed() if self.text is not None else 0
        listed = round(self._list_height * scaling)
        used = self.text.height() if self.text is not None else 0
        canvas = self._list._parent_canvas if self._list is not None else None
        if canvas is not None:
            used += int(canvas.cget("height"))
        if window > 1:  # else it is not drawn yet, and a <Configure> follows
            room = window - round(2 * WINDOW_MARGIN * scaling) - (self.card.winfo_reqheight() - used)
            if text + listed > room:
                text_least = min(text, round(_MIN_TEXT_HEIGHT * scaling))
                list_least = min(listed, round(_MIN_LIST_HEIGHT * scaling))
                listed = max(list_least, min(listed, room - text_least))
                text = max(text_least, room - listed)
        if self.text is not None:
            self.text.limit(text)
        if canvas is not None and int(canvas.cget("height")) != listed:
            canvas.configure(height=listed)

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
        if self._fit_job is not None:
            self.app.after_cancel(self._fit_job)
            self._fit_job = None
        stack = getattr(self.app, "_modal_controller_stack", None)
        if stack is not None and self.handle_action in stack:
            stack.remove(self.handle_action)
        registry = getattr(self.app, "_open_dialogs", None)
        if registry and self in registry:
            registry.remove(self)
        try:
            if self.scrim.winfo_exists():
                self.scrim.destroy()
        except Exception:
            pass
        if self.host is self.app and not open_dialogs(self.app):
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

    def add_button(self, text: str, command: Callable[[], None], style: str = STYLE_NORMAL) -> Any:
        button = dialog_button(self.button_row, text, command, style)
        self.buttons.append(button)
        return button

    def paint(self) -> None:
        paint_focus(self.buttons, self.focus_index)


class ButtonDialog(OverlayDialog):
    """Title, text and a row of buttons; each button answers with its value."""

    qr_label: Optional[ctk.CTkLabel] = None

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
        stacked: bool = False,
    ):
        super().__init__(app, host, title, body, level=level)
        self.button_list: Any = None
        if stacked:
            self.button_row.destroy()
            self.button_list = self.button_row = self._list = FittedScrollFrame(self.content, width=440, height=0)
            self._list_height = min(len(options), MAX_STACKED) * _STACKED_HEIGHT
            self.button_list.pack(fill="both", expand=True, pady=(0, 16))
        self.on_result = on_result
        self.cancel_value = cancel_value
        self.values = [value for _text, value, _style in options]
        for index, (text, _value, style) in enumerate(options):
            button = self.add_button(text, lambda i=index: self.choose(self.values[i]), style)
            if stacked:
                button.pack(side="top", fill="x", padx=4, pady=4)
        self.focus_index = max(0, min(focus_index, len(self.buttons) - 1))
        self.fit()
        self.paint()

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
        super().paint()
        if self.button_list is not None and self.buttons:
            scroll_into_view(self.button_list, self.buttons[self.focus_index])

    def _scroll_text(self, action: str) -> bool:
        """Move a text that is too long for the window. False when the press is for the buttons."""
        steps = {
            ACTION_UP: -_TEXT_STEP, ACTION_DOWN: _TEXT_STEP, ACTION_SCROLL_UP: -_TEXT_PAGE, ACTION_SCROLL_DOWN: _TEXT_PAGE,
        }.get(action)
        if steps is None or self.text is None:
            return False
        if action == ACTION_UP and self.button_list is not None and self.focus_index > 0:
            return False  # back up through the stacked buttons first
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


def wrap_to_parent(label: Any, padding: int = 0) -> None:
    """Wrap the text of ``label`` at the width its parent really has, minus ``padding``."""

    def _resized(event: Any) -> None:
        width = max(int(event.width / label._get_widget_scaling()) - padding, 120)
        if label.winfo_exists() and width != label.cget("wraplength"):
            label.configure(wraplength=width)

    label.master.bind("<Configure>", _resized, add="+")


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
    level: str = "info",
    host: Any = None,
    stacked: bool = False,
) -> ButtonDialog:
    """Several buttons; B answers ``cancel_value``. ``stacked`` puts them below each other, for long texts."""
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
        stacked=stacked,
    )


# ---------------------------------------------------------------- path picker


def steam_library_dirs(steam_root: Any) -> List[Path]:
    """Game folders of every Steam library."""
    result: List[Path] = []
    for library in library_folders(Path(steam_root) if steam_root else None):
        common = library / "steamapps" / "common"
        try:
            result.append(common if common.is_dir() else library)
        except OSError:
            continue  # not readable: nothing to pick there
    return result


def picker_roots(
    steam_root: Any = None,
    *,
    home: Optional[Path] = None,
    media_root: Optional[Path] = None,
    user: Optional[str] = None,
) -> List[Tuple[str, Path]]:
    """Home, each removable drive under /run/media, then the Steam library folders."""
    home = Path(home) if home is not None else Path.home()
    media_root = Path(media_root) if media_root is not None else MEDIA_ROOT
    user = user or os.environ.get("USER") or home.name
    roots: List[Tuple[str, Path]] = [("Home", home)]
    try:
        children = sorted((p for p in media_root.iterdir() if p.is_dir()), key=lambda p: p.name.casefold())
    except OSError:
        children = []
    for child in children:
        if child.name == user:
            # /run/media/<user>/<label> (desktop Linux and newer SteamOS)
            try:
                cards = sorted((p for p in child.iterdir() if p.is_dir()), key=lambda p: p.name.casefold())
            except OSError:
                cards = []
            roots.extend((f"Drive {card.name}", card) for card in cards)
        else:
            roots.append((f"Drive {child.name}", child))
    roots.extend(("Steam library", folder) for folder in steam_library_dirs(steam_root))
    seen = set()
    unique: List[Tuple[str, Path]] = []
    for label, path in roots:
        key = os.path.realpath(path)
        if key in seen:
            continue
        seen.add(key)
        unique.append((label, path))
    return unique


def _matches(name: str, patterns: Sequence[str]) -> bool:
    if not patterns:
        return True
    lowered = name.casefold()
    return any(fnmatch.fnmatch(lowered, pattern.casefold()) for pattern in patterns)


def list_folder(
    path: Path, *, include_files: bool, patterns: Sequence[str] = (), limit: int = MAX_LISTED
) -> Tuple[List[Path], List[Path], bool]:
    """Visible subfolders and matching files, sorted, at most ``limit`` in all.

    Raises OSError when the folder cannot be read.
    """
    dirs: List[Path] = []
    files: List[Path] = []
    with os.scandir(path) as entries:
        for entry in entries:
            if entry.name.startswith("."):
                continue
            try:
                is_dir = entry.is_dir()
            except OSError:
                continue
            if is_dir:
                dirs.append(Path(entry.path))
            elif include_files and _matches(entry.name, patterns):
                files.append(Path(entry.path))
    dirs.sort(key=lambda p: p.name.casefold())
    files.sort(key=lambda p: p.name.casefold())
    truncated = len(dirs) + len(files) > limit
    if truncated:
        dirs = dirs[:limit]
        files = files[: max(0, limit - len(dirs))]
    return dirs, files, truncated


class PathPicker(OverlayDialog):
    """Folder or file picker the pad can drive.

    Up/Down move, A opens a folder or picks a file, X uses the open folder,
    B goes up one folder (from the list of places it cancels).
    """

    def __init__(
        self,
        app: Any,
        on_pick: Callable[[Optional[Path]], None],
        *,
        title: str,
        mode: str = PICK_FOLDER,
        patterns: Sequence[str] = (),
        initial: Optional[Path] = None,
        host: Any = None,
        roots: Optional[List[Tuple[str, Path]]] = None,
        allow_system: Optional[bool] = None,
    ):
        super().__init__(app, host, title, "", wraplength=560)
        self.on_pick = on_pick
        self.mode = mode
        self.patterns = tuple(patterns)
        self.roots = roots if roots is not None else picker_roots(_app_steam_root(app))
        self.allow_system = (not SteamOSHelper.is_game_mode()) if allow_system is None else allow_system
        self.cwd: Optional[Path] = None
        self.items: List[Tuple[str, str, Optional[Path]]] = []
        self.rows: List[Any] = []
        self.path_label = ctk.CTkLabel(
            self.content, text="", anchor="w", justify="left", wraplength=560,
            text_color=COLOR_TEXT_SECONDARY, font=ctk.CTkFont(size=13),
        )
        self.path_label.pack(fill="x", pady=(0, 6))
        self.list_frame = self._list = ctk.CTkScrollableFrame(
            self.content, width=560, height=300, fg_color=COLOR_ELEVATION_2,
            border_width=1, border_color=COLOR_BORDER_2,
        )
        self.list_frame._scrollbar.configure(height=0)  # it asks for 200 otherwise
        self.list_frame.pack(fill="both", expand=True)
        self._list_height = 300
        self.note_label = ctk.CTkLabel(
            self.content, text="", anchor="w", text_color=COLOR_TEXT_MUTED, font=ctk.CTkFont(size=12)
        )
        self.note_label.pack(fill="x", pady=(4, 0))
        start = user_folder(initial)
        self.show(start if start is not None and start.is_dir() else None)

    # -- listing

    def show(self, folder: Optional[Path]) -> None:
        """List ``folder``, or the places (roots) when it is None."""
        self.cwd = folder
        for row in self.rows:
            try:
                row.destroy()
            except Exception:
                pass
        self.rows = []
        items: List[Tuple[str, str, Optional[Path]]] = []
        note = ""
        if folder is None:
            self.path_label.configure(text="Places")
            items = [(f"{label}   {path}", "root", path) for label, path in self.roots]
        else:
            self.path_label.configure(text=str(folder))
            items.append(("..   Up one folder", "up", None))
            try:
                dirs, files, truncated = list_folder(
                    folder, include_files=self.mode != PICK_FOLDER, patterns=self.patterns
                )
            except OSError as exc:
                dirs, files, truncated = [], [], False
                note = f"Cannot open this folder: {exc.strerror or exc}"
            items.extend((f"{d.name}/", "dir", d) for d in dirs)
            items.extend((f.name, "file", f) for f in files)
            if truncated:
                note = f"Only the first {MAX_LISTED} entries are shown."
            elif not note and not dirs and not files:
                note = "Nothing to pick here." if self.mode == PICK_FILE else "No subfolders here."
        self.items = items
        self.note_label.configure(text=note)
        for index, (label, _kind, _path) in enumerate(items):
            row = ctk.CTkButton(
                self.list_frame,
                text=label,
                anchor="w",
                height=40,
                font=ctk.CTkFont(size=14),
                fg_color=COLOR_ELEVATION_2,
                hover_color=COLOR_ELEVATION_3,
                text_color=COLOR_TEXT_PRIMARY,
                border_width=0,
                border_color=COLOR_BORDER_FOCUSED,
                command=lambda i=index: self.activate(i),
            )
            row.pack(fill="x", pady=1, padx=2)
            self.rows.append(row)
        self._build_buttons()
        self.fit()
        self.focus_index = 0
        self.paint()

    def _build_buttons(self) -> None:
        for button in self.buttons:
            try:
                button.destroy()
            except Exception:
                pass
        self.buttons = []
        self.button_actions: List[Callable[[], None]] = []

        def add(text: str, action: Callable[[], None], style: str = STYLE_NORMAL) -> None:
            self.add_button(text, action, style)
            self.button_actions.append(action)

        if self.mode != PICK_FILE and self.cwd is not None:
            add("Use this folder", self.use_folder, STYLE_PRIMARY)
        if self.allow_system:
            if self.mode == PICK_FOLDER_OR_FILE:
                add("System folder picker…", lambda: self.open_system_picker(PICK_FOLDER))
                add("System file picker…", lambda: self.open_system_picker(PICK_FILE))
            else:
                add("System picker…", lambda: self.open_system_picker(self.mode))
        add("Cancel", self.cancel)

    def entries(self) -> List[Tuple[str, str, Optional[Path]]]:
        return list(self.items)

    def index_of(self, path: Path) -> int:
        for index, (_label, _kind, item_path) in enumerate(self.items):
            if item_path is not None and Path(item_path) == Path(path):
                return index
        raise ValueError(path)

    # -- results

    def finish(self, path: Path) -> None:
        if self.closed:
            return
        self.close()
        self.on_pick(path)

    def cancel(self) -> None:
        if self.closed:
            return
        self.close()
        self.on_pick(None)

    def use_folder(self) -> None:
        if self.mode != PICK_FILE and self.cwd is not None:
            self.finish(self.cwd)

    def go_up(self) -> None:
        if self.cwd is None:
            return
        root_paths = {os.path.realpath(path) for _label, path in self.roots}
        parent = self.cwd.parent
        if os.path.realpath(self.cwd) in root_paths or parent == self.cwd:
            self.show(None)
        else:
            self.show(parent)

    def activate(self, index: int) -> None:
        if not (0 <= index < len(self.items)):
            return
        _label, kind, path = self.items[index]
        if kind == "up":
            self.go_up()
        elif kind in ("root", "dir") and path is not None:
            self.show(path)
        elif kind == "file" and path is not None:
            self.finish(path)

    def _filetypes(self) -> List[Tuple[str, str]]:
        if self.patterns:
            return [("Matching files", " ".join(self.patterns)), ("All files", "*")]
        return [("All files", "*")]

    def open_system_picker(self, kind: str) -> None:
        """Open the native picker once the press that asked for it is handled.

        A pad press is handled by the reader of the window's queue. The picker blocks
        its caller, so the presses made meanwhile would wait there and act afterwards.
        """
        if native_dialog_active(self.app):
            return
        opening = native_dialog(self.app)
        opening.__enter__()  # from now on presses are dropped

        def _open() -> None:
            try:
                if not self.closed:
                    self.system_pick(kind)
            finally:
                opening.__exit__(None, None, None)

        self.app.after(1, _open)

    def system_pick(self, kind: str) -> None:
        """Native picker (Desktop Mode only). Cancelling it returns here."""
        from tkinter import filedialog

        initial = str(self.cwd or Path.home())
        with native_dialog(self.app):
            if kind == PICK_FILE:
                chosen = filedialog.askopenfilename(
                    parent=self.host, title=self.title, initialdir=initial, filetypes=self._filetypes()
                )
            else:
                chosen = filedialog.askdirectory(parent=self.host, title=self.title, initialdir=initial, mustexist=True)
        if chosen:
            self.finish(Path(chosen))

    # -- input

    def on_action(self, action: str) -> None:
        total = len(self.items) + len(self.buttons)
        if action in (ACTION_UP, ACTION_LEFT):
            self.focus_index = max(0, self.focus_index - 1)
        elif action in (ACTION_DOWN, ACTION_RIGHT):
            self.focus_index = min(total - 1, self.focus_index + 1)
        elif action == ACTION_SCROLL_UP:
            self.focus_index = max(0, self.focus_index - _PAGE_STEP)
        elif action == ACTION_SCROLL_DOWN:
            self.focus_index = min(total - 1, self.focus_index + _PAGE_STEP)
        elif action == ACTION_SELECT:
            if self.focus_index < len(self.items):
                self.activate(self.focus_index)
            else:
                self.button_actions[self.focus_index - len(self.items)]()
            return
        elif action == ACTION_QUICK_ACTION:
            self.use_folder()
            return
        elif action == ACTION_BACK:
            if self.cwd is None:
                self.cancel()
            else:
                self.go_up()
            return
        else:
            return
        self.paint()

    def paint(self) -> None:
        rows = len(self.rows)
        for index, row in enumerate(self.rows):
            try:
                row.configure(border_width=2 if index == self.focus_index else 0)
            except Exception:
                pass
        paint_focus(self.buttons, self.focus_index - rows)
        if 0 <= self.focus_index < rows:
            try:
                canvas = self.list_frame._parent_canvas
                canvas.yview_moveto(max(0.0, (self.focus_index - 3) / max(1, rows)))
            except Exception:
                pass


def _app_steam_root(app: Any) -> Any:
    scanner = getattr(app, "steam_scanner", None)
    getter = getattr(scanner, "get_steam_root", None)
    if getter is None:
        return None
    try:
        return getter()
    except Exception:
        return None


def pick_path(
    app: Any,
    on_pick: Callable[[Optional[Path]], None],
    *,
    title: str,
    mode: str = PICK_FOLDER,
    patterns: Sequence[str] = (),
    initial: Optional[Path] = None,
    host: Any = None,
) -> PathPicker:
    """Open the pad picker. ``on_pick`` gets the chosen path, or None on cancel.

    A second request while a picker is open on the same window returns that
    picker instead of opening another one.
    """
    target = host if host is not None else app
    for dialog in open_dialogs(app):
        if isinstance(dialog, PathPicker) and dialog.host is target and dialog.alive():
            dialog.lift()
            return dialog
    return PathPicker(app, on_pick, title=title, mode=mode, patterns=patterns, initial=initial, host=host)
