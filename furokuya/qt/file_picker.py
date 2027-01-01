"""The page on which the user chooses a folder or a file, on this device or on a network share.

It fills the window and works the same with the pad, a mouse and a finger: places on the left, the folder that
is open on the right, and "Use this folder" as its first row. A drive or a share may take long or never answer,
so everything that is read is read in a thread, and the way back is always open.
"""

from __future__ import annotations

import functools
import logging
import threading
from dataclasses import dataclass
from pathlib import Path, PurePath, PurePosixPath
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple, Union

from .. import places
from ..archive_types import ARCHIVE_SUFFIXES
from ..config_manager import SAVED_FOLDERS_KEY
from ..controller_manager import ACTION_QUICK_ACTION, ACTION_SEARCH
from ..exceptions import PatchSourceError
from ..patch_repository import list_share_folder, share_settings
from ..places import FOLDER, SHARE, SUGGESTIONS, Listing, Place, Suggestion
from .column_page import COLUMN, ITEMS, OUTLINE, ColumnPage, Hint, Item, StripButton, Work
from .dialogs import open_dialogs
from .focus import in_rows
from .page_look import MAIN, PLAIN, QUIET, RING_SPACE, Look, load_pictures, picture, picture_height, row
from .share_form import SHARE_KEYS, ShareForm, share_error
from .theme import COLOR_ERROR, COLOR_TEXT_PRIMARY, COLOR_TEXT_SECONDARY, STRIP_NOTICE

logger = logging.getLogger(__name__)

ARCHIVES = tuple(f"*{suffix}" for suffix in ARCHIVE_SUFFIXES)
MAX_PICTURES = 120
_SAVE, _REMOVE = "Save this folder", "Remove from saved folders"
_PATIENCE_MS = 200  # what was open stays so long, and most folders are read before that

Suggest = Callable[[Sequence[Path], threading.Event], List[Suggestion]]


@dataclass(frozen=True)
class Ask:
    """What the user is asked for, and what may be the answer."""

    question: str
    line: str
    folder: bool = False  # the open folder is an answer
    beside: str = ""  # what stands beside "Use this folder"
    whole_place: bool = True  # also when it is the home folder or a drive
    files: Tuple[str, ...] = ()  # patterns of the files that are answers
    told: Tuple[str, ...] = ()  # and of those that only show what the folder is
    picture: Tuple[int, int] = (0, 0)  # the shape of a picture; other files stand in rows
    share: bool = False  # it may be on a network share
    suggest: Optional[Suggest] = None
    suggested: str = ""  # above the folders Furokuya suggests
    looking: str = ""  # while it looks for them
    nothing: str = ""  # when it found none
    saved: bool = False  # the folders the user saved take the place of the suggestions


PATCHES = Ask(
    "Where are your patches?",
    "Choose the folder with your zip, 7z and rar files.",
    folder=True,
    told=ARCHIVES,
    share=True,
    suggest=places.suggest_patch_folders,
    suggested="These folders have archives in them",
    looking="Looking for folders with archives…",
    nothing="Furokuya found no folder with archives.",
)


GAMES = Ask(
    "Where are your games?",
    "Choose a folder with games that are not from Steam.",
    folder=True,
)


def new_game(known: Sequence[Path], programs: Tuple[str, ...]) -> Ask:
    """``known`` are the folders of the games that are in Steam already."""
    return Ask(
        "Which game do you want to add?",
        "Choose its folder, or the file that starts it.",
        folder=True,
        beside="Furokuya looks for the file that starts the game",
        whole_place=False,
        files=programs,
        suggest=lambda roots, stop: places.suggest_game_folders(roots, known, stop),
        suggested="These folders look like games",
        looking="Looking for games…",
        nothing="Furokuya found no game that is not in Steam yet.",
        saved=True,
    )


def starting_file(programs: Tuple[str, ...]) -> Ask:
    return Ask("Which file starts the game?", "Several files in its folder could.", files=programs)


def new_picture(what: str, shape: Tuple[int, int], patterns: Tuple[str, ...]) -> Ask:
    return Ask(f"Which picture is the new {what}?", "Newest pictures first.", files=patterns, picture=shape)


@dataclass(frozen=True)
class ShareFolder:
    """An answer: the settings of the share, with the folder on it."""

    settings: Dict[str, Any]


Answer = Union[Path, ShareFolder, None]


class PathPicker(ColumnPage):
    """Answers once, with None when it is cancelled."""

    changes = "Change place"

    def __init__(
        self,
        app: Any,
        ask: Ask,
        on_pick: Callable[[Any], None],
        *,
        initial: Optional[Path] = None,
        share: Optional[Mapping[str, Any]] = None,
        at_share: bool = False,
        login: bool = False,
        over: Any = None,
    ) -> None:
        """``at_share`` starts on the share, and ``login`` with the questions for it. ``over`` is the page below."""
        super().__init__(app, ask.question)
        self.ask, self.on_pick, self.over = ask, on_pick, over
        self.places = self._sure_places()
        self.place: Optional[Place] = None
        self.folder: Optional[PurePath] = None  # that is open
        self._came_from: Optional[PurePath] = None  # the suggestion or saved folder that was opened
        self._from_saved = False  # it was a saved folder
        self._found: List[Suggestion] = []
        self._gone: Set[str] = set()  # saved folders that are not there now
        self._share = {key: (share or {}).get(key, "") for key in SHARE_KEYS}
        self._share["smb_guest"] = bool(self._share["smb_guest"])
        self._connected = False
        self._form: Optional[ShareForm] = None
        self._columns = [1, 1]  # of folders and of files
        self._folder_rows = 0  # items before the pictures
        self._pictures: Dict[int, str] = {}  # the address of each that is loaded, "" for one that cannot be
        self._drawing: Callable[[], None] = lambda: self._draw_message("")  # shows again what is open
        self._waiting: Optional[Callable[[], None]] = None  # shows that something is being read
        self._begun = False
        self.open()
        self._look_for_places(initial)
        if at_share or login:
            self.open_place(self._kind(SHARE), login=login)

    # -- the places on the left

    def _sure_places(self) -> List[Place]:
        """Those that are there without a look at the drives."""
        found = []
        if self.ask.suggest is not None:
            found.append(Place(SUGGESTIONS, "star", "Saved folders" if self.ask.saved else "Suggestions"))
        if self.ask.share:
            found.append(Place(SHARE, "share", "Network share"))
        return found

    def _kind(self, kind: str) -> Place:
        return next(place for place in self.places if place.kind == kind)

    def _look_for_places(self, initial: Optional[Path]) -> None:
        """Home, the downloads and the drives. A drive that is gone can take its time."""
        ask, scanner = self.ask, getattr(self.app, "steam_scanner", None)

        def work(mine: Work) -> None:
            steam_root = None
            if scanner is not None and not ask.share:
                try:
                    steam_root = scanner.get_steam_root()
                except Exception:
                    logger.warning("The picker shows no Steam games, because the Steam folder was not found", exc_info=True)
            try:
                mine.results.put(places.device_places(steam_root, pictures=bool(ask.picture[0])))
            except Exception:
                logger.warning("The picker could not look for the folders of this device", exc_info=True)
                mine.results.put([])

        def show(found: List[Place]) -> bool:
            focused = self.focused() if self.zone == COLUMN else None
            at = 1 if self.ask.suggest is not None else 0
            self.places[at:at] = found
            self._list_places()
            if focused is not None:
                self._focus(COLUMN, next((index for index, item in enumerate(self.column) if item.name == focused.name), 0))
            if not self._begun:
                self._forget("places late")
                self._open_first(initial)
            return False

        self._start(work, show, "places")
        self._later("places late", _PATIENCE_MS, self._say_places_are_late)

    def _say_places_are_late(self) -> None:
        if not self._begun:
            self._drawing = functools.partial(self._draw_message, "Looking for the folders of this device…")
            self._draw()

    def _open_first(self, initial: Optional[Path]) -> None:
        if initial is None:
            self._open_any()
            return
        around = [place for place in self.places if place.kind == FOLDER and place.holds(initial)]
        place = max(around, key=lambda place: len(place.root.parts), default=None)
        self._read(place, initial, None, first=True)

    def _open_any(self) -> None:
        if self.places:
            self.open_place(self.places[0])
        else:
            self._begun = True
            self._show(functools.partial(self._draw_message, "There is nothing to choose here."), None)

    # -- the page around the list

    def _build(self) -> None:
        self._show_strip(
            STRIP_NOTICE, self.ask.question, (self.ask.line,), StripButton("cancel", "Cancel", self.cancel, OUTLINE)
        )
        self._list_places()

    def _list_places(self) -> None:
        self._fill_column(
            [(place.icon, place.name, functools.partial(self.open_place, place)) for place in self.places], self._chosen()
        )

    def _chosen(self) -> int:
        return self.places.index(self.place) if self.place is not None else -1

    def _draw(self) -> None:
        self._drawing()

    # -- what is open

    def open_place(self, place: Place, *, login: bool = False) -> None:
        self._begun = True
        if place.kind == SUGGESTIONS:
            self._arrive(place, None, None)
            self._show_first_place()
        elif place.kind == FOLDER:
            self._read(place, place.root, None)
        elif login or share_error(self._share):
            self._arrive(place, None, None)
            self._ask_for_share()
        else:
            self._arrive(place, None, None)
            self._open_on_share(self._share_folder())

    def _arrive(self, place: Optional[Place], folder: Optional[PurePath], came_from: Optional[PurePath]) -> None:
        moved = place is not self.place
        self.place, self.folder, self._came_from = place, folder, came_from
        if moved:
            self._list_places()

    def open_folder(self, folder: PurePath, focus: Optional[PurePath] = None) -> None:
        """``focus`` is the folder in it that the focus goes to, on the way back."""
        if self.place is not None and self.place.kind == SHARE:
            self._open_on_share(folder, focus)
        else:
            self._read(self.place, folder, self._came_from, focus)

    def _read(
        self, place: Optional[Place], folder: PurePath, came_from: Optional[PurePath], focus: Optional[PurePath] = None, *,
        first: bool = False,
    ) -> None:
        """Open a folder of this device. ``first``: when it is not there, the first place is opened instead."""
        self._begun = True
        patterns = self.ask.files or self.ask.told
        newest = MAX_PICTURES if self.ask.picture[0] else 0

        def work(mine: Work) -> None:
            try:
                mine.results.put(places.list_folder(Path(folder), patterns, newest))
            except Exception as exc:
                if not isinstance(exc, OSError):
                    logger.warning("Could not read a folder", exc_info=True)
                mine.results.put(exc)

        def show(result: Any) -> bool:
            self._arrive(place, folder, came_from)
            if isinstance(result, Listing):
                self._show_listing(folder, result, focus)
            elif first and isinstance(result, (FileNotFoundError, NotADirectoryError)):
                self._open_any()
            else:
                reason = getattr(result, "strerror", None) or result
                self._show(functools.partial(self._draw_message, f"Furokuya cannot open this folder: {reason}."), folder)
            return False

        def wait() -> None:
            self._arrive(place, folder, came_from)
            self._wait_in(folder, f"Opening {folder.name or folder}…")

        self._start(work, show)
        self._waiting = wait
        self._later("waiting", _PATIENCE_MS, self._stop_waiting)

    def _wait_in(self, folder: Optional[PurePath], text: str) -> None:
        self._show(functools.partial(self._draw_message, text), folder, stop=False)

    def _stop_waiting(self) -> None:
        """What was open goes, because something else takes longer or the user goes on."""
        waiting, self._waiting = self._waiting, None
        self._forget("waiting")
        if waiting is not None:
            waiting()

    def _show_listing(self, folder: PurePath, listing: Listing, focus: Optional[PurePath] = None) -> None:
        self._pictures = {}
        self._show(functools.partial(self._draw_listing, listing), folder)
        self._focus_first(listing, focus)
        if self.ask.picture[0] and listing.files:
            self._load_pictures(listing)

    def _show(self, draw: Callable[[], None], folder: Optional[PurePath], *, stop: bool = True) -> None:
        self._waiting = None
        self._forget("waiting")
        self.folder = folder
        self.zone, self.focus_index = ITEMS, 0
        self._drawing = draw
        if stop:
            self._stop_work()
        self._stop_typing()
        self.view.scroll_y = 0.0
        draw()
        self.paint()

    def _clear(self, heading: str = "") -> None:
        """An empty right side, with a heading or the way to the open folder."""
        self._form = None
        self._columns, self._folder_rows = [1, 1], 0
        saver = ("star", self._saver_text()) if self._can_save() else ("", "")
        light = ""
        if not heading and self.folder is not None:
            heading, light = self._way(self._way_names(), saver[1])
        self._begin(heading, light, back=self.folder is not None and self._can_go_up(), button=saver)

    def head_pressed(self, key: str) -> None:
        if key == "back":
            self.go_back()
        else:
            self.save_or_remove()

    def _way_names(self) -> List[str]:
        """The names of the folders down to the open one, as the user knows them."""
        assert self.folder is not None
        if self.place is not None and self.place.kind == SHARE:
            share = share_settings(self._share)
            return [share["smb_server"], share["smb_share"], *self.folder.parts[1:]]
        return places.way_to(self.folder, self.places, self.place)

    def _draw_message(self, text: str, color: str = COLOR_TEXT_PRIMARY, heading: str = "") -> None:
        self._clear(heading)
        if text:
            self._put_text(text, size=self.layout.sized(17, 16), color=color, above=8, below=8)
        self._end()

    # -- saved folders

    def _saved(self) -> List[str]:
        return self.app.config_manager.saved_folders() if self.ask.saved else []

    def _can_save(self) -> bool:
        """Whether the open folder can be saved or removed. The places on the left need no second way to them."""
        if not self.ask.saved or self.folder is None:
            return False
        return str(self.folder) in self._saved() or all(self.folder != place.root for place in self.places if place.kind == FOLDER)

    def _saver_text(self) -> str:
        """What a press does now."""
        return _REMOVE if str(self.folder) in self._saved() else _SAVE

    def _target(self) -> Optional[PurePath]:
        """The folder that Y saves or removes: the open one, or the focused one of the saved folders."""
        if self.folder is not None:
            return self.folder if self._can_save() else None
        focused = self.focused() if self.zone == ITEMS else None
        return focused.path if focused is not None and str(focused.path) in self._saved() else None

    def save_or_remove(self) -> None:
        target, saved = self._target(), self._saved()
        if target is None:
            return
        name = str(target)
        self.app._save_settings({SAVED_FOLDERS_KEY: [each for each in saved if each != name] if name in saved else [*saved, name]})
        if self.folder is None and not self._saved():
            self._look_for_suggestions()
        else:
            self._redraw()
            self._show_focus()

    def _show_first_place(self, focus: Optional[PurePath] = None) -> None:
        """The saved folders. As long as there are none, what Furokuya finds by itself."""
        saved = self._saved()
        if not saved:
            self._look_for_suggestions(focus)
            return

        def work(mine: Work) -> None:
            for name in saved:
                if mine.stop.is_set():
                    return
                try:
                    there = Path(name).is_dir()
                except OSError:
                    there = False
                mine.results.put((name, there))

        def show(result: Tuple[str, bool]) -> bool:
            name, there = result
            gone = self._gone - {name} if there else self._gone | {name}
            if gone != self._gone:
                self._gone = gone
                self._redraw()
            return name != saved[-1]

        self._show(self._draw_saved, None)
        self._focus_path(focus)
        self._start(work, show)

    def _draw_saved(self) -> None:
        found = [Suggestion(Path(name), "Not found" if name in self._gone else "") for name in self._saved()]
        self._draw_suggestions(found)

    # -- suggestions

    def _look_for_suggestions(self, focus: Optional[PurePath] = None) -> None:
        suggest = self.ask.suggest
        assert suggest is not None
        roots = [Path(place.root) for place in self.places if place.kind == FOLDER and place.icon != "play"]
        self._show(functools.partial(self._draw_message, self.ask.looking), None)

        def work(mine: Work) -> None:
            try:
                mine.results.put(suggest(roots, mine.stop))
            except Exception:
                logger.warning("Could not look for folders to suggest", exc_info=True)
                mine.results.put([])

        def show(found: List[Suggestion]) -> bool:
            zone, index = self.zone, self.focus_index
            if found:
                self._show(functools.partial(self._draw_suggestions, found), None)
                self._focus_path(focus)
            else:
                text = f"{self.ask.nothing} Look in one of the places on the left."
                self._show(functools.partial(self._draw_message, text), None)
            if zone != ITEMS:
                self._focus(zone, index)
            elif not found:
                self._focus(COLUMN, 1)
            return False

        self._start(work, show)

    def _draw_suggestions(self, found: List[Suggestion]) -> None:
        saved = bool(self._saved())
        self._clear("Saved folders" if saved else self.ask.suggested)
        sized = self.layout.sized
        for folder, note in found:
            *way, name = places.way_to(folder, self.places)
            press = functools.partial(self._open_suggestion, folder, found)
            self._add_row(
                "folder", name, press, "Open", folder, height=sized(86, 74), size=sized(21, 19), note=note, below=" / ".join(way),
            )
        more = " To find a folder here next time, open it and save it." if self.ask.saved and not saved else ""
        self._put_text(
            f"Not here? Look in one of the places on the left.{more}", size=sized(16, 15), color=COLOR_TEXT_SECONDARY, above=10,
            below=10,
        )
        self._end()

    def _open_suggestion(self, folder: Path, found: List[Suggestion]) -> None:
        self._found, self._from_saved = found, bool(self._saved())
        self._read(self.place, folder, folder)

    # -- a folder

    def _draw_listing(self, listing: Listing) -> None:
        self._clear()
        assert self.folder is not None
        ask = self.ask
        at_top = self.place is not None and self.folder == self.place.root
        if ask.picture[0]:
            self._draw_pictures(listing)
        else:
            if ask.folder and (ask.whole_place or not at_top):
                note = ask.beside or (f"{places.count_text(listing.archives)} inside" if listing.archives else "")
                self._add_row("check", "Use this folder", self.use_folder, "Use this folder", None, note=note, look=MAIN)
            # What can be chosen comes first; archives only tell what the folder is.
            if ask.files:
                self._add_files(listing)
            for path in listing.folders:
                self._add_row("folder", path.name, functools.partial(self.open_folder, path), "Open", path)
            if not ask.files:
                self._add_files(listing)
        if not listing.folders and not listing.files:
            empty = "This folder is empty." if ask.folder else "There is nothing to choose here."
            self._put_text(empty, size=self.layout.sized(16, 15), color=COLOR_TEXT_SECONDARY, above=10, below=10)
        self._end()
        if listing.left_out:
            most = MAX_PICTURES if ask.picture[0] else places.MAX_LISTED
            self.say(f"Only the {'newest' if ask.picture[0] else 'first'} {most} are shown.")

    def _focus_first(self, listing: Listing, focus: Optional[PurePath]) -> None:
        ask = self.ask
        at_top = self.place is not None and self.folder == self.place.root
        if focus is None and ask.picture[0] and listing.files:
            focus = listing.files[0].path
        elif focus is None and listing.folders and (at_top or ask.files and not listing.files):
            # Rather look into the home folder or a drive than take all of it. A folder of games is no game either.
            focus = listing.folders[0]
        self._focus_path(focus)

    def _add_files(self, listing: Listing) -> None:
        for file in listing.files:
            path = file.path
            if self.ask.files:
                self._add_row("play", path.name, functools.partial(self.finish, Path(path)), "Choose this file", path)
            else:
                self._add_row("archive", path.name, None, "", path, note=places.size_text(file.size), look=QUIET)

    def _add_row(
        self, symbol: str, name: str, press: Optional[Callable[[], Any]], hint: str, path: Optional[PurePath], *,
        height: int = 0, size: int = 0, x: int = 0, y: Optional[int] = None, width: int = 0, look: Look = PLAIN, **style: Any,
    ) -> None:
        sized = self.layout.sized
        height = height or (sized(60, 52) if press is not None else sized(36, 34))
        size = size or (sized(18, 17) if press is not None else sized(16, 15))
        width = width or self.width
        key = self._put(
            "row", height + 2 * RING_SPACE, lambda: row(symbol, name, width=width, size=size, look=look, **style),
            x=x, y=y, width=width + 2 * RING_SPACE,
        )
        if press is not None:
            self.items.append(Item(key, name, press, hint, path))

    # -- pictures

    def _draw_pictures(self, listing: Listing) -> None:
        """The folders in columns, and below them the pictures."""
        sized, gap = self.layout.sized, self.layout.sized(20, 14)
        self._columns = [sized(3, 2), 5 if self.ask.picture[0] <= self.ask.picture[1] else 3]
        self._folder_rows = len(listing.folders)
        columns = self._columns[0]
        wide, high = (self.width - (columns - 1) * gap) // columns, 48 + 2 * RING_SPACE
        for index, path in enumerate(listing.folders):
            line, column = divmod(index, columns)
            self._add_row(
                "folder", path.name, functools.partial(self.open_folder, path), "Open", path, height=48, size=16,
                x=column * (wide + gap), y=line * high, width=wide,
            )
        top = self._next + 8 if listing.folders else 0
        size, high = self._picture_size(), picture_height(self._picture_size()[1])
        for index, file in enumerate(listing.files):
            line, column = divmod(index, self._columns[1])
            name = file.path.name
            key = self._put(
                "picture", high, functools.partial(self._picture_card, index, name, size), x=column * (size[0] + gap),
                y=top + line * (high + 8), width=size[0] + 2 * RING_SPACE,
            )
            self.items.append(Item(key, name, functools.partial(self.finish, Path(file.path)), "Choose", file.path))

    def _picture_card(self, index: int, name: str, size: Tuple[int, int]) -> Dict[str, Any]:
        url = self._pictures.get(index)
        return picture(name, size, url or "", missing=url == "")

    def _picture_size(self) -> Tuple[int, int]:
        columns, (wide, high) = self._columns[1], self.ask.picture
        width = (self.width - (columns - 1) * self.layout.sized(20, 14)) // columns
        return width, width * high // wide

    def _load_pictures(self, listing: Listing) -> None:
        window, (wide, high) = self.app._window, self._picture_size()
        scale = float(window.devicePixelRatio()) if window is not None else 1.0
        size = (round(wide * scale), round(high * scale))
        files = [Path(file.path) for file in listing.files]

        def show(result: Tuple[int, Any]) -> bool:
            index, small = result
            self._pictures[index] = "" if small is None else f"image://picture/{self.app.pictures.put(f'picker{index}', small)}"
            self.view.refresh()
            return index < len(files) - 1

        self._start(lambda mine: load_pictures(files, size, mine.stop, mine.results), show)

    # -- the network share

    def _share_folder(self) -> PurePath:
        return PurePosixPath("/", share_settings(self._share)["smb_path"])

    def _settings_for(self, folder: PurePath) -> Dict[str, Any]:
        """The settings of the share, written the way the scan reads them, with this folder on it."""
        share = share_settings(self._share)
        return {**{key: share[key] for key in SHARE_KEYS}, "smb_path": "/".join(folder.parts[1:])}

    def _ask_for_share(self, error: str = "") -> None:
        self._connected = False
        self._show(functools.partial(self._draw_form, error), None)
        if self._form is not None:
            self._focus(ITEMS, self._form.first())

    def _draw_form(self, error: str) -> None:
        self._clear("Connect to a share on your network")
        self._form = ShareForm(self, self._share, error, connect=self._connect, guest_changed=self._redraw)
        self._form.draw()
        self._end()

    def field_text(self, key: str) -> str:
        return str(self._share.get(key) or "")

    def typed(self, key: str, text: str) -> None:
        if key in self._share:
            self._share[key] = text if key == "smb_password" else text.strip()

    def type_into(self, key: str) -> None:
        """A starts typing. Enter in a field, which arrives here too, goes on to the next one."""
        if self.typing:
            self._stop_typing()
            self._focus(ITEMS, self.focus_index + 1)
            item = self.focused()
            if item is None or item.hint != "Type":
                return
            key = item.key
        self._type_into(key)

    def _connect(self) -> None:
        self._stop_typing()
        problem = share_error(self._share)
        if problem:
            self._ask_for_share(problem)
        else:
            self._share.update(self._settings_for(self._share_folder()))  # smb://nas/Patches in one field
            self._open_on_share(self._share_folder())

    def _open_on_share(self, folder: PurePath, focus: Optional[PurePath] = None) -> None:
        settings = self._settings_for(folder)
        server = settings["smb_server"]
        text = f"Opening {folder.name or settings['smb_share']}…" if self._connected else f"Connecting to {server}…"
        self._show(functools.partial(self._draw_message, text), folder)

        def work(mine: Work) -> None:
            try:
                mine.results.put(list_share_folder(settings))
            except PatchSourceError as exc:
                mine.results.put(exc)
            except Exception as exc:
                logger.warning("Could not open a folder of the share: %s", type(exc).__name__)
                mine.results.put(PatchSourceError(f"The SMB server {server} could not be used.", "connection_failed"))

        def show(result: Any) -> bool:
            if not isinstance(result, PatchSourceError):
                self._connected = True
                names, files = result
                listing = places.arrange(
                    [folder / name for name in names], [places.File(folder / name, size, 0.0) for name, size in files],
                    self.ask.told,
                )
                self._show_listing(folder, listing, focus)
            elif result.reason == "folder_missing" and folder.name and not self._connected:
                self._open_on_share(PurePosixPath("/"))  # the folder of last time is gone, but the share is there
            elif self._connected and folder.name:
                self._show(functools.partial(self._draw_message, str(result), COLOR_ERROR), folder)
            else:
                # The switch for it is on this page.
                self._ask_for_share(str(result).replace(" in Settings", "").replace(" there.", "."))
            return False

        self._start(work, show)

    # -- the answer

    def finish(self, answer: Answer) -> None:
        if not self.closed:
            self.close()
            self.on_pick(answer)

    def cancel(self) -> None:
        self.finish(None)

    def close(self) -> None:
        if not self.closed and self.app.pictures is not None:
            self.app.pictures.forget("picker")
        super().close()

    def can_use(self) -> bool:
        return any(item.name == "Use this folder" and item.path is None for item in self.items[:1])

    def use_folder(self) -> None:
        if self.folder is None or not self.can_use():
            return
        if self.place is not None and self.place.kind == SHARE:
            self.finish(ShareFolder(self._settings_for(self.folder)))
        else:
            self.finish(Path(self.folder))

    # -- moving

    def _can_go_up(self) -> bool:
        if self.folder is None:
            return False
        if self._came_from is not None or (self.place is not None and self.place.kind == SHARE):
            return True
        return self.folder != (self.place.root if self.place is not None else PurePosixPath("/"))

    def go_back(self) -> None:
        """One folder up. From the top of a place it leaves the picker, on a share to the login first."""
        folder = self.folder
        if folder is None or not self._can_go_up():
            self.cancel()
        elif folder == self._came_from:
            self._came_from = None
            if self._saved() or self._from_saved:  # the last saved folder may just have been removed
                self._show_first_place(folder)
            else:
                self._show(functools.partial(self._draw_suggestions, self._found), None)
                self._focus_path(folder)
        elif self.place is not None and folder == self.place.root:
            self._ask_for_share()
        else:
            self.open_folder(folder.parent, folder)

    def _focus_path(self, path: Optional[PurePath]) -> None:
        index = next((number for number, item in enumerate(self.items) if path is not None and item.path == path), 0)
        self.focus_index = index
        self.paint()
        if self.items:
            self._show_focus(glide=False)

    def _rows(self) -> List[Sequence[Any]]:
        if self._form is not None:
            return self._form.rows()
        first = self._folder_rows
        return [*in_rows(self.items[:first], self._columns[0]), *in_rows(self.items[first:], self._columns[1])]

    def tapped(self, key: str) -> None:
        self._stop_waiting()
        super().tapped(key)

    def on_action(self, action: str) -> None:
        self._stop_waiting()
        if action == ACTION_QUICK_ACTION:
            self.use_folder()
        elif action == ACTION_SEARCH:
            self.save_or_remove()
        else:
            super().on_action(action)

    def _change(self, move: int) -> None:
        if self.place is None and move < 0:
            self.open_place(self.places[-1])
        else:
            super()._change(move)

    # -- what shows it

    def _hints(self) -> List[Hint]:
        use = [("X", "Use this folder")] if self.can_use() else []
        target = self._target()
        if target is not None:
            use.append(("Y", _REMOVE if str(target) in self._saved() else _SAVE))
        return self._common_hints("Back" if self._can_go_up() else "Cancel", *use)


def pick_path(app: Any, ask: Ask, on_pick: Callable[[Any], None], *, over: Any = None, **start: Any) -> PathPicker:
    """Open the picker over the window or a page, or return the one that is open there already."""
    for dialog in open_dialogs(app):
        if isinstance(dialog, PathPicker) and dialog.over is over and dialog.alive():
            dialog.lift()
            return dialog
    return PathPicker(app, ask, on_pick, over=over, **start)
