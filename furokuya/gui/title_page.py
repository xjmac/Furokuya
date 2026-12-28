"""The page that asks which title a game gets: one of the names VNDB has for the novel, or one the user types."""

import functools
import logging
from typing import Any, Callable, Optional, Sequence


from ..novel_search import Novel
from ..titles import Name
from .column_page import ITEMS, Item, OverlayPage, Work
from .page_parts import OUTLINE, StripButton
from .parts import Hint
from .picker_parts import RING_SPACE, Field, Row
from .scroll_focus import FittedScrollFrame
from .theme import STRIP_NOTICE
from .touch import open_keyboard_on_tap

logger = logging.getLogger(__name__)

QUESTION = "Which title do you want?"


def ask_vndb(scanner: Any, vn_id: str) -> Optional[Novel]:
    """For a thread: the novel with all its names, or None when VNDB does not answer."""
    try:
        return next(iter(scanner.novels_with([vn_id])), None)
    except Exception:  # there are other names to pick from
        logger.warning("Could not ask VNDB for the names of %s", vn_id, exc_info=True)
        return None


class TitlePage(OverlayPage):
    """Answers with the title. The focus begins on ``title``, and leaving the page changes nothing.

    ``ask`` runs in a thread and may bring more names than the ones that are there already.
    """

    def __init__(
        self, app: Any, title: str, names: Sequence[Name], on_pick: Callable[[str], None], *, host: Any = None,
        ask: Optional[Callable[[], Optional[Novel]]] = None,
    ):
        super().__init__(app, host, QUESTION)
        self.text, self.names, self.on_pick = title, list(names), on_pick
        self.entry: Any = None
        self._build()
        self._draw()
        self._take_input()
        self._focus_title(title)
        if ask is not None:
            def work(mine: Work) -> None:
                mine.results.put(ask())

            self._start(work, self._take)

    def _focus_title(self, title: str) -> None:
        self._focus(ITEMS, next((at for at, name in enumerate(self.names, 1) if name.text == title), 0))

    def _take(self, novel: Optional[Novel]) -> bool:
        focused = self.focused()
        if novel is not None and not self._typing():
            self.names = list(novel.names)
            zone, index = self.zone, self.focus_index
            self._draw()
            if zone == ITEMS and focused is not None and focused.name in [item.name for item in self.items]:
                index = [item.name for item in self.items].index(focused.name)
            self._focus(zone, index)
        return False

    def _build(self) -> None:
        self._read()
        self._lay_out_wide()
        self._add_bar()
        self._show_strip(
            STRIP_NOTICE, QUESTION, ("Pick one, or type your own.",),
            StripButton("cancel", "Cancel", self.close, OUTLINE), StripButton("use", "Use what I typed", self.use_typed),
        )

    def _draw(self) -> None:
        self._read()
        for child in self._side.winfo_children():
            child.destroy()
        sized = self.layout.sized
        self.entry = Field(
            self._side, self.text, width=self.width, height=sized(64, 54), size=sized(24, 20), hint="The title of the game"
        )
        self.entry.grid(row=0, column=0, sticky="w", padx=RING_SPACE, pady=(RING_SPACE, sized(12, 6)))
        open_keyboard_on_tap(self.entry, lambda: self._focus(ITEMS, 0))
        self.list = FittedScrollFrame(self._side)
        self.list.grid(row=1, column=0, sticky="nsew")
        self.items = [Item("title", lambda: self._type_into(self.entry), "Type", widget=self.entry)]
        for name in self.names:
            press = functools.partial(self.choose, name.text)
            row = Row(
                self.list, "check" if name.text == self.text.strip() else "cover", name.text, width=self.width, height=sized(68, 58),
                size=sized(20, 18), note=name.kind, press=press, canvas=self.list._parent_canvas,
            )
            row.pack(anchor="w")
            self.items.append(Item(name.text, press, "This one", widget=row))
        self._stretch()

    def _read(self) -> None:
        if self.entry is not None and self.entry.winfo_exists():
            self.text = self.entry.get()

    def _fields(self) -> Sequence[Any]:
        return (self.entry,) if self.entry is not None else ()

    def use_typed(self) -> None:
        self._read()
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

    def _hints(self) -> list[Hint]:
        return self._common_hints("Cancel")
