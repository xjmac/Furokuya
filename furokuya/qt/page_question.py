"""What the page of a game asks in its strip, instead of in a dialog over the window."""

from __future__ import annotations

from typing import Any, Callable, List, NamedTuple, Optional, Sequence, Tuple

from .focus import in_rows
from .page_layout import PageLayout
from .patch_run import Counted
from .theme import STRIP_NOTICE

DARK, LIGHT, OUTLINE, DANGER, PLAIN, BARE = "strip", "selected", "outline", "danger", "plain", "canvas"  # looks of a button

Hint = Tuple[str, str]


class Button(NamedTuple):
    name: str  # tells it apart when the page shows something else
    text: str
    press: Callable[[], Any]
    look: str = PLAIN
    enabled: bool = True


class PageQuestion:
    """It is answered once, with None when it is cancelled."""

    colors = STRIP_NOTICE
    pose = ""  # of Furoko, in the picture
    run: Optional[Counted] = None  # goes on while this is shown
    fades = True  # the rest of the page steps back

    def __init__(
        self, word: str, lines: Sequence[str], buttons: Sequence[Button], focused: str, answer: Callable[[Any], None],
        covers: Sequence[Tuple[str, str, str]] = (),
    ) -> None:
        self.word, self.lines, self.buttons, self.answer = word, tuple(lines), tuple(buttons), answer
        self.covers = tuple(covers)  # (name, app id or "" for none of them, note)
        self.focused = focused

    def cover_names(self) -> List[str]:
        return [f"cover {value}" for _name, value, _note in self.covers]

    def rows(self, _layout: PageLayout, cover_columns: int) -> List[List[str]]:
        """The names of the answers, as they stand on the page."""
        return [[button.name for button in self.buttons], *(list(row) for row in in_rows(self.cover_names(), cover_columns))]

    def hints(self, name: str, text: str) -> List[Hint]:
        return [("A", "Choose" if name in self.cover_names() else text), ("B", "Cancel")]
