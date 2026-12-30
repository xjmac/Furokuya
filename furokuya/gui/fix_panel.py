"""What the page of a game shows while Furokuya looks for a fix: a question or an advice below the strip."""

import functools
import time
from typing import Any, Callable, List, NamedTuple, Optional, Sequence, Tuple

import customtkinter as ctk

from . import furoko, jobs
from .focus import in_rows
from .page_layout import PageLayout
from .page_parts import DARK, PageStrip, StepList, StripButton, step_dot
from .page_questions import PageQuestion
from .parts import Hint
from .patch_run import Counted
from .picker_parts import RING_SPACE, PageButton, Row
from .scroll_focus import FittedScrollFrame, scroll_into_view
from .theme import COLOR_TEXT_PRIMARY, COLOR_TEXT_SECONDARY, STRIP_NOTICE

# A press so soon after another panel came up was meant for the one before.
PAUSE_SECONDS = 0.35
DONE, NOW, AHEAD, UNDONE = "done", "now", "ahead", "undone"
_GAP = 12


class Answer(NamedTuple):
    """A button: what a press answers, and its text."""

    value: str
    text: str
    look: str = DARK  # on the strip


class Card(NamedTuple):
    value: str
    symbol: str
    name: str
    below: str


class Step(NamedTuple):
    state: str
    name: str
    below: str = ""


class Panel(NamedTuple):
    word: str
    lines: Tuple[str, ...]
    buttons: Tuple[Answer, ...]
    colors: Tuple[str, str] = STRIP_NOTICE
    pose: str = furoko.QUESTION
    cards: Tuple[Card, ...] = ()
    low: bool = True  # the cards. Those with an answer of three are higher
    more: Tuple[Answer, ...] = ()  # buttons below the cards
    head: str = ""
    texts: Tuple[str, ...] = ()
    steps: Tuple[Step, ...] = ()
    run: Optional[Counted] = None  # goes on while this is shown, in place of the buttons and the steps
    note: str = ""  # below its steps
    focus: str = ""  # the value that has it at first. Else the first card, or the main button
    back: str = "Back"  # what B does


class FixPanel(PageQuestion):
    """Stays as it is after an answer until another one takes its place, because the answer may start some work."""

    def __init__(
        self, app: Any, parent: Any, strip: PageStrip, layout: PageLayout, panel: Panel, on_result: Callable[[Optional[str]], None],
        on_leave: Callable[[], None],
    ):
        super().__init__(app, strip, on_result)
        self.panel, self._parent, self.on_leave = panel, parent, on_leave
        self._waits_until = time.monotonic() + PAUSE_SECONDS
        self.locked = False
        self.frame: Any = None
        self._steps: Any = None
        self.cards: List[Any] = []
        self.more: List[Any] = []
        self._layout, self._columns = layout, 1
        self._values: List[str] = []
        self.show(layout)
        # The main button is the dark one, wherever it stands.
        main = next((button.value for button in panel.buttons if button.look == DARK), panel.buttons[-1].value if panel.buttons else "")
        first = panel.focus or (panel.cards[0].value if panel.cards else main)
        self.focus_index = self._values.index(first) if first in self._values else 0

    def show(self, layout: PageLayout) -> None:
        """Make everything, for this much room."""
        panel = self.panel
        self._layout = layout
        if panel.run is not None:
            self.strip.show_run(panel.colors, panel.run)
        else:
            self.strip.show(
                panel.colors, panel.word, [line for line in panel.lines if line],
                [StripButton(one.value, one.text, functools.partial(self.choose, one.value), one.look) for one in panel.buttons],
            )
        if self.frame is not None:
            self.frame.destroy()
        self.frame = FittedScrollFrame(self._parent)
        self.cards, self.more = [], []
        if panel.cards:
            self._show_cards(panel)
        else:
            self._show_words(panel)
        self._values = [*(one.value for one in panel.buttons), *(card.value for card in panel.cards), *(one.value for one in panel.more)]

    def _show_cards(self, panel: Panel) -> None:
        layout = self._layout
        big = layout.sized
        self._columns = columns = 2 if layout.compact and len(panel.cards) > 3 else 3
        room = layout.width - 2 * layout.margin
        table = ctk.CTkFrame(self.frame, fg_color="transparent")
        table.pack(anchor="w", padx=layout.margin - RING_SPACE, pady=(layout.gap - RING_SPACE, 0))
        height = big(88, 64) if panel.low else big(130, 100)
        for index, card in enumerate(panel.cards):
            row, column = divmod(index, columns)
            widget = Row(
                table, card.symbol, card.name, width=(room - (columns - 1) * _GAP) // columns, height=height, size=big(19, 17),
                below=card.below, press=functools.partial(self.choose, card.value), canvas=self.frame._parent_canvas,
            )
            widget.grid(row=row, column=column, padx=(_GAP - 2 * RING_SPACE if column else 0, 0), pady=(_GAP - 2 * RING_SPACE if row else 0, 0))
            self.cards.append(widget)
        if not panel.more:
            return
        line = ctk.CTkFrame(self.frame, fg_color="transparent")
        line.pack(anchor="w", padx=layout.margin - RING_SPACE, pady=(big(8, 0), big(8, 2)))
        for one in panel.more:
            button = PageButton(line, one.text, functools.partial(self.choose, one.value), height=big(48, 44), size=16)
            button.pack(side="left", padx=(0, _GAP - 2 * RING_SPACE))
            self.more.append(button)

    def _show_words(self, panel: Panel) -> None:
        """An advice on the left, and the steps on the right."""
        layout = self._layout
        big = layout.sized
        words = ctk.CTkFrame(self.frame, fg_color="transparent", width=layout.story)
        words.grid(row=0, column=0, sticky="nw", padx=(layout.margin, 0), pady=(layout.gap, 8))
        self.frame.grid_columnconfigure(0, minsize=round((layout.actions_at - 4) * self.frame._get_widget_scaling()))

        def text(parent: Any, words: str, size: int, width: int, color: str = COLOR_TEXT_PRIMARY, bold: bool = False) -> Any:
            font = ctk.CTkFont(size=size, weight="bold" if bold else "normal")
            return ctk.CTkLabel(
                parent, text=words, font=font, text_color=color, wraplength=width, justify="left", anchor="w", height=0
            )

        if panel.head:
            text(words, panel.head, big(32, 24), layout.story, bold=True).pack(anchor="w")
        for paragraph in panel.texts:
            text(words, paragraph, big(17, 16), layout.story).pack(anchor="w", pady=(big(12, 8), 0))
        if panel.run is not None:
            self._steps = StepList(self.frame, layout, panel.note)
            self._steps.grid(row=0, column=1, sticky="nw", pady=(layout.gap, 8))
            self._steps.tell(panel.run)
            return
        steps = ctk.CTkFrame(self.frame, fg_color="transparent")
        steps.grid(row=0, column=1, sticky="nw", pady=(layout.gap + 4, 8))
        for number, step in enumerate(panel.steps, 1):
            row = ctk.CTkFrame(steps, fg_color="transparent")
            row.pack(anchor="w", pady=(0, big(12, 10)))
            symbol = {DONE: "check", UNDONE: "undo"}.get(step.state, "")
            dot = step_dot(row, "" if symbol else str(number), symbol=symbol, now=step.state == NOW)
            dot.grid(row=0, column=0, sticky="n", padx=(0, 14))
            names = ctk.CTkFrame(row, fg_color="transparent")
            names.grid(row=0, column=1, sticky="w", pady=(2, 0))
            room = layout.actions - 50
            strong = step.state == NOW
            text(names, step.name, big(17, 16), room, COLOR_TEXT_PRIMARY if strong else COLOR_TEXT_SECONDARY, strong).pack(anchor="w")
            if step.below:
                text(names, step.below, big(15, 14), room, COLOR_TEXT_SECONDARY).pack(anchor="w", pady=(2, 0))

    def moved_on(self) -> None:
        """What runs is at another step, or has more files done."""
        if self.panel.run is not None and not self.closed:
            self.strip.tell(self.panel.run)
            self._steps.tell(self.panel.run)

    # -- answers

    def choose(self, value: Any) -> None:
        if value is None and self.locked and not self.closed and not jobs.busy(self.app):
            self.on_leave()  # whatever the answer waits for, there is always a way out
        elif not self.closed and not self.locked and time.monotonic() >= self._waits_until:
            self.locked = True
            self.on_result(value)

    def rows(self) -> List[Sequence[Any]]:
        return [row for row in (self.strip.buttons, *in_rows(self.cards, self._columns), self.more) if row]

    def _widgets(self) -> List[Any]:
        return [*self.strip.buttons, *self.cards, *self.more]

    def paint(self) -> None:
        focused = self._widgets()[self.focus_index] if self._values else None
        self.strip.paint(focused if focused in self.strip.buttons else None)
        for widget in (*self.cards, *self.more):
            widget.paint(widget is focused)
        if focused is not None and focused not in self.strip.buttons:
            scroll_into_view(self.frame, focused)

    def press_focused(self) -> None:
        if self._values:
            self.choose(self._values[self.focus_index])

    def scroll(self, steps: int) -> None:
        self.frame.scroll(steps)

    def hints(self) -> List[Hint]:
        names = [*(one.text for one in self.panel.buttons), *(card.name for card in self.panel.cards), *(one.text for one in self.panel.more)]
        does = names[self.focus_index] if names else ""
        return [*([("A", does)] if does and does != self.panel.back else []), ("B", self.panel.back)]

    def close(self) -> None:
        super().close()
        if self.frame.winfo_exists():
            self.frame.destroy()
