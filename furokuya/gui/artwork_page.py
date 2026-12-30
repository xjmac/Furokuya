"""The artwork browser: the pictures Steam shows for a game, chosen from Steam, VNDB, SteamGridDB or a file."""

import functools
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, NamedTuple, Optional, Sequence, Tuple

import customtkinter as ctk
from PIL import Image, ImageSequence

from .. import steam_guard, steam_live
from ..controller_manager import ACTION_SEARCH
from ..cover_art_manager import DOWNLOAD_POOL_SIZE
from ..pictures import open_picture
from ..steamgriddb_client import Problem, find_game, is_video
from . import closing, connection_question, jobs
from .column_page import ITEMS, Item, OverlayPage, Work
from .file_picker import new_picture, pick_path
from .focus import in_rows
from .look import letter_cover
from .outcomes import tell
from .page_parts import OUTLINE, StripButton
from .parts import Hint
from .picker_parts import PLACE, PLAIN, RING_SPACE, PageButton, PictureCard, Row, ToggleRow
from .scroll_focus import FittedScrollFrame
from .theme import COLOR_TEXT_SECONDARY, STRIP_NOTICE, STRIP_PATCHED, STRIP_PROBLEM

logger = logging.getLogger(__name__)

IMAGE_PATTERNS = ("*.png", "*.jpg", "*.jpeg", "*.webp", "*.bmp")
MAX_PICTURES = 60
MAX_ANIMATION_FRAMES = 120  # decoded for the picture that has the focus
_BIGGER = 1.4  # a window between two numbers of columns shows the pictures up to this much larger
_SOURCES = {"Steam CDN": "Steam"}


class Kind(NamedTuple):
    """One of the pictures Steam has for a game."""

    key: str
    icon: str
    name: str
    what: str
    shape: Tuple[int, int]
    width: int  # of its small pictures, about

    @property
    def size(self) -> Tuple[int, int]:
        return self.width, round(self.width * self.shape[1] / self.shape[0])


KINDS = (
    Kind("capsule", "cover", "Cover", "cover", (2, 3), 145),
    Kind("wide", "wide", "Wide cover", "wide cover", (92, 43), 250),
    Kind("hero", "banner", "Banner", "banner", (96, 31), 380),
    Kind("logo", "logo", "Logo", "logo", (16, 9), 200),
    Kind("icon", "square", "Icon", "icon", (1, 1), 100),
)


@dataclass
class Found:
    """The pictures of one kind. Kept while the browser is open, so going back to a kind costs no network."""

    pictures: List[Tuple[Dict[str, Any], Image.Image]] = field(default_factory=list)
    problem: Optional[Problem] = None  # why SteamGridDB did not answer
    whole: bool = False  # the search has ended


# ------------------------------------------------------------ in a thread, without anything of Tk


@dataclass(frozen=True)
class _Search:
    """What a search needs to know."""

    client: Any
    covers: Any
    app_id: str
    name: str
    vndb: Optional[Mapping[str, Any]]
    kind: Kind
    nsfw: bool
    animated: bool
    size: Tuple[int, int]  # of the small pictures, in pixels

    def run(self, work: Work) -> None:
        """Puts ``("picture", (asset, picture))`` for each into the results, and then ``("end", problem or None)``."""
        problem = None
        try:
            assets, problem = self._assets(work)
            with ThreadPoolExecutor(max_workers=DOWNLOAD_POOL_SIZE) as pool:
                # In the order of the list, each as soon as it and the ones before it are there.
                for asset, picture in zip(assets, pool.map(functools.partial(self._small, work), assets)):
                    if picture is not None and not work.stop.is_set():
                        work.results.put(("picture", (asset, picture)))
        except Exception:
            logger.warning("The search for pictures failed", exc_info=True)
        work.results.put(("end", problem))

    def _assets(self, work: Work) -> Tuple[List[Dict[str, Any]], Optional[Problem]]:
        client, problem, more = self.client, None, []
        if client.has_api_key():
            game, others = find_game(client, self.app_id, self.name)
            if not game and others:
                game = others[0].get("id")  # the user sees what it is before choosing it
            if game and not work.stop.is_set():
                more = client.get_assets(game, self.kind.key, nsfw=self.nsfw, animated=self.animated)
            problem = client.last_problem
        if work.stop.is_set():
            return [], problem
        official = client.get_fallback_assets(
            app_id=self.app_id, game_name=self.name, asset_type=self.kind.key, vndb_meta=self.vndb,
            cover_manager=self.covers, nsfw=self.nsfw,
        )
        return [*official, *more][:MAX_PICTURES], problem if isinstance(problem, Problem) else None

    def _small(self, work: Work, asset: Dict[str, Any]) -> Optional[Image.Image]:
        """From the small picture only, never from all of a moving one."""
        if work.stop.is_set():
            return None
        url = asset.get("thumb") or asset.get("url")
        try:
            if is_video(url):
                # The picture itself may be large. It is loaded when the card gets the focus.
                return letter_cover(self.name, self.size)
            data = self.client.download_image_bytes(url, timeout=7)
            if not data:
                return None
            picture = open_picture(data)
            asset["is_animated"] = bool(asset.get("is_animated") or getattr(picture, "is_animated", False))
            return _fitted(picture, self.size)
        except Exception as exc:
            logger.warning("Could not load the small picture %s: %s", url, exc)
            return None


def _fitted(picture: Image.Image, size: Tuple[int, int]) -> Image.Image:
    small = picture.convert("RGBA" if picture.mode in ("RGBA", "LA", "PA", "P") else "RGB")
    small.thumbnail(size, Image.Resampling.BICUBIC)
    return small


def _load_frames(client: Any, url: str, size: Tuple[int, int], work: Work) -> None:
    """All of a moving picture: ``(frame, milliseconds)`` for each."""
    frames = []
    try:
        data = client.download_image_bytes(url, timeout=7)
        for frame in ImageSequence.Iterator(open_picture(data)) if data else ():
            if len(frames) >= MAX_ANIMATION_FRAMES or work.stop.is_set():
                break
            frames.append((_fitted(frame, size), max(int(frame.info.get("duration", 100)), 30)))
    except Exception as exc:
        logger.warning("Could not load the moving picture %s: %s", url, exc)
    work.results.put(frames if len(frames) > 1 else [])


# ------------------------------------------------------------ one picture after the other


class _Picks:
    """Pictures the user chose, applied one after the other.

    A new choice for a slot (one game's cover, banner, …) replaces the one that still
    waits for the same slot, so the last choice is the one that stays. The queue
    belongs to the main window: a pick made in a browser that was closed since counts too.
    """

    def __init__(self) -> None:
        self._running = False
        self._waiting: Dict[Tuple[str, str], Tuple[Callable[[], None], Callable[[], None]]] = {}

    @staticmethod
    def of(app: Any) -> "_Picks":
        picks = getattr(app, "_picture_picks", None)
        if picks is None:
            picks = app._picture_picks = _Picks()
        return picks

    def add(self, slot: Tuple[str, str], start: Callable[[], None], replaced: Callable[[], None]) -> bool:
        """Run ``start`` now, or when the others are done. Returns whether it runs now. Main thread, like all of this.

        ``start`` ends in a call of ``finished``. ``replaced`` is called instead when a later pick took its place.
        """
        if self._running:
            older = self._waiting.pop(slot, None)
            self._waiting[slot] = (start, replaced)
            if older is not None:
                older[1]()
            return False
        self._running = True
        start()
        return True

    def finished(self) -> None:
        if not self._waiting:
            self._running = False
            return
        start, _replaced = self._waiting.pop(next(iter(self._waiting)))
        start()


# ------------------------------------------------------------ the page


class ArtworkPage(OverlayPage):
    """A press on a picture puts it in place at once. The page can be closed while that runs."""

    is_page = True
    changes = "Change type"

    def __init__(self, app: Any, app_id: str, game: Mapping[str, Any]):
        super().__init__(app, None, "Artwork")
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
        self._moving: Optional[_Moving] = None
        self._build()
        self._draw()
        self._take_input()
        self._focus(ITEMS)
        self._later("search", 10, self.search)  # once the page is drawn

    # -- the parts of the page

    def _build(self) -> None:
        self._lay_out()
        self._add_bar()
        self._list_kinds()
        self._show_state()

    def _list_kinds(self) -> None:
        self._fill_column(
            [(kind.icon, kind.name, functools.partial(self.open_kind, kind)) for kind in self._kinds], self._chosen(), "Show"
        )
        sized, canvas = self.layout.sized, self._left._parent_canvas
        width, size = sized(272, 208), sized(17, 16)
        file = Row(
            self._left, "folder", "From a file", width=width, height=sized(50, 46), size=size, look=PLAIN,
            press=self.from_file, canvas=canvas,
        )
        file.pack(anchor="w", pady=(sized(12, 4), 0))
        self.column.append(Item("From a file", self.from_file, "From a file", widget=file))
        for name, attribute in (("Adult", "nsfw"), ("Animated", "animated")):
            toggle = ToggleRow(
                self._left, name, getattr(self, attribute), functools.partial(self._switched, attribute), width=width,
                height=sized(48, 44), size=sized(16, 15), look=PLACE, canvas=canvas,
            )
            toggle.pack(anchor="w")
            self.column.append(Item(name, toggle.toggle, "Turn on or off", widget=toggle))
        self._show_lake()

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
        problem = self.found.problem
        article = "an" if self.kind.what[0] in "aeiou" else "a"
        self._show_strip(
            STRIP_NOTICE if problem else STRIP_PATCHED, f"Choose {article} {self.kind.what}", (self.name, self._count_text()),
            done,
        )

    def _count_text(self) -> str:
        found, what = self.found, self.kind.what
        count = len(found.pictures)
        if found.problem is not None:
            return found.problem.text + (" These are from Steam and VNDB." if count else "")
        if not found.whole:
            return f"Looking for {what}s…"
        sources = dict.fromkeys(_source(asset) for asset, _picture in found.pictures)
        *first, last = sources or [""]
        places = f"{', '.join(first)} and {last}" if first else last
        return f"{count} {what}{'' if count == 1 else 's'} from {places}" if count else f"No {what}s found"

    def _draw(self) -> None:
        """All pictures there are so far."""
        self._stop_moving()
        for child in self._side.winfo_children():
            child.destroy()
        self.items = []
        self.list = FittedScrollFrame(self._side)
        self.list.grid(row=0, column=0, rowspan=2, sticky="nsew")
        gap = self.layout.sized(20, 14)
        self._columns = max(1, round((self.width + gap) / (self.kind.width + gap)))
        for asset, picture in self.found.pictures:
            self._add_card(asset, picture)
        if self.found.whole and not self.items:
            self._say_none()
        self._stretch()

    def _card_size(self) -> Tuple[int, int]:
        width = (self.width - (self._columns - 1) * self.layout.sized(20, 14)) // self._columns
        return width, width * self.kind.shape[1] // self.kind.shape[0]

    def _add_card(self, asset: Dict[str, Any], picture: Image.Image) -> None:
        row, column = divmod(len(self.items), self._columns)
        press = functools.partial(self.use, asset["url"])
        by = f"by {asset.get('author')}" if _source(asset) == "SteamGridDB" else _source(asset)
        card = PictureCard(
            self.list, f"{by}, moving" if asset.get("is_animated") else by, self._card_size(), press, self.list._parent_canvas
        )
        gap = self.layout.sized(20, 14) - 2 * RING_SPACE
        card.grid(row=row, column=column, padx=(0 if column == 0 else gap, 0), pady=(0, 6), sticky="nw")
        card.show(picture)
        if self.in_use.get(self.kind.key) == asset["url"]:
            card.mark("In use")
        self.items.append(Item(asset["url"], press, "Use this one", widget=card))

    def _say_none(self) -> None:
        """Nothing was found: say so, and what else there is."""
        sized, client, what = self.layout.sized, self.app.steamgriddb_client, self.kind.what
        text = "You can use a picture of your own."
        buttons: List[Tuple[str, Callable[[], Any]]] = [("From a file", self.from_file)]
        if self.found.problem is not None or not client.has_api_key():
            buttons.insert(0, ("Open Settings", self._open_settings))
        if not client.has_api_key():
            text = f"With a free key from SteamGridDB there are many more to choose from. {text}"
        ctk.CTkLabel(
            self.list, text=f"No {what}s found", font=ctk.CTkFont(size=sized(24, 20), weight="bold"), height=sized(50, 46)
        ).pack(anchor="w", padx=RING_SPACE, pady=(RING_SPACE, 0))
        ctk.CTkLabel(
            self.list, text=text, font=ctk.CTkFont(size=sized(16, 15)), text_color=COLOR_TEXT_SECONDARY, justify="left",
            wraplength=min(self.width, 660),
        ).pack(anchor="w", padx=RING_SPACE, pady=(0, sized(14, 8)))
        row = ctk.CTkFrame(self.list, fg_color="transparent")
        row.pack(anchor="w")
        for name, press in buttons:
            button = PageButton(row, name, press, height=sized(56, 50), size=sized(17, 16), main=not self.items)
            button.pack(side="left", padx=(0, 4))
            self.items.append(Item(name, press, name, widget=button))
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

    def _switched(self, attribute: str, on: bool) -> None:
        setattr(self, attribute, on)
        self._note, self._to_first = None, False
        self.search()

    def search(self) -> None:
        """Show this kind of picture, from the network only when it was not shown before."""
        self._forget("search")
        self._stop_work()
        key = (self.kind.key, self.nsfw, self.animated)
        known = self._known.get(key)
        self.found = known or Found()
        zone, index = self.zone, self.focus_index
        self._draw()
        self._show_state()
        self._focus(ITEMS if self._to_first else zone, None if self._to_first else index)
        if known is not None:
            return
        found, scale = self.found, self.scrim._get_widget_scaling()
        width, height = self.kind.size
        search = _Search(
            self.app.steamgriddb_client, self.app.cover_manager, self.app_id, self.name, self._vndb, self.kind, self.nsfw,
            self.animated, (round(width * _BIGGER * scale), round(height * _BIGGER * scale)),
        )

        def show(result: Tuple[str, Any]) -> bool:
            what, content = result
            if what == "picture":
                found.pictures.append(content)
                self._add_card(*content)
                self._stretch()
                if self._to_first:
                    self._to_first = False
                    self._focus(ITEMS, 0)
                return True
            found.problem, found.whole = content, True
            if found.pictures and content is None:
                self._known[key] = found
            if not found.pictures:
                self._say_none()
                self._stretch()
            self._show_state()
            self._focus(ITEMS if self._to_first else self.zone, None if self._to_first else self.focus_index)
            self._to_first = False
            return False

        self._start(search.run, show)

    # -- the picture that moves

    def _paint_items(self, focused: Any) -> None:
        super()._paint_items(focused)
        self._move_picture()

    def _move_picture(self) -> None:
        """Only the picture that has the focus moves."""
        index = self.focus_index if self.zone == ITEMS and self.focus_index < len(self.found.pictures) else -1
        asset, still = self.found.pictures[index] if index >= 0 else ({}, None)
        url = str(asset.get("url")) if asset.get("is_animated") and self.animated else ""
        if self._moving is not None and self._moving.url == url:
            return
        self._stop_moving()
        if not url:
            return
        card = self.items[index].widget
        scale = self.scrim._get_widget_scaling()
        width, height = self._card_size()
        moving = self._moving = _Moving(url, card, still)
        threading.Thread(
            target=_load_frames,
            args=(self.app.steamgriddb_client, url, (round(width * scale), round(height * scale)), moving.work),
            name="FurokuyaMoving",
            daemon=True,
        ).start()

        def step(number: int = 0) -> None:
            if self._moving is not moving:
                return
            if not moving.frames:
                if moving.work.results.empty():
                    self._later("moving", 50, step)
                    return
                moving.frames = [(card.image_of(frame), wait) for frame, wait in moving.work.results.get()]
                if not moving.frames:
                    return  # it does not move, or could not be loaded
            image, wait = moving.frames[number]
            card.show_image(image)
            self._later("moving", wait, functools.partial(step, (number + 1) % len(moving.frames)))

        self._later("moving", 50, step)

    def _stop_moving(self) -> None:
        moving, self._moving = self._moving, None
        self._forget("moving")
        if moving is not None:
            moving.work.stop.set()
            if moving.frames and moving.card.winfo_exists():
                moving.card.show(moving.still)

    # -- choosing one

    def say(self, colors: Tuple[str, str], word: str, text: str) -> None:
        self._note = (colors, word, text)
        self._show_state()
        self.paint()

    def _applied(self, kind: Kind, url: str, where: str) -> None:
        self._refresh_covers()
        self.in_use[kind.key] = url
        show = None
        if self.alive():
            show = functools.partial(self.say, STRIP_PATCHED, f"{kind.name} changed", f"The new {kind.what} is {where}")
        if show is not None and kind is self.kind:
            for item in self.items[: len(self.found.pictures)]:
                item.widget.mark("In use" if item.name == url else "")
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
        show = functools.partial(self.say, STRIP_PROBLEM, "That did not work", text) if self.alive() else None
        tell(self.app, show, f"Artwork for {self.name}", text, worked=False)

    def _refresh_covers(self) -> None:
        for widget, name, size in self.app._banner_widgets.get(self.app_id, []):
            try:
                widget.configure(image=self.app.cover_manager.get_cover_image(self.app_id, title=name, size=size))
            except Exception as exc:
                logger.warning("Could not show the new picture: %s", exc)

    def _pick(self, kind: Kind, start: Callable[[Callable[[], None]], None]) -> None:
        """Apply a picture when its turn comes. ``start`` calls what it is given, on the main thread, when it is over."""
        if jobs.closing(self.app):
            self.say(STRIP_NOTICE, "Furokuya is closing", jobs.CLOSING_MESSAGE)
            return
        picks = _Picks.of(self.app)
        done = closing.start_side_job(self.app, f"Applying a {kind.what} for {self.name}…")

        def over() -> None:
            picks.finished()  # first: closing waits for the next one too
            done()

        if not picks.add((self.app_id, kind.key), lambda: start(over), done):
            self.say(STRIP_NOTICE, "One moment", f"Another picture is still being put in place. This {kind.what} is next.")

    def use(self, url: str, kind: Optional[Kind] = None) -> None:
        """Download the picture and put it in place."""
        kind = kind or self.kind
        self._ask_and_pick(kind, url, functools.partial(_download, self.app, self.app_id, kind, url))

    def _ask_and_pick(self, kind: Kind, url: str, work: Callable[[Callable[..., None]], None]) -> None:
        """``work`` runs on a thread, puts the picture in Steam's folder and tells how that went."""
        connection_question.before_change(self.app, lambda: self._put(kind, url, work), host=self.scrim)

    def _put(self, kind: Kind, url: str, work: Callable[[Callable[..., None]], None]) -> None:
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
                self.say(STRIP_PATCHED, "One moment", f"Furokuya puts the new {kind.what} in place.")
            finished = jobs.on_main_thread(app, finish)
            threading.Thread(target=work, args=(finished,), daemon=True).start()

        self._pick(kind, start)

    def from_file(self) -> None:
        """Ask for a picture on this device. The way back from the picker leads here."""
        kind = self.kind
        ask = new_picture(kind.what, kind.shape, IMAGE_PATTERNS)
        pick_path(self.app, ask, lambda chosen: self.use_file(chosen, kind), host=self.scrim)

    def use_file(self, chosen: Any, kind: Optional[Kind] = None) -> None:
        if not chosen or not self.alive():
            return
        kind = kind or self.kind
        self._ask_and_pick(kind, "", functools.partial(_from_file, self.app, self.app_id, kind, Path(chosen)))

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
        if not self.closed:
            self._stop_moving()
        super().close()

    def _hints(self) -> List[Hint]:
        hints = self._common_hints("Done")
        if ("A", "From a file") not in hints:
            hints.insert(-1, ("Y", "From a file"))
        return hints


@dataclass
class _Moving:
    """The picture that has the focus, when it is a moving one."""

    url: str
    card: PictureCard
    still: Any
    work: Work = field(default_factory=Work)
    frames: List[Tuple[Any, int]] = field(default_factory=list)


def _source(asset: Mapping[str, Any]) -> str:
    source = str(asset.get("source") or "SteamGridDB")
    return _SOURCES.get(source, source)


def _where(app: Any, app_id: str, kind: Kind) -> str:
    """For a thread: show the new picture in the Steam that runs, and say where it is now."""
    try:
        grid_dir = app.cover_manager.active_grid_dir()
        if grid_dir is not None and kind.key == "icon":
            return _where_icon(app, app_id)
        if grid_dir is not None and steam_guard.is_steam_running(steam_root=app.non_steam_manager.steam_root):
            if steam_live.show_new_picture(int(app_id), kind.key, grid_dir):
                return "in Steam now."
            return "in place. Steam shows it once it has been restarted."
    except Exception as exc:  # the picture itself is in place
        logger.warning("Could not show the new picture in the running Steam: %s", exc)
    return "in place."


def _where_icon(app: Any, app_id: str) -> str:
    """Steam finds the icon by its path, which stands in its list of games."""
    manager = app.non_steam_manager
    name = str((app._all_supported_games.get(app_id) or {}).get("name") or app_id)
    when = manager.show_icon(int(app_id), name)
    if when == manager.ICON_NOW:
        return "in Steam now."
    if when == manager.ICON_WAITS:
        return "saved. Close Steam once, and the icon is there when you start it again."
    return "in place. Steam shows it the next time it starts."


def _from_file(app: Any, app_id: str, kind: Kind, path: Path, finished: Callable[[bool, str, bool, str], None]) -> None:
    """For a thread."""
    reason = f"{path.name} could not be used as the {kind.what}. Choose a PNG, JPEG, WebP or BMP picture."
    worked = error = False
    try:
        worked = app.cover_manager.set_specific_grid_asset(app_id, kind.key, path.read_bytes())
    except Exception as exc:
        logger.error("Could not use a picture from a file: %s", exc, exc_info=True)
        reason, error = f"{path.name} could not be used: {exc}", True
    finished(bool(worked), reason, error, _where(app, app_id, kind) if worked else "")


def _download(app: Any, app_id: str, kind: Kind, url: str, finished: Callable[[bool, str, bool, str], None]) -> None:
    """For a thread."""
    reason, error = f"Furokuya could not load or save this {kind.what}.", False
    try:
        worked = app.cover_manager.download_and_set_specific_asset(
            app_id=app_id, asset_type=kind.key, url=url, steamgriddb_client=app.steamgriddb_client
        )
    except Exception as exc:
        logger.error("Could not apply a picture: %s", exc, exc_info=True)
        worked, reason, error = False, str(exc), True
    finished(bool(worked), reason, error, _where(app, app_id, kind) if worked else "")
