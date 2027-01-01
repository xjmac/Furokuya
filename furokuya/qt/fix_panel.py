"""What the page of a game shows while Furokuya looks for a fix: a question or an advice below the strip."""

from __future__ import annotations

import functools
import time
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

from . import furoko, jobs
from .focus import in_rows
from .look import Font, line_height, wrapped
from .page_layout import PageLayout
from .page_look import RING_SPACE, button_width, row
from .page_question import DARK, Button, Hint, PageQuestion
from .patch_run import Counted
from .theme import COLOR_TEXT_PRIMARY, COLOR_TEXT_SECONDARY, STRIP_NOTICE

# A press so soon after another panel came up was meant for the one before.
PAUSE_SECONDS = 0.35
DONE, NOW, AHEAD, UNDONE = "done", "now", "ahead", "undone"
_SIGNS = {DONE: "check", UNDONE: "undo"}
_GAP = 12
_DOT = 28
_BESIDE_DOT = _DOT + 14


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


def _name(value: str) -> str:
    return f"panel {value}"


class FixPanel(PageQuestion):
    """Stays as it is after an answer until another one takes its place, because the answer may start some work."""

    fades = False

    def __init__(self, app: Any, panel: Panel, on_result: Callable[[Optional[str]], None], on_leave: Callable[[], None]) -> None:
        # The main button is the dark one, wherever it stands.
        main = next((button.value for button in panel.buttons if button.look == DARK), panel.buttons[-1].value if panel.buttons else "")
        first = panel.focus or (panel.cards[0].value if panel.cards else main)
        super().__init__(
            panel.word, [line for line in panel.lines if line], [self._button(one, one.look) for one in panel.buttons], _name(first),
            lambda _nothing: None,
        )
        self.app, self.panel, self.on_result, self.on_leave = app, panel, on_result, on_leave
        self.colors, self.pose, self.run = panel.colors, panel.pose, panel.run
        self.below = [self._button(one, "") for one in (*(Answer(card.value, card.name) for card in panel.cards), *panel.more)]
        self.locked = False
        self._waits_until = time.monotonic() + PAUSE_SECONDS

    def _button(self, one: Answer, look: str) -> Button:
        return Button(_name(one.value), one.text, functools.partial(self.choose, one.value), look)

    # -- answers

    def choose(self, value: Optional[str]) -> None:
        """None is what B does."""
        if value is None and self.locked and not jobs.busy(self.app):
            self.on_leave()  # whatever the answer waits for, there is always a way out
        elif not self.locked and time.monotonic() >= self._waits_until:
            self.locked = True
            self.on_result(value)

    def _columns(self, layout: PageLayout) -> int:
        return 2 if layout.compact and len(self.panel.cards) > 3 else 3

    def rows(self, layout: PageLayout, _cover_columns: int) -> List[List[str]]:
        cards, more = [_name(card.value) for card in self.panel.cards], [_name(one.value) for one in self.panel.more]
        found = [[button.name for button in self.buttons], *(list(some) for some in in_rows(cards, self._columns(layout))), more]
        return [some for some in found if some]

    def hints(self, _name: str, text: str) -> List[Hint]:
        return [*([("A", text)] if text and text != self.panel.back else []), ("B", self.panel.back)]

    # -- what is below the strip, with its place there

    def draw(self, layout: PageLayout) -> Tuple[List[Dict[str, Any]], int]:
        """The parts for QML, and how far down they reach."""
        return self._cards(layout) if self.panel.cards else self._words(layout)

    def _cards(self, layout: PageLayout) -> Tuple[List[Dict[str, Any]], int]:
        panel, big, columns = self.panel, layout.sized, self._columns(layout)
        width = (layout.width - 2 * layout.margin - (columns - 1) * _GAP) // columns
        height = big(88, 64) if panel.low else big(130, 100)
        left, top = layout.margin - RING_SPACE, layout.gap - RING_SPACE
        parts = []
        for index, card in enumerate(panel.cards):
            line, column = divmod(index, columns)
            parts.append({
                "key": _name(card.value), "kind": "row", "x": left + column * (width + _GAP), "y": top + line * (height + _GAP),
                "width": width + 2 * RING_SPACE, "height": height + 2 * RING_SPACE,
                **row(card.symbol, card.name, width=width, size=big(19, 17), below=card.below),
            })
        low = parts[-1]["y"] + height + 2 * RING_SPACE
        if panel.more:
            low += big(8, 0)
            tall = big(48, 44) + 2 * RING_SPACE
            for one in panel.more:
                wide = button_width(one.text, 16)
                parts.append({
                    "key": _name(one.value), "kind": "button", "x": left, "y": low, "width": wide, "height": tall, "text": one.text,
                    "size": 16, "look": "plain",
                })
                left += wide + _GAP - 2 * RING_SPACE
            low += tall + big(8, 2)
        return parts, low

    def _words(self, layout: PageLayout) -> Tuple[List[Dict[str, Any]], int]:
        """An advice on the left, and the steps on the right."""
        panel, big = self.panel, layout.sized
        parts: List[Dict[str, Any]] = []

        def text(key: str, words: str, size: int, x: int, y: int, width: int, color: str = COLOR_TEXT_PRIMARY, bold: bool = False) -> int:
            """Returns where it ends."""
            font = Font(size, bold=bold)
            lines, line = wrapped(font, words, width), line_height(font)
            parts.append({
                "key": key, "kind": "text", "x": x, "y": y, "width": width, "height": len(lines) * line, "text": "\n".join(lines),
                "size": size, "color": color, "bold": bold, "line": line,
            })
            return y + len(lines) * line

        wide = layout.story + 10  # a little into the gap, so that these texts fit on the page of a small window
        left = text("head", panel.head, big(32, 24), layout.margin, layout.gap, wide, bold=True) if panel.head else layout.gap
        for number, paragraph in enumerate(panel.texts):
            left = text(f"text {number}", paragraph, big(17, 16), layout.margin, left + big(12, 8), wide)

        x = layout.actions_at - 4
        room = layout.actions - 50

        def dot(key: str, y: int, number: int, state: str) -> None:
            sign = _SIGNS.get(state, "")
            parts.append({
                "key": key, "kind": "dot", "x": x, "y": y, "width": _DOT, "height": _DOT, "state": state, "icon": sign,
                "text": "" if sign else str(number),
            })

        if panel.run is not None:
            right, tall = layout.gap + 2, big(44, 40)
            now = panel.run.steps[-1][0] + 1 if panel.run.ended else panel.run.step
            size = big(17, 16)
            middle = (tall - line_height(Font(size))) // 2
            for shown, (number, words) in enumerate(panel.run.steps, 1):
                is_now = number == now
                dot(f"dot {shown}", right + (tall - _DOT) // 2, shown, NOW if is_now else DONE if number < now else AHEAD)
                text(f"step {shown}", words, size, x + _BESIDE_DOT, right + middle, room,
                     COLOR_TEXT_PRIMARY if is_now else COLOR_TEXT_SECONDARY, is_now)
                right += tall + 4
            right = text("note", panel.note, big(16, 15), x, right - 2 + big(18, 10), layout.actions)
            return parts, max(left, right) + 8
        right = layout.gap + 4
        for number, step in enumerate(panel.steps, 1):
            strong = step.state == NOW
            dot(f"dot {number}", right, number, step.state)
            low = text(f"step {number}", step.name, big(17, 16), x + _BESIDE_DOT, right + 2, room,
                       COLOR_TEXT_PRIMARY if strong else COLOR_TEXT_SECONDARY, strong)
            if step.below:
                low = text(f"below {number}", step.below, big(15, 14), x + _BESIDE_DOT, low + 2, room, COLOR_TEXT_SECONDARY)
            right = max(low, right + _DOT) + big(12, 10)
        return parts, max(left, right) + 8
