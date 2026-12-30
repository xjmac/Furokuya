"""Pieces that several screens of the window share."""

import re
from typing import Any, Callable, List, Optional, Sequence, Tuple

import customtkinter as ctk

from ..types import LibraryStatusInfo
from .button_names import SIGNS, button_name
from .icons import disc
from .look import text_width
from .status import show_backup_mark, status_word, strip_colors, strip_text
from .theme import (
    COLOR_ELEVATION_1,
    COLOR_ERROR,
    COLOR_HINT_BAR,
    COLOR_ON_SELECTED,
    COLOR_SELECTED,
    COLOR_TEXT_MUTED,
    COLOR_TEXT_PRIMARY,
    COLOR_TEXT_SECONDARY,
    COLOR_WARNING,
    MIN_TOUCH_TARGET,
    STRIP_BUTTON,
    STRIP_NOTICE,
)

Hint = Tuple[str, str]
Action = Tuple[str, Callable[[], Any]]  # the text of a button and what it does


class StatusStrip(ctk.CTkFrame):
    """The coloured strip with a game's status, and at its right end the backup and the rating.

    It is as big as its text, or as ``width`` and ``height`` say.
    """

    def __init__(
        self,
        parent: Any,
        status_info: LibraryStatusInfo,
        *,
        rating: Any = None,
        size: int = 13,
        width: int = 0,
        height: int = 0,
    ):
        word = status_info.get("status_word") or status_word(status_info)
        strip, ink = strip_colors(word)
        super().__init__(parent, fg_color=strip, corner_radius=0, width=width, height=height)
        if width:
            self.pack_propagate(False)
        text, bold, light = strip_text(word), ctk.CTkFont(size=size, weight="bold"), ctk.CTkFont(size=size - 1)
        # Packed from the right end: the rating comes last.
        details = [f"{float(rating):.1f}"] if rating else []
        if status_info.get("show_backup_mark") or show_backup_mark(status_info):
            details.append("Backup")
        if width and text_width(bold, text) + sum(text_width(light, detail) + 8 for detail in details) > width - 24:
            text = word  # the short one
        ctk.CTkLabel(self, text=text, font=bold, text_color=ink, height=24).pack(side="left", padx=(11, 6), pady=2)
        for index, detail in enumerate(details):
            ctk.CTkLabel(self, text=detail, font=light, text_color=ink, height=24).pack(
                side="right", padx=(0, 8 if index else 11), pady=2
            )


class ButtonHints(ctk.CTkFrame):
    """What the buttons do now: each button in a pill, with its action beside it.

    The hints name the buttons of an Xbox pad. ``held`` says what the user holds, and they are shown with its names.
    """

    def __init__(self, parent: Any, held: Callable[[], str]):
        super().__init__(parent, fg_color="transparent")
        self._held = held
        self._given: Tuple[Hint, ...] = ()
        self._hints: Tuple[Hint, ...] = ()
        self._actions: List[Any] = []  # the labels beside the pills

    def show(self, hints: Sequence[Hint]) -> None:
        self._given = tuple(hints)
        held = self._held()
        shown = tuple((button_name(button, held), action) for button, action in hints)
        if shown == self._hints:
            return
        same_buttons = [button for button, _action in shown] == [button for button, _action in self._hints]
        self._hints = shown
        if same_buttons:  # made anew, all of them would be gone for a moment
            for label, (_button, action) in zip(self._actions, shown):
                if label.cget("text") != action:
                    label.configure(text=action)
            return
        self._actions = []
        for child in self.winfo_children():
            child.destroy()
        for button, action in self._hints:
            if button in SIGNS:
                sign = disc(SIGNS[button], 48, COLOR_SELECTED, COLOR_ON_SELECTED)
                pill = ctk.CTkLabel(self, text="", height=24, image=ctk.CTkImage(sign, size=(24, 24)))
            else:
                pill = ctk.CTkLabel(
                    self,
                    text=button,
                    width=24,
                    height=24,
                    corner_radius=12,
                    font=ctk.CTkFont(size=12, weight="bold"),
                    fg_color=COLOR_SELECTED,
                    text_color=COLOR_ON_SELECTED,
                )
            pill.pack(side="left", padx=(0, 6))
            label = ctk.CTkLabel(self, text=action, font=ctk.CTkFont(size=13), text_color=COLOR_TEXT_SECONDARY)
            label.pack(side="left", padx=(0, 18))
            self._actions.append(label)

    def rename(self) -> None:
        """The user holds something else now."""
        self.show(self._given)

    def cget(self, attribute_name: str) -> Any:
        if attribute_name == "text":
            return "     ".join(f"{button}  {action}" for button, action in self._hints)
        return super().cget(attribute_name)


class NoticeStrip(ctk.CTkFrame):
    """A strip across the window with a message, and mostly a button for what to do about it."""

    def __init__(self, parent: Any):
        super().__init__(parent, fg_color=STRIP_NOTICE[0], corner_radius=0)
        self._action: Optional[Action] = None
        self.grid_columnconfigure(0, weight=1)
        texts = ctk.CTkFrame(self, fg_color="transparent")
        texts.grid(row=0, column=0, sticky="ew", pady=8)
        self.lead = ctk.CTkLabel(texts, text="", font=ctk.CTkFont(size=15, weight="bold"), height=20)
        self.label = ctk.CTkLabel(texts, text="", font=ctk.CTkFont(size=15), height=20)
        for label in (self.lead, self.label):
            label.configure(justify="left", anchor="w")
            label.pack(anchor="w")
        self.button = ctk.CTkButton(
            self, text="", height=MIN_TOUCH_TARGET, font=ctk.CTkFont(size=15, weight="bold"), **STRIP_BUTTON
        )
        self.button.grid(row=0, column=1, pady=8)
        self._texts, self._margin = texts, 0
        self.set_margin(24)
        self.bind("<Configure>", lambda _event: self._wrap(), add="+")

    def say(self, text: str, action: Optional[Action] = None) -> None:
        """Yellow with a button, or without an action just a line that needs the room."""
        fill, ink = STRIP_NOTICE if action else (COLOR_ELEVATION_1, COLOR_TEXT_PRIMARY)
        self.configure(fg_color=fill)
        # The first sentence says what happened. A name such as "Vol. 2" does not end one.
        first = re.match(r"(.{12,}?[^\W\d_]{3}\.) (?=[A-Z])", text) if action else None
        lead, rest = (first.group(1), text[first.end() :]) if first else ("", text)
        for label, words in ((self.lead, lead), (self.label, rest)):
            label.configure(text=words, text_color=ink)
        if lead:
            self.lead.pack(anchor="w", before=self.label)
        else:
            self.lead.pack_forget()
        self._action = action
        if action:
            self.button.configure(text=action[0], command=action[1])
            self.button.grid(padx=(0, self._margin))
        else:
            self.button.grid_remove()
        self._wrap()

    def set_margin(self, margin: int) -> None:
        self._margin = margin
        self._texts.grid_configure(padx=(margin, 16))
        if self.button.grid_info():
            self.button.grid_configure(padx=(0, margin))
        self._wrap()

    @property
    def action_text(self) -> str:
        return self._action[0] if self._action else ""

    def _wrap(self) -> None:
        width = self.winfo_width() / self._get_widget_scaling()
        if width <= 1:
            return
        button = self.button.winfo_reqwidth() / self._get_widget_scaling() + self._margin if self._action else 0
        room = max(int(width - self._margin - 16 - button), 120)
        for label in (self.lead, self.label):
            if label.cget("wraplength") != room:
                label.configure(wraplength=room)


STATUS_MS = 10_000


class StatusLine(ctk.CTkLabel):
    """What Furokuya is doing or has done, at the right end of the bottom bar.

    A warning or an error moves to ``strip`` above the bar, and so does a text that has no room
    here. To the rest of the window it is one label with a text and a text colour. What is done is shown
    for ``STATUS_MS``; a warning or an error stays until it is dismissed or something else is said.
    """

    def __init__(
        self,
        parent: Any,
        strip: NoticeStrip,
        *,
        room: Callable[[], float],
        busy: Callable[[], bool],
        action: Callable[[str], Optional[Action]],
        on_strip: Callable[[bool], None],
    ):
        self._message, self._message_color = "", COLOR_TEXT_MUTED
        self._dismissed: Optional[str] = None
        self._moved = False  # the message had no room beside the hints, which change with every game under the mouse
        self._timer: Any = None
        self._strip, self._room, self._busy, self._action, self._on_strip = strip, room, busy, action, on_strip
        super().__init__(parent, text="", font=ctk.CTkFont(size=14), fg_color=COLOR_HINT_BAR, height=24)

    def configure(self, require_redraw: bool = False, **kwargs: Any) -> None:
        said = "text" in kwargs or "text_color" in kwargs
        if "text" in kwargs:
            text = str(kwargs.pop("text"))
            if text != self._message:
                self._dismissed, self._moved = None, False
                self._stop_timer()
            self._message = text
        if "text_color" in kwargs:
            self._message_color = kwargs.pop("text_color")
        if kwargs or require_redraw:
            super().configure(require_redraw=require_redraw, **kwargs)
        if said:
            if self._message and self._timer is None:
                self._timer = self.after(STATUS_MS, self._time_is_up)
            self.show()

    def cget(self, attribute_name: str) -> Any:
        if attribute_name == "text":
            return self._message
        if attribute_name == "text_color":
            return self._message_color
        return super().cget(attribute_name)

    def dismiss(self) -> None:
        """Hide the strip until there is something else to say."""
        self._dismissed = self._message
        self.show()

    def _stop_timer(self) -> None:
        if self._timer is not None:
            self.after_cancel(self._timer)
            self._timer = None

    def _time_is_up(self) -> None:
        self._timer = None
        if self._message and self._message_color not in (COLOR_ERROR, COLOR_WARNING):
            if self._busy():  # it says what runs
                self._timer = self.after(STATUS_MS, self._time_is_up)
            else:
                self.configure(text="")

    def destroy(self) -> None:
        self._stop_timer()
        super().destroy()

    def show(self) -> None:
        """Put the message where it belongs. Again when the room for it changes."""
        text, here, strip = self._message, "", False
        if self._message_color in (COLOR_ERROR, COLOR_WARNING):
            if text and text != self._dismissed:
                self._strip.say(text, self._action(text) or ("Dismiss", self.dismiss))
                strip = True
        elif self._fits(text) and (not self._moved or self._busy()):
            here = text
        elif self._busy():  # lines that come and go: the strip would make the window jump
            while text and not self._fits(text + "…"):
                text = text[:-1]
            here = text.rstrip() + "…"
        else:
            self._strip.say(text)
            strip = self._moved = True
        super().configure(text=here, text_color=self._message_color)
        self._on_strip(strip)

    def _fits(self, text: str) -> bool:
        return text_width(self.cget("font"), text) <= self._room()
