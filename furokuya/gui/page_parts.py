"""The strip, the lines and the steps on the page of a game."""

from typing import Any, Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple

import customtkinter as ctk

from .icons import icon
from .look import text_width
from .page_layout import PageLayout
from .patch_run import Counted
from .theme import (
    COLOR_CANVAS,
    COLOR_ELEVATION_1,
    COLOR_ELEVATION_2,
    COLOR_ON_PRIMARY,
    COLOR_PRIMARY,
    COLOR_PROGRESS_TRACK,
    COLOR_TEXT_MUTED,
    COLOR_TEXT_PRIMARY,
    COLOR_TEXT_SECONDARY,
    COLOR_TRACK,
    DANGER_BUTTON,
    PLAIN_BUTTON,
    SELECTED_BUTTON,
    STRIP_BUTTON,
    focus_color,
    mixed,
    outline_button,
)

DARK, LIGHT, OUTLINE, DANGER = "dark", "light", "outline", "danger"
_RING_ROOM = 7  # between a button on the strip and the outer edge of the ring around it
_LOOKS: Dict[str, Dict[str, Any]] = {DARK: STRIP_BUTTON, LIGHT: SELECTED_BUTTON, DANGER: DANGER_BUTTON}


class StripButton(NamedTuple):
    name: str  # tells it apart when the page is built again
    text: str
    press: Callable[[], Any]
    look: str = DARK


class PageStrip(ctk.CTkFrame):
    """The strip under the picture: where the game stands, and the button for what comes next.

    The page also asks here, and shows how far a patch is.
    """

    def __init__(self, parent: Any, layout: PageLayout, make_button: Callable[..., Any]):
        super().__init__(parent, corner_radius=0)
        self._layout = layout
        self._make_button = make_button
        self.buttons: List[Any] = []
        self._specs: List[StripButton] = []  # of the buttons
        self._colors: Tuple[str, str] = ("", "")
        self.word: Any = None
        self.lines: List[Any] = []
        self._right = 0
        self._count: Any = None
        self._percent: Any = None
        self.bar: Any = None
        self.grid_columnconfigure(1, weight=1)

    def show(
        self, colors: Tuple[str, str], word: str, lines: Sequence[str], buttons: Sequence[StripButton] = ()
    ) -> None:
        for child in self.winfo_children():
            child.destroy()
        self.buttons, self.bar, self._right = [], None, 0
        self._specs, self._colors = list(buttons), colors
        ground, ink = colors
        big = self._layout.sized
        self.configure(fg_color=ground)
        self.word = ctk.CTkLabel(self, text=word, font=ctk.CTkFont(size=big(28, 24), weight="bold"), text_color=ink)
        self.word.grid(row=0, column=0, sticky="w")
        texts = ctk.CTkFrame(self, fg_color="transparent")
        texts.grid(row=0, column=1, sticky="w")
        self.lines = []
        for line in lines:
            label = ctk.CTkLabel(
                texts, text=line, font=ctk.CTkFont(size=big(16, 15)), text_color=ink, height=22, justify="left", anchor="w"
            )
            label.pack(anchor="w")
            self.lines.append(label)
        if buttons:
            self._add_buttons(ground, ink, buttons)
        self.fit(self._layout)

    def change(self, colors: Tuple[str, str], word: str, lines: Sequence[str], buttons: Sequence[StripButton]) -> bool:
        """Other words on the same strip, which does not flicker as a new one does. False when it has other parts."""
        def parts(specs: Sequence[StripButton]) -> List[Tuple[str, str]]:
            return [(spec.name, spec.look) for spec in specs]

        if (
            self.word is None or self.bar is not None or colors != self._colors
            or len(lines) != len(self.lines) or parts(buttons) != parts(self._specs)
        ):
            return False
        for label, text in zip((self.word, *self.lines), (word, *lines)):
            if label.cget("text") != text:
                label.configure(text=text)
        self._right = 0
        for button, old, spec in zip(self.buttons, self._specs, buttons):
            width = self._button_width(spec.text)
            if spec.text != old.text:
                button.configure(text=spec.text, width=width)
            button.configure(command=spec.press)
            self._right += width + 2 * _RING_ROOM
        self._specs = list(buttons)
        self.fit(self._layout)
        return True

    def _button_font(self) -> Any:
        return ctk.CTkFont(size=self._layout.sized(19, 17), weight="bold")

    def _button_width(self, text: str) -> int:
        return text_width(self._button_font(), text) + 2 * self._layout.sized(30, 22)

    def _add_buttons(self, ground: str, ink: str, buttons: Sequence[StripButton]) -> None:
        big = self._layout.sized
        row = ctk.CTkFrame(self, fg_color="transparent")
        row.grid(row=0, column=2, sticky="e")
        for spec in buttons:
            font, width = self._button_font(), self._button_width(spec.text)
            ring = ctk.CTkFrame(row, fg_color=ground, corner_radius=8)
            ring.pack(side="left")
            look = outline_button(ground, ink) if spec.look == OUTLINE else _LOOKS[spec.look]
            button = self._make_button(
                ring, spec.name, spec.text, spec.press, width=width, height=big(56, 52), font=font, **look
            )
            button.pack(padx=_RING_ROOM, pady=_RING_ROOM)
            button._focus_ring = ring
            self.buttons.append(button)
            self._right += width + 2 * _RING_ROOM

    def show_run(self, colors: Tuple[str, str], run: Counted) -> None:
        """How far it is, with a bar where the buttons are otherwise."""
        self.show(colors, run.word, ("", ""))
        big, ink = self._layout.sized, colors[1]
        meter = ctk.CTkFrame(self, fg_color="transparent")
        meter.grid(row=0, column=2, sticky="e")
        meter.grid_columnconfigure(0, weight=1)
        font = ctk.CTkFont(size=big(16, 15), weight="bold")
        self._count = ctk.CTkLabel(meter, text="", font=font, text_color=ink, height=20)
        self._count.grid(row=0, column=0, sticky="w")
        self._percent = ctk.CTkLabel(meter, text="", font=font, text_color=ink, height=20)
        self._percent.grid(row=0, column=1, sticky="e")
        self._right = big(500, 380)
        self.bar = ctk.CTkProgressBar(
            meter, width=self._right, height=18, corner_radius=2, border_width=2, border_color=ink,
            fg_color=COLOR_PROGRESS_TRACK, progress_color=ink,
        )
        self.bar.grid(row=1, column=0, columnspan=2, pady=(6, 4))
        self.tell(run)
        self.fit(self._layout)

    def tell(self, run: Counted) -> None:
        """Another number of files, or another step."""
        for label, text in zip((*self.lines, self._count, self._percent), (run.step_text, run.now, run.count, run.percent)):
            label.configure(text=text)
        known = run.share >= 0
        mode = "determinate" if known else "indeterminate"
        if self.bar.cget("mode") != mode:
            self.bar.stop()
            self.bar.configure(mode=mode)
            if not known:
                self.bar.start()
        if known:
            self.bar.set(run.share)

    def fit(self, layout: PageLayout) -> None:
        """Another width of the window. A text without room for it wraps, and the strip gets higher."""
        self._layout = layout
        big, scale = layout.sized, self._get_widget_scaling()
        self.grid_rowconfigure(0, minsize=round(layout.strip * scale))
        if self.word is None:
            return
        gap = big(32, 22)
        self.word.grid(padx=(layout.margin, gap))
        used = 2 * layout.margin + text_width(self.word.cget("font"), self.word.cget("text")) + gap
        for label in self.lines:
            label.configure(wraplength=max(layout.width - used - self._right - 24, 180))
        for child in self.grid_slaves(row=0, column=2):
            child.grid(padx=(24, layout.margin - (_RING_ROOM if self.buttons else 0)))

    def paint(self, focused: Any) -> None:
        """The ring around one of the buttons, or around none."""
        for button in self.buttons:
            paint_ring(button, button is focused)


def paint_ring(button: Any, on: bool) -> None:
    """The ring of the focus: around a button on the strip, and inside the edge of any other."""
    ring = getattr(button, "_focus_ring", button)
    ring.configure(border_width=(4 if ring is not button else 3) if on else 0, border_color=focus_color(ring))


class NoteLine(ctk.CTkFrame):
    """A line below the strip, with a button when there is something to do or to see."""

    def __init__(self, parent: Any, layout: PageLayout, text: str, button: Optional[Callable[[Any], Any]] = None):
        super().__init__(parent, fg_color=COLOR_ELEVATION_1, corner_radius=0)
        self.grid_columnconfigure(0, weight=1)
        self.label = ctk.CTkLabel(
            self, text=text, font=ctk.CTkFont(size=layout.sized(16, 15)), text_color=COLOR_TEXT_PRIMARY, height=22,
            justify="left", anchor="w",
        )
        self.label.grid(row=0, column=0, sticky="w", pady=6)
        self.button = button(self) if button is not None else None
        if self.button is not None:
            self.button.grid(row=0, column=1)
        self.fit(layout)

    def fit(self, layout: PageLayout) -> None:
        self.grid_rowconfigure(0, minsize=round(layout.line * self._get_widget_scaling()))
        self.label.grid(padx=(layout.margin, 24))
        room = layout.width - 2 * layout.margin
        if self.button is not None:
            self.button.grid(padx=(0, layout.margin))
            room -= 24 + self.button.winfo_reqwidth() / self._get_widget_scaling()
        self.label.configure(wraplength=max(int(room), 180))


class StepList(ctk.CTkFrame):
    """The steps of something that runs: done, now, and next."""

    def __init__(self, parent: Any, layout: PageLayout, note: str):
        super().__init__(parent, fg_color="transparent")
        self._step = 0
        self._sizes = layout.sized(17, 16), layout.sized(44, 40)
        self._rows = ctk.CTkFrame(self, fg_color="transparent")
        self._rows.pack(anchor="w")
        ctk.CTkLabel(
            self, text=note, font=ctk.CTkFont(size=layout.sized(16, 15)), text_color=COLOR_TEXT_PRIMARY,
            wraplength=layout.actions, justify="left", anchor="w",
        ).pack(anchor="w", pady=(layout.sized(18, 10), 0))

    def tell(self, run: Counted) -> None:
        now = run.steps[-1][0] + 1 if run.ended else run.step
        if now == self._step:
            return
        self._step = now
        for child in self._rows.winfo_children():
            child.destroy()
        size, height = self._sizes
        for shown, (number, text) in enumerate(run.steps, 1):
            row = ctk.CTkFrame(self._rows, fg_color="transparent", height=height)
            row.pack(anchor="w", pady=2)
            self._dot(row, shown, number, now).grid(row=0, column=0, padx=(0, 14), pady=(height - 28) // 2)
            ctk.CTkLabel(
                row, text=text, font=ctk.CTkFont(size=size, weight="bold" if number == now else "normal"), height=28,
                text_color=COLOR_TEXT_PRIMARY if number == now else COLOR_TEXT_SECONDARY,
            ).grid(row=0, column=1)

    @staticmethod
    def _dot(row: Any, shown: int, number: int, now: int) -> Any:
        if number < now:
            return step_dot(row, symbol="check")
        return step_dot(row, str(shown), now=number == now)


def step_dot(parent: Any, text: str = "", *, symbol: str = "", now: bool = False) -> Any:
    """What stands before a step: its number while it is ``now`` or still to come, and later a symbol."""
    fill, ink = (COLOR_PRIMARY, COLOR_ON_PRIMARY) if now else (COLOR_ELEVATION_2, COLOR_TEXT_SECONDARY)
    ahead = not symbol and not now
    dot = ctk.CTkFrame(
        parent, width=28, height=28, corner_radius=14, fg_color="transparent" if ahead else fill,
        border_width=2 if ahead else 0, border_color=COLOR_TRACK,
    )
    ctk.CTkLabel(
        dot, text=text, image=icon(symbol, 16) if symbol else None, text_color=ink,
        font=ctk.CTkFont(size=14, weight="bold"), height=16, width=10,
    ).place(relx=0.5, rely=0.5, anchor="center")
    return dot


class SwitchRow(ctk.CTkFrame):
    """A switch that looks like the buttons around it, with a small line for its state."""

    def __init__(self, parent: Any, text: str, on_change: Callable[[], Any]):
        super().__init__(parent, fg_color=PLAIN_BUTTON["fg_color"], corner_radius=4, height=48)
        self.grid_propagate(False)
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)
        words = ctk.CTkFrame(self, fg_color="transparent")
        words.grid(row=0, column=0, sticky="w", padx=(14, 4), pady=4)
        name = ctk.CTkLabel(words, text=text, font=ctk.CTkFont(size=15, weight="bold"), height=20)
        name.pack(anchor="w")
        self.state = ctk.CTkLabel(words, text="", font=ctk.CTkFont(size=12), text_color=COLOR_TEXT_MUTED, height=16)
        self.switch = ctk.CTkSwitch(self, text="", width=44, switch_width=44, switch_height=24, border_width=0, command=on_change)
        self.switch.grid(row=0, column=1, padx=(0, 10))
        for widget in (self, words, name, self.state):
            widget.bind("<Button-1>", lambda _event: self.switch.toggle(), add="+")

    def say(self, text: str) -> None:
        self.state.configure(text=text)
        if text:
            self.state.pack(anchor="w")
        else:
            self.state.pack_forget()


def fade(*parts: Any) -> Callable[[], None]:
    """Paint these parts of the page as if it were far away, until the returned function is called."""
    options = ("fg_color", "hover_color", "text_color", "text_color_disabled", "progress_color", "button_color", "button_hover_color")
    before: List[Tuple[Any, Dict[str, str]]] = []

    def visit(widget: Any) -> None:
        colors = {}
        for option in options:
            try:
                color = widget.cget(option)
            except Exception:  # this kind of widget does not have it
                continue
            if isinstance(color, str) and color.startswith("#"):
                colors[option] = color
        if colors:
            before.append((widget, colors))
        for child in widget.winfo_children():
            visit(child)

    for part in parts:
        visit(part)
    for widget, colors in before:
        widget.configure(**{option: mixed(color, COLOR_CANVAS, 0.6) for option, color in colors.items()})

    def undo() -> None:
        for widget, colors in before:
            if widget.winfo_exists():
                widget.configure(**colors)

    return undo
