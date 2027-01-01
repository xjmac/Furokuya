"""The artwork browser: the pictures Steam shows for a game, chosen from Steam, VNDB, SteamGridDB or a file."""

from __future__ import annotations

import functools
import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from PIL import Image

from ..controller_manager import ACTION_SEARCH
from ..steamgriddb_client import Problem
from . import closing, connection_question, jobs
from .artwork_jobs import BIGGER, IMAGE_PATTERNS, KINDS, Kind, Picks, Search, download, from_file, load_frames, source_of
from .column_page import ITEMS, OUTLINE, ColumnEntry, ColumnPage, Hint, Item, StripButton
from .file_picker import new_picture, pick_path
from .focus import in_rows
from .look import Font, line_height
from .outcomes import tell
from .page_look import PLACE, PLAIN, RING_SPACE, button_width, picture, picture_height, row, toggle
from .theme import COLOR_TEXT_SECONDARY, STRIP_NOTICE, STRIP_PATCHED, STRIP_PROBLEM

logger = logging.getLogger(__name__)


@dataclass
class Found:
    """The pictures of one kind. Kept while the browser is open, so going back to a kind costs no network."""

    pictures: List[Tuple[Dict[str, Any], Image.Image]] = field(default_factory=list)
    problem: Optional[Problem] = None  # why SteamGridDB did not answer
    whole: bool = False  # the search has ended


class ArtworkPage(ColumnPage):
    """A press on a picture puts it in place at once. The page can be closed while that runs."""

    is_page = True
    changes = "Change type"
    head = 0

    def __init__(self, app: Any, app_id: str, game: Mapping[str, Any]) -> None:
        super().__init__(app, "Artwork")
        self.app_id, self.name = str(app_id), str(game.get("name") or "")
        self._vndb = game.get("vndb")
        # Steam shows its own icon for a game from Steam, whatever is in the folder for artwork.
        self._kinds = [kind for kind in KINDS if kind.key != "icon" or game.get("is_non_steam") is not False]
        self.kind = KINDS[0]
        config = app.config_manager.config
        self.nsfw = bool(config.get("steamgriddb_nsfw", True))
        self.animated = bool(config.get("steamgriddb_animated", True))
        self.found = Found()
        self._known: Dict[Tuple[str, bool, bool], Found] = {}
        self.in_use: Dict[str, str] = {}  # kind -> the picture chosen here
        self._note: Optional[Tuple[Tuple[str, str], str, str]] = None  # about the last choice: colours, word, text
        self._to_first = True  # the focus goes to the first picture when it comes
        self._columns = 1
        self._mark = f"art{id(self)} "  # the names of its pictures begin like this
        self._addresses: Dict[int, str] = {}  # of the pictures that were in sight
        self._moving = ""  # the address of the moving picture that has the focus
        self._frames: List[Tuple[Any, int]] = []
        self.open()
        self._focus(ITEMS)
        self._later("search", 10, self.search)  # once the page is drawn

    # -- the parts of the page

    def _build(self) -> None:
        self._list_kinds()
        self._show_state()

    def _list_kinds(self) -> None:
        sized = self.layout.sized
        width, size = sized(272, 208), sized(17, 16)
        more = [ColumnEntry(
            Item("file", "From a file", self.from_file, "From a file"), "row", sized(50, 46), sized(12, 4),
            row("folder", "From a file", width=width, size=size, look=PLAIN),
        )]
        for name, attribute in (("Adult", "nsfw"), ("Animated", "animated")):
            more.append(ColumnEntry(
                Item(attribute, name, functools.partial(self._switch, attribute), "Turn on or off"), "toggle", sized(48, 44), 0,
                toggle(name, getattr(self, attribute), width=width, size=sized(16, 15), look=PLACE),
            ))
        self._fill_column(
            [(kind.icon, kind.name, functools.partial(self.open_kind, kind)) for kind in self._kinds], self._chosen(), "Show", more,
        )

    def _chosen(self) -> int:
        return self._kinds.index(self.kind)

    def _tabs(self) -> int:
        return len(self._kinds)

    def _show_state(self) -> None:
        """On the strip: what was chosen last, or else what there is to choose from."""
        done = StripButton("done", "Done", self.close, OUTLINE)
        if self._note is not None:
            colors, word, text = self._note
            self._show_strip(colors, word, (text, self.name), done)
            return
        article = "an" if self.kind.what[0] in "aeiou" else "a"
        self._show_strip(
            STRIP_NOTICE if self.found.problem else STRIP_PATCHED, f"Choose {article} {self.kind.what}",
            (self.name, self._count_text()), done,
        )

    def _count_text(self) -> str:
        found, what = self.found, self.kind.what
        count = len(found.pictures)
        if found.problem is not None:
            return found.problem.text + (" These are from Steam and VNDB." if count else "")
        if not found.whole:
            return f"Looking for {what}s…"
        sources = dict.fromkeys(source_of(asset) for asset, _picture in found.pictures)
        *first, last = sources or [""]
        places = f"{', '.join(first)} and {last}" if first else last
        return f"{count} {what}{'' if count == 1 else 's'} from {places}" if count else f"No {what}s found"

    def _draw(self, top: bool = False) -> None:
        """All pictures there are so far. ``top``: the list begins anew."""
        self._begin()
        gap = self.layout.sized(20, 14)
        self._columns = max(1, round((self.width + gap) / (self.kind.width + gap)))
        size, in_use = self._card_size(), self.in_use.get(self.kind.key)
        high = picture_height(size[1])
        for index, (asset, _picture) in enumerate(self.found.pictures):
            line, column = divmod(index, self._columns)
            source = source_of(asset)
            by = f"by {asset.get('author')}" if source == "SteamGridDB" else source
            name = f"{by}, moving" if asset.get("is_animated") else by
            key = self._put(
                "picture", high, functools.partial(self._card, index, name, size, "In use" if in_use == asset["url"] else ""),
                key=f"picture {index}", x=column * (size[0] + gap), y=line * (high + 6), width=size[0] + 2 * RING_SPACE,
            )
            self.items.append(Item(key, asset["url"], functools.partial(self.use, asset["url"]), "Use this one"))
        if self.found.whole and not self.items:
            self._say_none()
        self._end(0 if top else None, moving=not top)

    def _card_size(self) -> Tuple[int, int]:
        width = (self.width - (self._columns - 1) * self.layout.sized(20, 14)) // self._columns
        return width, width * self.kind.shape[1] // self.kind.shape[0]

    def _pixels(self, size: Tuple[float, float]) -> Tuple[int, int]:
        """As many as the screen has for this size."""
        window = self.app._window
        scale = float(window.devicePixelRatio()) if window is not None else 1.0
        return round(size[0] * scale), round(size[1] * scale)

    def _card(self, index: int, name: str, size: Tuple[int, int], mark: str) -> Dict[str, Any]:
        """Qt gets a picture only when its card comes near the part of the list that is in sight."""
        if index not in self._addresses:
            self._addresses[index] = self._address(f"{index}", self.found.pictures[index][1])
        return picture(name, size, self._addresses[index], mark=mark)

    def _address(self, name: str, image: Any) -> str:
        return f"image://picture/{self.app.pictures.put(self._mark + name, image)}"

    def _say_none(self) -> None:
        """Nothing was found: say so, and what else there is."""
        sized, client, what = self.layout.sized, self.app.steamgriddb_client, self.kind.what
        text = "You can use a picture of your own."
        buttons: List[Tuple[str, Callable[[], Any]]] = [("From a file", self.from_file)]
        if self.found.problem is not None or not client.has_api_key():
            buttons.insert(0, ("Open Settings", self._open_settings))
        if not client.has_api_key():
            text = f"With a free key from SteamGridDB there are many more to choose from. {text}"
        big, room = Font(sized(24, 20), bold=True), sized(50, 46)
        self._put_text(f"No {what}s found", size=big.size, bold=True, y=RING_SPACE + (room - line_height(big)) // 2)
        self._next = RING_SPACE + room
        self._put_text(text, size=sized(16, 15), color=COLOR_TEXT_SECONDARY, below=sized(14, 8), width=min(self.width, 660))
        left, top = 0, self._next
        for name, press in buttons:
            size = sized(17, 16)
            self._put_button(name, press, height=sized(56, 50), size=size, main=not self.items, x=left, y=top)
            left += button_width(name, size) + 4
        self._columns = len(buttons)

    def _open_settings(self) -> None:
        self.close()
        self.app._open_settings("artwork")

    # -- looking for pictures

    def open_kind(self, kind: Kind) -> None:
        if kind is self.kind:
            self._focus(ITEMS)
            return
        self.kind, self._note = kind, None
        self._list_kinds()
        self._to_first = True
        self.search()

    def _switch(self, attribute: str) -> None:
        setattr(self, attribute, not getattr(self, attribute))
        self._note, self._to_first = None, False
        self._list_kinds()
        self.search()

    def search(self) -> None:
        """Show this kind of picture, from the network only when it was not shown before."""
        self._forget("search")
        self._stop_work()
        self._stop_moving()
        key = (self.kind.key, self.nsfw, self.animated)
        known = self._known.get(key)
        self.found = known or Found()
        self._addresses = {}
        self.app.pictures.forget(self._mark)
        zone, index = self.zone, self.focus_index
        self._draw(top=True)
        self._show_state()
        self._focus(ITEMS if self._to_first else zone, None if self._to_first else index)
        if known is not None:
            return
        found, (width, height) = self.found, self.kind.size
        search = Search(
            self.app.steamgriddb_client, self.app.cover_manager, self.app_id, self.name, self._vndb, self.kind, self.nsfw,
            self.animated, self._pixels((width * BIGGER, height * BIGGER)),
        )

        def show(result: Tuple[str, Any]) -> bool:
            what, content = result
            if what == "picture":
                found.pictures.append(content)
                return True
            found.problem, found.whole = content, True
            if found.pictures and content is None:
                self._known[key] = found
            return False

        self._start(search.run, show)

    def _results_taken(self) -> None:
        """Once for all the pictures that came together. They come in below those that are there."""
        first = self._to_first and bool(self.found.pictures or self.found.whole)
        self._draw()
        if self.found.whole:
            self._show_state()
        self._focus(ITEMS if first else self.zone, 0 if first else self.focus_index, show=first)
        if first:
            self._to_first = False

    # -- the picture that moves

    def paint(self) -> None:
        super().paint()
        self._move_picture()

    def _move_picture(self) -> None:
        """Only the picture that has the focus moves."""
        index = self.focus_index if self.zone == ITEMS and self.focus_index < len(self.found.pictures) else -1
        asset = self.found.pictures[index][0] if index >= 0 else {}
        url = str(asset.get("url")) if asset.get("is_animated") and self.animated else ""
        if self._moving == url:
            return
        self._stop_moving()
        if not url:
            return
        self._moving = url
        key, size = self.items[index].key, self._pixels(self._card_size())

        def step(number: int = 0) -> None:
            frame, wait = self._frames[number]
            self.view.show_moving(key, self._address("moving", frame))
            self._later("moving", wait, functools.partial(step, (number + 1) % len(self._frames)))

        def show(frames: List[Tuple[Any, int]]) -> bool:
            self._frames = frames
            if frames:  # else it does not move, or could not be loaded
                step()
            return False

        self._start(functools.partial(load_frames, self.app.steamgriddb_client, url, size), show, "frames")

    def _stop_moving(self) -> None:
        self._moving, self._frames = "", []
        self._stop_work("frames")
        self._forget("moving")
        self.view.show_moving("", "")

    # -- choosing one

    def tell_state(self, colors: Tuple[str, str], word: str, text: str) -> None:
        self._note = (colors, word, text)
        self._show_state()
        self.paint()

    def _applied(self, kind: Kind, url: str, where: str) -> None:
        self._refresh_covers()
        self.in_use[kind.key] = url
        show = None
        if self.alive():
            show = functools.partial(self.tell_state, STRIP_PATCHED, f"{kind.name} changed", f"The new {kind.what} is {where}")
            if kind is self.kind:
                self._redraw()
        tell(self.app, show, "", f"The new {kind.what} of {self.name} is {where}", worked=True)

    def _failed(self, kind: Kind, reason: str, error: bool) -> None:
        """Say why a picture did not reach Steam. Furokuya may still have saved it for its own pages.

        After an ``error`` what the cover manager knows is about an older picture.
        """
        problem = "" if error else self.app.cover_manager.asset_problem(self.app_id, kind.key)
        if problem:
            self._refresh_covers()
        closing.keep_open(self.app)
        text = problem or reason
        show = functools.partial(self.tell_state, STRIP_PROBLEM, "That did not work", text) if self.alive() else None
        tell(self.app, show, f"Artwork for {self.name}", text, worked=False)

    def _refresh_covers(self) -> None:
        """In the library, behind it, and on the page of the game."""
        self.app.library.note_cover(self.app_id)
        self.app.follow_stage(self.app_id)

    def _pick(self, kind: Kind, start: Callable[[Callable[[], None]], None]) -> None:
        """Apply a picture when its turn comes. ``start`` calls what it is given, on the main thread, when it is over."""
        if jobs.closing(self.app):
            self.tell_state(STRIP_NOTICE, "Furokuya is closing", jobs.CLOSING_MESSAGE)
            return
        picks = Picks.of(self.app)
        done = closing.start_side_job(self.app, f"Applying a {kind.what} for {self.name}…")

        def over() -> None:
            picks.finished()
            done()

        if not picks.add((self.app_id, kind.key), lambda: start(over), done):
            self.tell_state(STRIP_NOTICE, "One moment", f"Another picture is still being put in place. This {kind.what} is next.")

    def use(self, url: str, kind: Optional[Kind] = None) -> None:
        """Download the picture and put it in place."""
        kind = kind or self.kind
        self._ask_and_pick(kind, url, functools.partial(download, self.app, self.app_id, kind, url))

    def _ask_and_pick(self, kind: Kind, url: str, work: Callable[[Callable[..., None]], None]) -> None:
        """``work`` runs on a thread, puts the picture in Steam's folder and tells how that went."""
        connection_question.before_change(self.app, lambda: self._apply(kind, url, work))

    def _apply(self, kind: Kind, url: str, work: Callable[[Callable[..., None]], None]) -> None:
        app = self.app

        def start(over: Callable[[], None]) -> None:
            def finish(worked: bool, reason: str, error: bool, where: str) -> None:
                try:
                    if worked:
                        self._applied(kind, url, where)
                    else:
                        self._failed(kind, reason, error)
                finally:
                    over()

            if self.alive():
                self.tell_state(STRIP_PATCHED, "One moment", f"Furokuya puts the new {kind.what} in place.")
            finished = jobs.on_main_thread(app, finish)
            threading.Thread(target=work, args=(finished,), daemon=True).start()

        self._pick(kind, start)

    def from_file(self) -> None:
        """Ask for a picture on this device. The way back from the picker leads here."""
        kind = self.kind
        ask = new_picture(kind.what, kind.shape, IMAGE_PATTERNS)
        pick_path(self.app, ask, lambda chosen: self.use_file(chosen, kind), over=self)

    def use_file(self, chosen: Any, kind: Optional[Kind] = None) -> None:
        if not chosen or not self.alive():
            return
        kind = kind or self.kind
        self._ask_and_pick(kind, "", functools.partial(from_file, self.app, self.app_id, kind, Path(chosen)))

    # -- moving, and what shows the buttons of the pad

    def _rows(self) -> List[Sequence[Any]]:
        return in_rows(self.items, self._columns)

    def go_back(self) -> None:
        self.close()

    def on_action(self, action: str) -> None:
        if action == ACTION_SEARCH:
            self.from_file()
            return
        self._to_first = False
        super().on_action(action)

    def close(self) -> None:
        if not self.closed and self.app.pictures is not None:
            self.app.pictures.forget(self._mark)
        super().close()

    def _hints(self) -> List[Hint]:
        hints = self._common_hints("Done")
        if ("A", "From a file") not in hints:
            hints.insert(-1, ("Y", "From a file"))
        return hints
