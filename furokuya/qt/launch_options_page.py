"""The launch options of a game, exactly as Steam has them, with what each part does."""

from __future__ import annotations

from typing import Any, List, NamedTuple, Tuple

from PySide6.QtGui import QGuiApplication

from .. import launch_parts
from ..launch_parts import Part
from ..types import LibraryGame
from .column_page import OUTLINE, STRIP, ColumnPage, Hint, StripButton
from .look import Font, line_height, text_width, wrapped
from .page_look import ONE_LINE, RING_SPACE, marked
from .theme import COLOR_BORDER_2, COLOR_ELEVATION_1, COLOR_PRIMARY, COLOR_TEXT_PRIMARY, COLOR_TEXT_SECONDARY, STRIP_PATCHED

TITLE = "Launch options"
HOW_TO_CHANGE = "To change your own part, open the game in Steam and choose Properties."
_WHOSE = {True: "Added by Furokuya", False: "Set by you", None: ""}


class _Text(NamedTuple):
    lines: List[str]
    font: Font
    color: str

    @property
    def height(self) -> int:
        return max(len(self.lines) * line_height(self.font), ONE_LINE)


class LaunchOptionsPage(ColumnPage):
    is_page = True
    head = 0

    def __init__(self, app: Any, game_data: LibraryGame, options: str, parts: List[Part]) -> None:
        super().__init__(app, TITLE)
        self.name, self.options, self.parts = str(game_data.get("name") or ""), options, parts
        self.open()
        self._focus(STRIP, 1)

    def _lay_out(self, column: Tuple[int, int] = (0, 0)) -> None:
        super()._lay_out(column)

    def _build(self) -> None:
        self._show_strip(
            STRIP_PATCHED, TITLE, (self.name, "Exactly as Steam has them"), StripButton("copy", "Copy", self.copy, OUTLINE),
            StripButton("done", "Done", self.go_back, OUTLINE),
        )

    def _draw(self) -> None:
        sized = self.layout.sized
        note = self.view.value("note")
        self._begin()
        edge = sized(28, 18)
        left, width = RING_SPACE + edge, self.width - 2 * edge
        line = marked(launch_parts.marked(self.options), width, sized(18, 16))
        rows = [(part, self._part_height(part, width)) for part in self.parts]
        above = sized(24, 14)
        high = above + line["height"] + sized(8, 4) + sum(height for _part, height in rows) + 2 * max(len(rows) - 1, 0)
        self._put("box", high, lambda: {"color": COLOR_ELEVATION_1, "radius": 6}, x=RING_SPACE, y=RING_SPACE, width=self.width, key="panel")
        self._put("marked", line["height"], lambda: line, x=left, y=RING_SPACE + above, width=width, key="options")
        y = RING_SPACE + above + line["height"] + sized(8, 4)
        for index, (part, height) in enumerate(rows):
            if index:
                self._put("box", 2, lambda: {"color": COLOR_BORDER_2, "radius": 0}, x=left, y=y, width=width)
                y += 2
            self._put_part(part, left, y, width, height)
            y += height
        self._next = RING_SPACE + high
        self._put_text(HOW_TO_CHANGE, size=sized(16, 15), above=sized(20, 12), x=left, width=width, least=ONE_LINE)
        self._end()
        self.say(note)

    def _columns(self, width: int) -> Tuple[int, int, int]:
        """The part, what it does, and who set it."""
        first, last = round(width * 0.32), self.layout.sized(180, 160)
        return first, width - first - last, last

    def _texts(self, part: Part, width: int) -> List[_Text]:
        """What the part does."""
        sized, room = self.layout.sized, self._columns(width)[1] - 24
        looks = ((part.means, Font(sized(16, 15)), COLOR_TEXT_PRIMARY), (part.below, Font(sized(15, 14)), COLOR_TEXT_SECONDARY))
        return [_Text(wrapped(font, text, room), font, color) for text, font, color in looks if text]

    def _name(self, part: Part, width: int) -> _Text:
        font = Font(self.layout.sized(17, 15), bold=True)
        return _Text(wrapped(font, part.text, self._columns(width)[0] - 24), font, COLOR_TEXT_PRIMARY)

    def _part_height(self, part: Part, width: int) -> int:
        high = max(self._name(part, width).height, sum(text.height for text in self._texts(part, width)))
        return max(self.layout.sized(72, 52), high + 12)

    def _put_part(self, part: Part, left: int, top: int, width: int, height: int) -> None:
        first, middle, _last = self._columns(width)
        name, texts = self._name(part, width), self._texts(part, width)
        self._put_lines(name, left, top + (height - name.height) // 2, first)
        y = top + (height - sum(text.height for text in texts)) // 2
        for text in texts:
            self._put_lines(text, left + first, y, middle)
            y += text.height
        small, whose = Font(self.layout.sized(15, 14)), _WHOSE[part.ours]
        x, y = left + width - text_width(small, whose), top + (height - line_height(small)) // 2
        if whose:
            self._put_text(whose, size=small.size, color=COLOR_TEXT_SECONDARY, x=x, y=y, width=width)
        if part.ours:
            self._put("box", 16, lambda: {"color": COLOR_PRIMARY, "radius": 3}, x=x - 24, y=top + (height - 16) // 2, width=16)

    def _put_lines(self, text: _Text, x: int, y: int, width: int) -> None:
        inside = (text.height - len(text.lines) * line_height(text.font)) // 2
        self._put_text("\n".join(text.lines), size=text.font.size, color=text.color, bold=text.font.bold, x=x, y=y + inside, width=width)

    def copy(self) -> None:
        QGuiApplication.clipboard().setText(self.options)
        self.say("Copied")

    def go_back(self) -> None:
        self.close()

    def _hints(self) -> List[Hint]:
        return self._common_hints("Back")
