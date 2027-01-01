"""The page that asks which visual novel a game is: a search on VNDB, by name or id."""

from __future__ import annotations

import functools
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional, Tuple

from PIL import Image

from ..cover_art_manager import DOWNLOAD_POOL_SIZE
from ..novel_search import Novel
from ..pictures import open_picture
from .column_page import ITEMS, OUTLINE, STRIP, Hint, Item, StripButton, Work
from .cover_page import CoverPage
from .page_look import RING_SPACE, row
from .theme import COLOR_TEXT_SECONDARY, STRIP_NOTICE
from .title_page import draw_field

logger = logging.getLogger(__name__)

_FIELD = "name"
_TYPED_MS = 600  # after the last letter VNDB is asked

LOOKING = "Asking VNDB…"
NO_ANSWER = "VNDB did not answer. Check the connection, then change the name to try again."
NOTHING = "VNDB knows no visual novel by this name. Try a shorter one, the original title, or the number of its page, such as v97."
NO_NAME = "Type the name of the visual novel, or the number of its page on VNDB, such as v97."


def _search(scanner: Any, covers: Any, text: str, work: Work) -> None:
    """For a thread: ``("found", novels or None)``, then ``("cover", (number, picture))`` for each, and ``("end", None)``."""
    try:
        found: Optional[List[Novel]] = scanner.search_novels(text)
    except Exception:
        logger.warning("The search on VNDB failed", exc_info=True)
        found = None
    work.results.put(("found", found))

    def load(novel: Novel) -> Optional[Image.Image]:
        if work.stop.is_set():
            return None
        try:
            data = covers.small_vndb_cover(novel.image)
            return open_picture(data).convert("RGB") if data else None
        except Exception:
            logger.warning("Could not load the cover of %s", novel.record["vn_id"], exc_info=True)
            return None

    if found:
        with ThreadPoolExecutor(max_workers=DOWNLOAD_POOL_SIZE) as pool:
            for number, picture in enumerate(pool.map(load, found)):
                if picture is not None and not work.stop.is_set():
                    work.results.put(("cover", (number, picture)))
    work.results.put(("end", None))


class NovelPage(CoverPage):
    """Answers with the novel that was chosen. Leaving the page changes nothing."""

    def __init__(self, app: Any, name: str, on_pick: Callable[[Novel], None]) -> None:
        super().__init__(app, "Which visual novel is it?")
        self.on_pick = on_pick
        self.text = self._first = name.strip()
        self.found: List[Novel] = []
        self.message = ""
        self._covers: Dict[int, Image.Image] = {}  # by the number of the novel in ``found``
        self.open()
        self._focus(ITEMS, 0)
        self.search()

    # -- the parts of the page

    def _build(self) -> None:
        self._show_strip(
            STRIP_NOTICE, "Which visual novel is it?", ("Furokuya takes the cover and the details from VNDB.",),
            StripButton("cancel", "Cancel", self.close, OUTLINE),
        )

    def _draw(self) -> None:
        sized = self.layout.sized
        self._begin()
        draw_field(self, _FIELD, "Name, or number on VNDB")
        self.items.append(Item(_FIELD, _FIELD, lambda: self._type_or_stop(_FIELD), "Type"))
        if self.message:
            self._put_text(
                self.message, size=sized(17, 16), color=COLOR_TEXT_SECONDARY, above=8, below=8, width=self.width - 2 * RING_SPACE,
            )
        for number, novel in enumerate(self.found):
            key = self._put(
                "row", sized(94, 80) + 2 * RING_SPACE, functools.partial(self._row_of, number, novel), key=f"novel {number}",
            )
            self.items.append(Item(key, novel.record["vn_id"], functools.partial(self.choose, novel), "This one"))
        self._end()

    def _row_of(self, number: int, novel: Novel) -> Dict[str, Any]:
        rating, thumb = novel.record["rating"], self._thumb()
        return row(
            "cover", novel.record["vn_title"], width=self.width, size=self.layout.sized(20, 18),
            below=novel.about_for(self.text) or novel.record["vn_id"], note=f"{rating:.1f}" if rating else "", sign=thumb[0],
            picture=self._small(str(number), self._covers.get(number)), picture_size=thumb,
        )

    def _show_focused(self) -> None:
        """The cover of the novel that has the focus. The first one while the focus is elsewhere."""
        number = self.focus_index - 1 if self.zone == ITEMS and self.focus_index else 0
        title = self.found[number].record["vn_title"] if number < len(self.found) else ""
        self._show_large(self._covers.get(number), title)

    def paint(self) -> None:
        super().paint()
        self._show_focused()

    # -- the search

    def field_text(self, _key: str) -> str:
        return self.text

    def typed(self, _key: str, text: str) -> None:
        before, self.text = self.text.strip(), text
        if text.strip() != before:
            self._later("typed", _TYPED_MS, self.search)

    def search(self) -> None:
        """Ask VNDB for the name that is in the field."""
        self._stop_work()
        self._forget("typed")
        text = self.text.strip()
        self._set_found([], LOOKING if text else NO_NAME)
        if not text:
            return
        scanner = self.app.vndb_scanner
        scanner.clear_offline()  # the user asks now

        def show(result: Tuple[str, Any]) -> bool:
            kind, value = result
            if kind == "found":
                self._set_found(value or [], NO_ANSWER if value is None else "" if value else NOTHING)
            elif kind == "cover":
                self._covers[value[0]] = value[1]
                self.view.refresh()
                self._show_focused()
            return kind != "end"

        self._start(functools.partial(_search, scanner, self.app.cover_manager, text), show)

    def _set_found(self, found: List[Novel], message: str) -> None:
        self.found, self.message, self._covers = found, message, {}
        self.view.scroll_y = 0.0
        self._draw()
        if self.zone == ITEMS:
            # To the best answer, unless the user is typing: then the next letter may bring others.
            self._focus(ITEMS, 1 if found and not self.typing else 0)
        else:
            self._focus(STRIP)

    def choose(self, novel: Novel) -> None:
        if not self.closed:
            typed = self.text.strip()
            self.close()
            self.on_pick(novel._replace(asked=typed if typed != self._first else ""))

    # -- moving

    def go_back(self) -> None:
        self.close()

    def _hints(self) -> List[Hint]:
        return self._common_hints("Cancel")
