"""The page that asks which visual novel a game is: a search on VNDB, by name or id."""

import functools
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, List, Optional, Sequence, Tuple

import customtkinter as ctk
from PIL import Image, ImageOps

from ..cover_art_manager import DOWNLOAD_POOL_SIZE
from ..novel_search import Novel
from ..pictures import open_picture
from .column_page import ITEMS, STRIP, Item, OverlayPage, Work
from .furoko import titled_cover
from .page_parts import OUTLINE, StripButton
from .parts import Hint
from .picker_parts import RING_SPACE, Field, Row
from .scroll_focus import FittedScrollFrame
from .theme import COLOR_ELEVATION_1, COLOR_TEXT_SECONDARY, STRIP_NOTICE
from .touch import open_keyboard_on_tap

logger = logging.getLogger(__name__)

_COVER = (300, 450)
_SMALL_COVER = (232, 348)
_THUMB = (52, 78)
_SMALL_THUMB = (44, 66)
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


class NovelPage(OverlayPage):
    """Answers with the novel that was chosen. Leaving the page changes nothing."""

    def __init__(self, app: Any, name: str, on_pick: Callable[[Novel], None], *, host: Any = None):
        super().__init__(app, host, "Which visual novel is it?")
        self.on_pick = on_pick
        self.text = name.strip()
        self.entry: Any = None
        self.found: List[Novel] = []
        self.message = ""
        self._covers: dict[int, Image.Image] = {}  # by the number of the novel in ``found``
        self._shown: Any = None  # what the large cover shows
        self._build()
        self._draw()
        self._take_input()
        self._focus(ITEMS, 0)
        self.search()

    # -- the parts of the page

    def _build(self) -> None:
        self._read_name()
        self._lay_out(column=(_COVER[0], _SMALL_COVER[0]))
        self._add_bar()
        self._show_strip(
            STRIP_NOTICE, "Which visual novel is it?", ("Furokuya takes the cover and the details from VNDB.",),
            StripButton("cancel", "Cancel", self.close, OUTLINE),
        )
        size = _SMALL_COVER if self.layout.compact else _COVER
        self._cover_size = size
        self.cover = ctk.CTkLabel(self._left, text="", width=size[0], height=size[1], fg_color=COLOR_ELEVATION_1)
        self.cover.pack(padx=RING_SPACE, pady=RING_SPACE)
        self._shown = None

    def _draw(self) -> None:
        sized = self.layout.sized
        for child in self._side.winfo_children():
            child.destroy()
        self.entry = Field(
            self._side, self.text, width=self.width, height=sized(64, 54), size=sized(24, 20), hint="Name, or number on VNDB"
        )
        self.entry.grid(row=0, column=0, sticky="w", padx=RING_SPACE, pady=(RING_SPACE, sized(12, 6)))
        self.entry.bind("<KeyRelease>", lambda _event: self._typed(), add="+")
        open_keyboard_on_tap(self.entry, lambda: self._focus(ITEMS, 0))
        self.list = FittedScrollFrame(self._side)
        self.list.grid(row=1, column=0, sticky="nsew")
        self._draw_found()

    def _draw_found(self) -> None:
        for child in self.list.winfo_children():
            child.destroy()
        self.items = [Item("name", lambda: self._type_into(self.entry), "Type", widget=self.entry)]
        sized = self.layout.sized
        if self.message:
            ctk.CTkLabel(
                self.list, text=self.message, font=ctk.CTkFont(size=sized(17, 16)), text_color=COLOR_TEXT_SECONDARY,
                wraplength=self.width - 2 * RING_SPACE, justify="left",
            ).pack(anchor="w", padx=RING_SPACE, pady=8)
        for novel in self.found:
            press = functools.partial(self.choose, novel)
            rating = novel.record["rating"]
            row = Row(
                self.list, "cover", novel.record["vn_title"], width=self.width, height=sized(94, 80), size=sized(20, 18),
                below=novel.about_for(self.text) or novel.record["vn_id"], note=f"{rating:.1f}" if rating else "", press=press,
                canvas=self.list._parent_canvas, sign=self._thumb()[0],
            )
            row.pack(anchor="w")
            self.items.append(Item(novel.record["vn_id"], press, "This one", widget=row))
        for number in self._covers:
            self._show_small(number)
        self._stretch()

    def _thumb(self) -> Tuple[int, int]:
        return _SMALL_THUMB if self.layout.compact else _THUMB

    def _fit_to(self, picture: Image.Image, size: Tuple[int, int]) -> Image.Image:
        scale = self.scrim._get_widget_scaling()
        return ImageOps.fit(picture, (round(size[0] * scale), round(size[1] * scale)), Image.Resampling.BICUBIC)

    def _show_small(self, number: int) -> None:
        size = self._thumb()
        self.items[number + 1].widget.show(self._fit_to(self._covers[number], size), size)

    def _show_large(self) -> None:
        """The cover of the novel that has the focus. The first one while the focus is elsewhere."""
        number = self.focus_index - 1 if self.zone == ITEMS and self.focus_index else 0
        picture = self._covers.get(number)
        title = self.found[number].record["vn_title"] if number < len(self.found) else ""
        now = (title, picture is not None)
        if now == self._shown:
            return
        self._shown, size = now, self._cover_size
        if picture is not None:
            shown = self._fit_to(picture, size)
        else:
            scale = self.scrim._get_widget_scaling()
            shown = titled_cover(title, (round(size[0] * scale), round(size[1] * scale)))
        self.cover.configure(image=ctk.CTkImage(light_image=shown, dark_image=shown, size=size))

    def paint(self) -> None:
        super().paint()
        self._show_large()

    # -- the search

    def _read_name(self) -> str:
        if self.entry is not None and self.entry.winfo_exists():
            self.text = self.entry.get().strip()
        return self.text

    def _fields(self) -> Sequence[Any]:
        return (self.entry,) if self.entry is not None else ()

    def _typed(self) -> None:
        before = self.text
        if self._read_name() != before:
            self._later("typed", _TYPED_MS, self.search)

    def search(self) -> None:
        """Ask VNDB for the name that is in the field."""
        self._stop_work()
        text = self._read_name()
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
                number, picture = value
                self._covers[number] = picture
                self._show_small(number)
                self._show_large()
            return kind != "end"

        self._start(functools.partial(_search, scanner, self.app.cover_manager, text), show)

    def _set_found(self, found: List[Novel], message: str) -> None:
        self.found, self.message, self._covers = found, message, {}
        self._draw_found()
        if self.zone == ITEMS:
            # To the best answer, unless the user is typing: then the next letter may bring others.
            self._focus(ITEMS, 1 if found and not self._typing() else 0)
        else:
            self._focus(STRIP)

    def choose(self, novel: Novel) -> None:
        if not self.closed:
            self.close()
            self.on_pick(novel)

    # -- moving

    def go_back(self) -> None:
        self.close()

    def _hints(self) -> List[Hint]:
        return self._common_hints("Cancel")
