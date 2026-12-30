"""The page on which the user chooses a folder or a file, on this device or on a network share.

It fills the window and works the same with the pad, a mouse and a finger: places on the left, the folder that
is open on the right, and "Use this folder" as its first row.
"""

import functools
import logging
import threading
from dataclasses import dataclass
from pathlib import Path, PurePath, PurePosixPath
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple, Union

import customtkinter as ctk

from .. import places
from ..archive_types import ARCHIVE_SUFFIXES
from ..config_manager import SAVED_FOLDERS_KEY
from ..controller_manager import ACTION_QUICK_ACTION, ACTION_SEARCH
from ..exceptions import PatchSourceError
from ..patch_repository import list_share_folder, share_settings
from ..places import FOLDER, SHARE, SUGGESTIONS, Listing, Place, Suggestion
from ..steamos_helper import SteamOSHelper
from .clear_button import ClearButton
from .column_page import COLUMN, ITEMS, Item, OverlayPage, Work
from .dialogs import open_dialogs
from .focus import in_rows
from .look import shortened, text_width
from .page_parts import OUTLINE, StripButton
from .parts import Hint
from .picker_parts import (
    MAIN,
    QUIET,
    RING_SPACE,
    SHARE_KEYS,
    PictureCard,
    Row,
    ShareForm,
    load_pictures,
    share_error,
)
from .icons import icon
from .scroll_focus import FittedScrollFrame
from .theme import (
    COLOR_CANVAS,
    COLOR_ELEVATION_1,
    COLOR_ERROR,
    COLOR_TEXT_PRIMARY,
    COLOR_TEXT_SECONDARY,
    MIN_TOUCH_TARGET,
    STRIP_NOTICE,
)
from .touch import bind_tap_recursive

logger = logging.getLogger(__name__)

ARCHIVES = tuple(f"*{suffix}" for suffix in ARCHIVE_SUFFIXES)
MAX_PICTURES = 120
_SAVE, _REMOVE = "Save this folder", "Remove from saved folders"
_AT_ONCE, _BATCH = 24, 12  # rows made before the page shows, and in each step after it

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


class PathPicker(OverlayPage):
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
        host: Any = None,
    ):
        """``at_share`` starts on the share, and ``login`` with the questions for it."""
        super().__init__(app, host, ask.question)
        self.ask, self.on_pick = ask, on_pick
        self.places = self._find_places()
        self.place: Optional[Place] = None
        self.folder: Optional[PurePath] = None  # that is open
        self._came_from: Optional[PurePath] = None  # the suggestion or saved folder that was opened
        self._from_saved = False  # it was a saved folder
        self._share = {key: (share or {}).get(key, "") for key in SHARE_KEYS}
        self._connected = False
        self._form: Optional[ShareForm] = None
        self._columns = [1, 1]  # of folders and of files
        self._folder_rows = 0  # items before the pictures
        self._saver: Any = None  # the button that saves the open folder
        self._rest: List[Callable[[], Optional[Item]]] = []  # rows that are still to be made
        self._drawing: Callable[[], None] = lambda: None  # shows again what is open
        self._build()
        self._take_input()
        if at_share or login:
            self.open_place(next(place for place in self.places if place.kind == SHARE), login=login)
        elif initial is not None and initial.is_dir():
            around = [place for place in self.places if place.kind == FOLDER and place.holds(initial)]
            self.place = max(around, key=lambda place: len(place.root.parts), default=None)
            self._list_places()
            self.open_folder(initial)
        else:
            self.open_place(self.places[0])

    def _find_places(self) -> List[Place]:
        scanner = getattr(self.app, "steam_scanner", None)
        try:
            steam_root = scanner.get_steam_root() if scanner is not None and not self.ask.share else None
        except Exception:
            logger.warning("The picker shows no Steam games, because the Steam folder was not found", exc_info=True)
            steam_root = None
        found = places.device_places(steam_root, pictures=bool(self.ask.picture[0]))
        if self.ask.suggest is not None:
            found.insert(0, Place(SUGGESTIONS, "star", "Saved folders" if self.ask.saved else "Suggestions"))
        if self.ask.share:
            found.append(Place(SHARE, "share", "Network share"))
        return found

    # -- the page around the list

    def _build(self) -> None:
        self._lay_out()
        self._show_strip(
            STRIP_NOTICE, self.ask.question, (self.ask.line,), StripButton("cancel", "Cancel", self.cancel, OUTLINE)
        )
        self._add_bar()
        self._list_places()

    def _list_places(self) -> None:
        self._fill_column(
            [(place.icon, place.name, functools.partial(self.open_place, place)) for place in self.places], self._chosen()
        )

    def _chosen(self) -> int:
        return self.places.index(self.place) if self.place is not None else -1

    def _draw(self) -> None:
        self._drawing()

    def _fit(self) -> None:
        if self._form is not None and not self._typing():
            self._form.store()
        super()._fit()

    def _focus(self, zone: str, index: Optional[int] = None) -> None:
        while zone == ITEMS and index is not None and index >= len(self.items) and self._rest:
            self._add_rows(_BATCH)
        super()._focus(zone, index)

    # -- what is open

    def open_place(self, place: Place, *, login: bool = False) -> None:
        self.place, self.folder, self._came_from = place, None, None
        self._list_places()
        if place.kind == SUGGESTIONS:
            self._show_first_place()
        elif place.kind == FOLDER:
            self.open_folder(place.root)
        elif login or share_error(self._share):
            self._ask_for_share()
        else:
            self._open_on_share(self._share_folder())

    def open_folder(self, folder: PurePath, focus: Optional[PurePath] = None) -> None:
        """``focus`` is the folder in it that the focus goes to, on the way back."""
        if self.place is not None and self.place.kind == SHARE:
            self._open_on_share(folder, focus)
            return
        patterns = self.ask.files or self.ask.told
        try:
            listing = places.list_folder(Path(folder), patterns, MAX_PICTURES if self.ask.picture[0] else 0)
        except OSError as exc:
            self._show(functools.partial(self._draw_message, f"Furokuya cannot open this folder: {exc.strerror or exc}."), folder)
            return
        self._show_listing(folder, listing, focus)

    def _show_listing(self, folder: PurePath, listing: Listing, focus: Optional[PurePath] = None) -> None:
        self._show(functools.partial(self._draw_listing, listing, focus), folder)

    def _show(self, draw: Callable[[], None], folder: Optional[PurePath]) -> None:
        self.folder = folder
        self.zone, self.focus_index = ITEMS, 0
        self._drawing = draw
        self._stop_work()
        draw()

    def _clear(self, heading: str = "") -> None:
        """An empty right side, with a heading or the way to the open folder."""
        self._forget("rows")
        SteamOSHelper.hide_onscreen_keyboard()
        for child in self._side.winfo_children():
            child.destroy()
        self.items, self._rest, self._form, self._saver = [], [], None, None
        self._columns, self._folder_rows = [1, 1], 0
        self.note.configure(text="")
        head = ctk.CTkFrame(self._side, fg_color="transparent", height=MIN_TOUCH_TARGET)
        head.grid(row=0, column=0, sticky="ew", padx=RING_SPACE, pady=(RING_SPACE, 4))
        font = ctk.CTkFont(size=self.layout.sized(18, 16), weight="bold")
        room = self.width
        if self.folder is not None and self._can_go_up():
            back = ClearButton(
                head, text="", image=icon("back", 24), width=MIN_TOUCH_TARGET, height=MIN_TOUCH_TARGET,
                fg_color=COLOR_CANVAS, hover_color=COLOR_ELEVATION_1, command=self.go_back,
            )
            back.pack(side="left", padx=(0, 6))
            room -= MIN_TOUCH_TARGET + 6
        if self._can_save():
            room -= self._add_saver(head) + 12
        if heading or self.folder is None:
            ctk.CTkLabel(head, text=heading, font=font, height=MIN_TOUCH_TARGET).pack(side="left")
        else:
            *above, name = self._way()
            name = shortened(font, name, room)
            light = ctk.CTkFont(size=self.layout.sized(18, 16))
            before = "".join(f"{part} / " for part in above)
            while above and text_width(light, before) > room - text_width(font, name):
                above = above[1:]
                before = "… / " + "".join(f"{part} / " for part in above)
            if before:
                ctk.CTkLabel(
                    head, text=before, font=light, text_color=COLOR_TEXT_SECONDARY, height=MIN_TOUCH_TARGET
                ).pack(side="left")
            ctk.CTkLabel(head, text=name, font=font, height=MIN_TOUCH_TARGET).pack(side="left")
        self.list = FittedScrollFrame(self._side)
        self.list.grid(row=1, column=0, sticky="nsew")

    def _way(self) -> List[str]:
        """The names of the folders down to the open one, as the user knows them."""
        assert self.folder is not None
        if self.place is not None and self.place.kind == SHARE:
            share = share_settings(self._share)
            return [share["smb_server"], share["smb_share"], *self.folder.parts[1:]]
        return places.way_to(self.folder, self.places, self.place)

    def _draw_message(self, text: str, color: str = COLOR_TEXT_PRIMARY, heading: str = "") -> None:
        self._clear(heading)
        ctk.CTkLabel(
            self.list, text=text, font=ctk.CTkFont(size=self.layout.sized(17, 16)), text_color=color,
            wraplength=self.width, justify="left",
        ).pack(anchor="w", padx=RING_SPACE, pady=8)
        self._show_lake()
        self.paint()

    # -- saved folders

    def _saved(self) -> List[str]:
        return self.app.config_manager.saved_folders() if self.ask.saved else []

    def _can_save(self) -> bool:
        """Whether the open folder can be saved or removed. The places on the left need no second way to them."""
        if not self.ask.saved or self.folder is None:
            return False
        return str(self.folder) in self._saved() or all(self.folder != place.root for place in self.places if place.kind == FOLDER)

    def _add_saver(self, head: Any) -> int:
        """The button beside the way. It says what a press does now. Returns how wide it is."""
        text = _REMOVE if str(self.folder) in self._saved() else _SAVE
        font = ctk.CTkFont(size=self.layout.sized(16, 15))
        width = text_width(font, text) + 24 + 28
        self._saver = ClearButton(
            head, text=text, image=icon("star", 24), width=width, height=MIN_TOUCH_TARGET, font=font,
            fg_color=COLOR_CANVAS, hover_color=COLOR_ELEVATION_1, command=self.save_or_remove,
        )
        self._saver.pack(side="right")
        return width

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
        if self.folder is None:
            index = self.focus_index
            self._show_first_place()
            if self.items:
                self._focus(ITEMS, index)
        elif self._can_save():
            # A new one, because the other text needs another width, and with it another piece of the picture behind.
            old = self._saver
            self._add_saver(old.master)
            old.destroy()
            self._stretch()
            self.sync_hints()
        else:
            self.open_folder(self.folder)

    def _show_first_place(self, focus: Optional[PurePath] = None) -> None:
        """The saved folders. As long as there are none, what Furokuya finds by itself."""
        if self._saved():
            self._show(functools.partial(self._draw_saved, focus), None)
        else:
            self._look_for_suggestions(focus)

    def _draw_saved(self, focus: Optional[PurePath]) -> None:
        found = [Suggestion(Path(name), "" if Path(name).is_dir() else "Not found") for name in self._saved()]
        self._draw_suggestions(found, focus)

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
            zone = self.zone
            if found:
                self._show(functools.partial(self._draw_suggestions, found, focus), None)
            else:
                text = f"{self.ask.nothing} Look in one of the places on the left."
                self._show(functools.partial(self._draw_message, text), None)
            if zone != ITEMS or not found:
                self._focus(zone if zone != ITEMS else COLUMN, 1)
            return False

        self._start(work, show)

    def _draw_suggestions(self, found: List[Suggestion], focus: Optional[PurePath]) -> None:
        saved = bool(self._saved())
        self._clear("Saved folders" if saved else self.ask.suggested)
        sized = self.layout.sized
        for folder, note in found:
            *way, name = places.way_to(folder, self.places)
            press = functools.partial(self._open_suggestion, folder, found)
            row = Row(
                self.list, "folder", name, width=self.width, height=sized(86, 74), size=sized(21, 19), note=note,
                below=" / ".join(way), press=press, canvas=self.list._parent_canvas,
            )
            row.pack(anchor="w")
            self.items.append(Item(name, press, "Open", folder, row))
        more = " To find a folder here next time, open it and save it." if self.ask.saved and not saved else ""
        ctk.CTkLabel(
            self.list, text=f"Not here? Look in one of the places on the left.{more}", text_color=COLOR_TEXT_SECONDARY,
            font=ctk.CTkFont(size=sized(16, 15)), wraplength=self.width - 2 * RING_SPACE, justify="left",
        ).pack(anchor="w", padx=RING_SPACE, pady=10)
        self._show_lake()
        self._focus_path(focus)

    def _open_suggestion(self, folder: Path, found: List[Suggestion]) -> None:
        self._came_from, self._found, self._from_saved = folder, found, bool(self._saved())
        self.open_folder(folder)

    # -- a folder

    def _draw_listing(self, listing: Listing, focus: Optional[PurePath]) -> None:
        self._clear()
        assert self.folder is not None
        ask, folder = self.ask, self.folder
        at_top = self.place is not None and folder == self.place.root
        files = [functools.partial(self._add_file, file) for file in listing.files]
        folders: List[Callable[[], Optional[Item]]] = [functools.partial(self._add_folder, path) for path in listing.folders]
        if ask.picture[0]:
            self._columns = [self.layout.sized(3, 2), 5 if ask.picture[0] <= ask.picture[1] else 3]
            self._folder_rows = len(folders)
            self._rest = [*folders, *files]
        else:
            # What can be chosen comes first; archives only tell what the folder is.
            self._rest = [*files, *folders] if ask.files else [*folders, *files]
            if ask.folder and (ask.whole_place or not at_top):
                self._rest.insert(0, functools.partial(self._add_use, listing))
        if not listing.folders and not listing.files:
            empty = "This folder is empty." if ask.folder else "There is nothing to choose here."
            self._rest.append(functools.partial(self._add_text, empty))
        if listing.left_out:
            most = MAX_PICTURES if ask.picture[0] else places.MAX_LISTED
            self.note.configure(text=f"Only the {'newest' if ask.picture[0] else 'first'} {most} are shown.")
        if focus is None and ask.picture[0] and listing.files:
            focus = listing.files[0].path
        elif focus is None and listing.folders and (at_top or ask.files and not listing.files):
            # Rather look into the home folder or a drive than take all of it. A folder of games is no game either.
            focus = listing.folders[0]
        self._add_rows(_AT_ONCE)
        self._focus_path(focus)
        if ask.picture[0] and listing.files:
            self._load_pictures(listing)

    def _add_rows(self, count: int) -> None:
        for _ in range(min(count, len(self._rest))):
            item = self._rest.pop(0)()
            if item is not None:
                self.items.append(item)
        self._stretch()
        if self._rest:
            self._later("rows", 1, functools.partial(self._add_rows, _BATCH))

    def _add_use(self, listing: Listing) -> Item:
        note = self.ask.beside or (f"{places.count_text(listing.archives)} inside" if listing.archives else "")
        return self._add_row("check", "Use this folder", self.use_folder, "Use this folder", None, note=note, look=MAIN)

    def _add_folder(self, path: PurePath) -> Item:
        press = functools.partial(self.open_folder, path)
        if not self.ask.picture[0]:
            return self._add_row("folder", path.name, press, "Open", path)
        columns = self._columns[0]
        row, column = divmod(len(self.items), columns)
        gap = self.layout.sized(20, 14) - 2 * RING_SPACE
        widget = Row(
            self._grid(0), "folder", path.name, width=(self.width - (columns - 1) * (gap + 2 * RING_SPACE)) // columns,
            height=48, size=16, press=press, canvas=self.list._parent_canvas,
        )
        widget.grid(row=row, column=column, padx=(0 if column == 0 else gap, 0), sticky="w")
        return Item(path.name, press, "Open", path, widget)

    def _add_file(self, file: places.File) -> Optional[Item]:
        path = file.path
        if self.ask.picture[0]:
            press = functools.partial(self.finish, Path(path))
            columns = self._columns[1]
            row, column = divmod(len(self.items) - self._folder_rows, columns)
            gap = self.layout.sized(20, 14) - 2 * RING_SPACE
            card = PictureCard(self._grid(1), path.name, self._picture_size(), press, self.list._parent_canvas)
            card.grid(row=row, column=column, padx=(0 if column == 0 else gap, 0), pady=(0, 8), sticky="nw")
            return Item(path.name, press, "Choose", path, card)
        if not self.ask.files:
            self._add_row("archive", path.name, None, "", path, note=places.size_text(file.size), look=QUIET)
            return None
        return self._add_row("play", path.name, functools.partial(self.finish, Path(path)), "Choose this file", path)

    def _add_row(
        self, symbol: str, name: str, press: Optional[Callable[[], Any]], hint: str, path: Optional[PurePath], **style: Any
    ) -> Item:
        sized, quiet = self.layout.sized, press is None
        row = Row(
            self.list, symbol, name, width=self.width, height=sized(36, 34) if quiet else sized(60, 52),
            size=sized(16, 15) if quiet else sized(18, 17), press=press, canvas=self.list._parent_canvas, **style,
        )
        row.pack(anchor="w")
        if quiet:
            bind_tap_recursive(row, lambda: None, self.list._parent_canvas)  # a finger can still move the list
        return Item(name, press or (lambda: None), hint, path, row)

    def _add_text(self, text: str) -> None:
        ctk.CTkLabel(
            self.list, text=text, font=ctk.CTkFont(size=self.layout.sized(16, 15)), text_color=COLOR_TEXT_SECONDARY
        ).pack(anchor="w", padx=RING_SPACE, pady=10)

    # -- pictures

    def _grid(self, number: int) -> Any:
        """The frame for the folders or for the pictures."""
        frames = [child for child in self.list.winfo_children() if isinstance(child, ctk.CTkFrame)]
        needed = 1 if number == 0 or not self._folder_rows else 2
        while len(frames) < needed:
            frame = ctk.CTkFrame(self.list, fg_color="transparent")
            frame.pack(anchor="w", pady=(0, 8))
            frames.append(frame)
        return frames[needed - 1]

    def _picture_size(self) -> Tuple[int, int]:
        columns, (wide, high) = self._columns[1], self.ask.picture
        width = (self.width - (columns - 1) * self.layout.sized(20, 14)) // columns
        return width, width * high // wide

    def _load_pictures(self, listing: Listing) -> None:
        scale = self.scrim._get_widget_scaling()
        width, height = self._picture_size()
        size = (round(width * scale), round(height * scale))
        files = [Path(file.path) for file in listing.files]
        waiting: Dict[int, Any] = {}

        def show(result: Tuple[int, Any]) -> bool:
            waiting[result[0]] = result[1]
            # A picture may be loaded before its card is made.
            for index in [index for index in waiting if self._folder_rows + index < len(self.items)]:
                self.items[self._folder_rows + index].widget.show(waiting.pop(index))
            if result[0] == len(files) - 1 and waiting:
                self._add_rows(len(self._rest))
                for index, picture in waiting.items():
                    self.items[self._folder_rows + index].widget.show(picture)
            return result[0] < len(files) - 1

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

    def _draw_form(self, error: str) -> None:
        self._clear("Connect to a share on your network")
        self._form = ShareForm(
            self.list, self._share, width=self.width, compact=self.layout.compact, error=error,
            connect=self._connect, tapped=self._tapped, guest_changed=self._guest_changed,
        )
        self._form.pack(anchor="w")
        self._show_lake()
        self._list_controls(self._form.first())

    def _list_controls(self, focused: Any) -> None:
        form = self._form
        assert form is not None
        self.items = []
        for control in (control for row in form.controls() for control in row):
            name = next((key for key, entry in form.entries.items() if entry is control), "")
            if name:
                self.items.append(Item(name, functools.partial(self._type_into, control), "Type", widget=control))
            elif control is form.guest:
                self.items.append(Item("guest", control.toggle, "Turn on or off", widget=control))
            else:
                self.items.append(Item("connect", self._connect, "Connect", widget=control))
        self.focus_index = next((index for index, item in enumerate(self.items) if item.widget is focused), 0)
        self.paint()

    def _guest_changed(self) -> None:
        if self._form is not None:
            self._stretch()
            self._list_controls(self._form.guest)

    def _tapped(self, entry: Any) -> None:
        self._focus(ITEMS, next((index for index, item in enumerate(self.items) if item.widget is entry), None))

    def _type_into(self, entry: Any) -> None:
        """A starts typing. Enter in a field, which arrives here too, goes on to the next one."""
        if self._typing():
            self._stop_typing()
            self._focus(ITEMS, self.focus_index + 1)
            if self.items[self.focus_index].hint != "Type":
                return
            entry = self.items[self.focus_index].widget
        super()._type_into(entry)

    def _fields(self) -> Sequence[Any]:
        return list(self._form.entries.values()) if self._form is not None else ()

    def _connect(self) -> None:
        if self._form is not None:
            self._form.store()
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

    def can_use(self) -> bool:
        return any(item.name == "Use this folder" and item.path is None for item in self.items[:1])

    def use_folder(self) -> None:
        if self.folder is None or not self.can_use():
            return
        if self.place is not None and self.place.kind == SHARE:
            self.finish(ShareFolder(self._settings_for(self.folder)))
        else:
            self.finish(Path(self.folder))

    def close(self) -> None:
        super().close()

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
                self._show(functools.partial(self._draw_suggestions, self._found, folder), None)
        elif self.place is not None and folder == self.place.root:
            self._ask_for_share()
        else:
            self.open_folder(folder.parent, folder)

    def _focus_path(self, path: Optional[PurePath]) -> None:
        index = 0
        while path is not None:
            index = next((number for number, item in enumerate(self.items) if item.path == path), -1)
            if index >= 0 or not self._rest:
                break
            self._add_rows(_BATCH)
        self.focus_index = max(0, index)
        self.paint()

    def _rows(self) -> List[Sequence[Any]]:
        if self._form is not None:
            return list(self._form.controls())
        first = self._folder_rows
        return [*in_rows(self.items[:first], self._columns[0]), *in_rows(self.items[first:], self._columns[1])]

    def on_action(self, action: str) -> None:
        if action == ACTION_QUICK_ACTION:
            self.use_folder()
        elif action == ACTION_SEARCH:
            self.save_or_remove()
        else:
            super().on_action(action)

    def _change(self, move: int) -> None:
        if self._form is not None:
            self._form.store()
        if self.place is None and move < 0:
            self.open_place(self.places[-1])
        else:
            super()._change(move)

    # -- what shows it

    def _paint_items(self, focused: Any) -> None:
        if self._form is not None:
            self._form.paint(focused)
        else:
            super()._paint_items(focused)

    def _hints(self) -> List[Hint]:
        use = [("X", "Use this folder")] if self.can_use() else []
        target = self._target()
        if target is not None:
            use.append(("Y", _REMOVE if str(target) in self._saved() else _SAVE))
        return self._common_hints("Back" if self._can_go_up() else "Cancel", *use)


def pick_path(app: Any, ask: Ask, on_pick: Callable[[Any], None], *, host: Any = None, **start: Any) -> PathPicker:
    """Open the picker over ``host``, or return the one that is open there already."""
    target = host if host is not None else app
    for dialog in open_dialogs(app):
        if isinstance(dialog, PathPicker) and dialog.host is target and dialog.alive():
            dialog.lift()
            return dialog
    return PathPicker(app, ask, on_pick, host=host, **start)
