"""The page that asks which title a game gets: one of the names VNDB has for the novel, or one the user types."""

from __future__ import annotations

import functools
import logging
from typing import Any, Callable, List, Optional, Sequence, Tuple

from ..novel_search import Novel
from ..titles import Name
from .column_page import ITEMS, OUTLINE, ColumnPage, Hint, Item, StripButton, Work
from .page_look import RING_SPACE, row
from .theme import STRIP_NOTICE

logger = logging.getLogger(__name__)

QUESTION = "Which title do you want?"
_FIELD = "title"


def ask_vndb(scanner: Any, vn_id: str) -> Optional[Novel]:
    """For a thread: the novel with all its names, or None when VNDB does not answer."""
    try:
        return next(iter(scanner.novels_with([vn_id])), None)
    except Exception:  # there are other names to pick from
        logger.warning("Could not ask VNDB for the names of %s", vn_id, exc_info=True)
        return None


class TitlePage(ColumnPage):
    """Answers with the title. The focus begins on ``title``, and leaving the page changes nothing.

    ``ask`` runs in a thread and may bring more names than the ones that are there already.
    """

    def __init__(
        self, app: Any, title: str, names: Sequence[Name], on_pick: Callable[[str], None], *,
        ask: Optional[Callable[[], Optional[Novel]]] = None,
    ) -> None:
        super().__init__(app, QUESTION)
        self.text, self.names, self.on_pick = title, list(names), on_pick
        self.open()
        self._focus(ITEMS, next((at for at, name in enumerate(self.names, 1) if name.text == title), 0), glide=False)
        if ask is not None:
            def work(mine: Work) -> None:
                mine.results.put(ask())

            self._start(work, self._take)

    def _take(self, novel: Optional[Novel]) -> bool:
        if novel is not None and not self.typing:
            focused = self.focused()
            self.names = list(novel.names)
            zone, index = self.zone, self.focus_index
            self._draw()
            if zone == ITEMS and focused is not None:
                index = next((at for at, item in enumerate(self.items) if item.name == focused.name), index)
            self._focus(zone, index)
        return False

    def _build(self) -> None:
        self._show_strip(
            STRIP_NOTICE, QUESTION, ("Pick one, or type your own.",),
            StripButton("cancel", "Cancel", self.close, OUTLINE), StripButton("use", "Use what I typed", self.use_typed),
        )

    def _lay_out(self, column: Tuple[int, int] = (0, 0)) -> None:
        super()._lay_out(column)

    def _draw(self) -> None:
        sized = self.layout.sized
        self._begin()
        draw_field(self, _FIELD, "The title of the game")
        self.items.append(Item(_FIELD, _FIELD, lambda: self._type_or_stop(_FIELD), "Type"))
        for name in self.names:
            symbol = "check" if name.text == self.text.strip() else "cover"
            key = self._put("row", sized(68, 58) + 2 * RING_SPACE, functools.partial(
                row, symbol, name.text, note=name.kind, width=self.width, size=sized(20, 18),
            ), key=f"name {name.text}")
            self.items.append(Item(key, name.text, functools.partial(self.choose, name.text), "This one"))
        self._end()

    def field_text(self, _key: str) -> str:
        return self.text

    def typed(self, _key: str, text: str) -> None:
        self.text = text

    def use_typed(self) -> None:
        if self.text.strip():
            self.choose(self.text.strip())
        else:
            self._focus(ITEMS, 0)

    def choose(self, title: str) -> None:
        if not self.closed:
            self.close()
            self.on_pick(title)

    def go_back(self) -> None:
        self.close()

    def _hints(self) -> List[Hint]:
        return self._common_hints("Cancel")


def draw_field(page: ColumnPage, key: str, hint: str) -> None:
    """A large line to type in that stays above the list."""
    sized = page.layout.sized
    height = sized(64, 54) + 2 * RING_SPACE
    page._put_above("field", height, lambda: {"hint": hint, "size": sized(24, 20), "secret": False, "can": True}, key=key)
    page._end_above(height - RING_SPACE + sized(12, 6))
