"""The page that adds a game to Steam: which game, under which title, and the file that starts it.

The picker comes first. This page shows what Furokuya found out about the choice, and everything on it can be changed.
"""

import functools
import logging
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

import customtkinter as ctk
from PIL import Image, ImageOps

from .. import novel_search, places, titles
from ..exceptions import SteamLiveError
from ..game_search import chosen_file
from ..novel_search import Novel, usable
from ..pictures import open_picture
from ..shortcuts_vdf import ShortcutRef
from ..vndb_scanner import VNDBScanner
from . import closing, connection_question, dialogs, jobs, steam_hiding
from .column_page import ITEMS, STRIP, Item, OverlayPage, Work
from .file_picker import new_game, pick_path, starting_file
from .icons import icon
from .furoko import titled_cover
from .look import text_width
from .novel_page import NovelPage
from .outcomes import tell
from .page_parts import OUTLINE, StripButton
from .parts import Hint
from .picker_parts import RING_SPACE, Field, Row
from .scroll_focus import FittedScrollFrame
from .steam_adding import add_while_it_runs, new_shortcut, steam_can_add
from .steam_gate import finish_steam_change, gate_steam_write, queued_message, write_in_order
from .title_page import TitlePage, ask_vndb
from .theme import COLOR_ELEVATION_1, COLOR_SUCCESS, COLOR_TEXT_PRIMARY, COLOR_TEXT_SECONDARY, STRIP_PROBLEM, STRIP_READY
from .touch import open_keyboard_on_tap

logger = logging.getLogger(__name__)

EXECUTABLE_PATTERNS = ("*.exe", "*.sh", "*.bin", "*.x86_64")
NO_PATCH = "This version doesn't require a patch"
BUSY = "Another change is still running. Try again when it has finished."
_COVER = (300, 450)
_SMALL_COVER = (232, 348)
_TYPED_MS = 600  # after the last letter VNDB is asked
_ASKING = "Asking VNDB about this title…"
_NOTHING = "VNDB found nothing for this title. Search with another name, or add the game anyway."
_CONFIRM = "Yes, this one"


def add_game(app: Any) -> None:
    """Ask for the game, then show the page."""
    _pick_game(app, lambda chosen: AddPage(app, Path(chosen)) if chosen else None)


def _pick_game(app: Any, on_pick: Any, host: Any = None) -> None:
    known = [Path(game["path"]) for game in app._all_supported_games.values() if game.get("path")]
    pick_path(app, new_game(known, EXECUTABLE_PATTERNS), on_pick, host=host)


def found_text(match: Mapping[str, Any], details: Mapping[str, Any], title: str) -> str:
    """What Furokuya knows about the visual novel that fits the title."""
    name = str(match["title"])
    known = f" as “{name}”" if _plain(name) != _plain(title) else ""
    year = str(details.get("released") or "")[:4]
    maker = ", ".join(filter(None, (str(details.get("developer") or ""), year)))
    rating = f"rated {match['rating']:.1f}" if match.get("rating") else ""
    facts = ", ".join(filter(None, (str(details.get("length_str") or ""), rating)))
    said = ". ".join(filter(None, (maker, facts[:1].upper() + facts[1:])))
    return f"Found on VNDB{known}{': ' if said else ''}{said}."


def _plain(title: str) -> str:
    return re.sub(r"\W+", "", title.casefold())


def _look_up(scanner: Any, covers: Any, match: Mapping[str, Any], work: Work) -> None:
    """For a thread: the details first, because the picture takes longer."""
    details: Optional[Dict[str, Any]] = None
    picture: Optional[Image.Image] = None
    try:
        if isinstance(scanner, VNDBScanner):
            work.results.put(("names", ask_vndb(scanner, match["vndb_id"])))
            details = scanner.load_details(match["vndb_id"])
        work.results.put(("details", details or {}))
        if work.stop.is_set():
            return
        data = covers.preview_cover(match["vndb_id"], match.get("matched_app_id"))
        if data:
            picture = open_picture(data).convert("RGB")
    except Exception:  # the game can be added without all of this
        logger.warning("Could not look up %s", match["vndb_id"], exc_info=True)
    work.results.put(("cover", picture))


def _search(scanner: Any, title: str, work: Work) -> None:
    """For a thread: the novels VNDB finds for the title, or None when it does not answer."""
    try:
        work.results.put(scanner.search_novels(title))
    except Exception:  # the game can be added without
        logger.warning("The search on VNDB failed", exc_info=True)
        work.results.put(None)


class AddPage(OverlayPage):
    """Adds the game when the user says so. It can be closed while that runs."""

    is_page = True
    any_game = True  # the user can go on to another one here

    def __init__(self, app: Any, chosen: Path, *, host: Any = None, title: str = "Add this game to Steam?"):
        super().__init__(app, host, title)
        self.folder = self.game_path = chosen
        self.title_text = ""
        self.entry_title: Any = None
        self.match: Mapping[str, Any] = {}
        self.novel: Optional[Dict[str, Any]] = None  # that the user chose. It stays when the title is changed
        self._found: Optional[Dict[str, Any]] = None  # that VNDB has under exactly this title
        self._maybe: Optional[Novel] = None  # the closest one, for the user to confirm
        self._searched = ""  # what the search on VNDB came to: _ASKING, _NOTHING or "" for no answer
        self._own_title = False  # the user typed it
        self._details: Dict[str, Any] = {}
        self._novels: Dict[str, Novel] = {}  # as VNDB has them now, by id
        self._covers: Dict[str, Optional[Image.Image]] = {}  # of the novels that were looked up
        self._starts_with = ""
        self._own_file = False
        self.no_patch = False  # the user says that this version needs none
        self.hide = False  # in Steam's own library
        self._said: Optional[Dict[str, Any]] = None  # about the game that is being added
        self._adding = False
        self.problem = ""
        self._take(chosen)
        self._build()
        self._draw()
        self._take_input()
        self._focus_next_step()
        self._look()

    # -- the game

    def _take(self, chosen: Path) -> None:
        """Another game: its title is read from the name of the folder."""
        self.game_path = chosen
        self.folder = chosen if chosen.is_dir() else chosen.parent
        self.match = self.app.non_steam_manager.match_vn_metadata(self.folder.name, chosen.name)
        self.title_text = str(self.match["title"])
        self.novel, self._own_title, self._own_file = None, False, chosen.is_file()
        self._found, self._maybe, self._searched = None, None, ""
        self.no_patch, self.hide = self._marked(), self._hidden()
        answer = self.app.config_manager.game_answers().get(str(self.folder))
        if answer and chosen.is_dir():
            self._take_answer(answer)
        self._check_file()

    def _marked(self) -> bool:
        """Whether the game is in the library already, marked as patched."""
        return any(
            game.get("no_patch_needed") and Path(str(game.get("exe_path") or "")).is_relative_to(self.folder)
            for game in self.app._all_supported_games.values()
        )

    def _hidden(self) -> bool:
        """Whether Steam has the game already and hides it."""
        return any(
            self.app.config_manager.hidden_in_steam(int(game.get("shortcut_app_id") or app_id))
            for app_id, game in self.app._all_supported_games.items()
            if game.get("is_non_steam") and Path(str(game.get("exe_path") or "")).is_relative_to(self.folder)
        )

    def _take_answer(self, answer: Mapping[str, Any]) -> None:
        """What the user said about this folder before."""
        if (file := chosen_file(answer)) is not None:
            self.game_path, self._own_file = file, True
        if (novel := usable(answer.get("novel"))) is not None:
            self.novel, self.match = novel, self.app.non_steam_manager.match_of(novel)
            self.title_text = str(novel["vn_title"])
        if isinstance(answer.get("title"), str) and answer["title"].strip():
            self.title_text, self._own_title = answer["title"], True
        self.no_patch = self.no_patch or answer.get("no_patch") is True
        self.hide = self.hide or answer.get("hide") is True

    def answer(self) -> Optional[Dict[str, Any]]:
        """What the user said that Furokuya did not find by itself."""
        said = {
            "file": str(self.game_path) if self._own_file else None, "novel": self.novel,
            "title": self.title_now() if self._own_title else None, "no_patch": self.no_patch, "hide": self.hide,
        }
        return {name: value for name, value in said.items() if value} or None

    def _check_file(self) -> bool:
        """Find the file that starts the game. False, with the problem, when there is none."""
        self.problem, self._starts_with = "", ""
        manager = self.app.non_steam_manager
        try:
            if not self.game_path.exists():
                self.problem = f"{self.game_path} is not there any more."
                return False
            found = manager.find_game_executable(self.game_path)
            if found is not None and not manager.equal_executables(self.game_path):
                self._starts_with = str(found.relative_to(self.folder)) if found.is_relative_to(self.folder) else str(found)
        except OSError as exc:
            self.problem = f"Furokuya cannot read {self.game_path}: {exc.strerror}"
            return False
        if found is None:
            self.problem = (
                f"Furokuya found nothing that starts a game in “{self.game_path.name}”. "
                "Choose the game's own folder, or the file that starts it (.exe or .sh)."
            )
        return found is not None

    def title_now(self) -> str:
        if self.entry_title is not None and self.entry_title.winfo_exists():
            self.title_text = self.entry_title.get()
        return self.title_text.strip()

    # -- the parts of the page

    def _build(self) -> None:
        self.title_now()
        self._lay_out(column=(_COVER[0], _SMALL_COVER[0]))
        self._add_bar()
        self._show_state()
        size = self._cover_size()
        self.cover = ctk.CTkLabel(self._left, text="", width=size[0], height=size[1], fg_color=COLOR_ELEVATION_1)
        self.cover.pack(padx=RING_SPACE, pady=RING_SPACE)
        self._show_cover()

    def _cover_size(self) -> Tuple[int, int]:
        return _SMALL_COVER if self.layout.compact else _COVER

    def _show_state(self) -> None:
        """On the strip: the question, what went wrong, or that Furokuya is at it."""
        if self._adding:
            self._show_strip(
                STRIP_READY, "Adding the game", ("Furokuya makes the shortcut and puts the pictures in place.",),
                StripButton("close", "Close", self.close, OUTLINE),
            )
            return
        self._show_strip(
            STRIP_PROBLEM if self.problem else STRIP_READY,
            "Not added yet" if self.problem else "Add this game to Steam?",
            (self.problem or "Furokuya makes the shortcut and puts the pictures in place.",),
            StripButton("cancel", "Cancel", self.close, OUTLINE),
            StripButton("add", "Add to Steam", self.add),
        )

    def _show_cover(self) -> None:
        size = self._cover_size()
        scale = self.scrim._get_widget_scaling()
        pixels = (round(size[0] * scale), round(size[1] * scale))
        picture = self._covers.get(str(self.match.get("vndb_id") or ""))
        shown = ImageOps.fit(picture, pixels, Image.Resampling.BICUBIC) if picture else titled_cover(self.title_now(), pixels)
        self.cover.configure(image=ctk.CTkImage(light_image=shown, dark_image=shown, size=size))

    def _draw(self) -> None:
        self.title_now()
        for child in self._side.winfo_children():
            child.destroy()
        sized = self.layout.sized
        self.list = FittedScrollFrame(self._side)
        self.list.grid(row=0, column=0, rowspan=2, sticky="nsew")
        self._line("Title in Steam", RING_SPACE)
        self.entry_title = Field(
            self.list, self.title_text, width=self.width, height=sized(64, 54), size=sized(24, 20), hint="The title of the game"
        )
        self.entry_title.pack(anchor="w", padx=RING_SPACE, pady=(2, 0))
        self.entry_title.bind("<KeyRelease>", lambda _event: self._typed(), add="+")
        open_keyboard_on_tap(self.entry_title, lambda: self._focus(ITEMS, 0))
        said = ctk.CTkFrame(self.list, fg_color="transparent")
        said.pack(anchor="w", padx=RING_SPACE, pady=(sized(16, 8), 0))
        self._check = ctk.CTkLabel(said, text="", image=icon("check", 22), width=22)
        self.lbl_match = ctk.CTkLabel(
            said, text="", font=ctk.CTkFont(size=sized(16, 15)), text_color=COLOR_TEXT_PRIMARY, justify="left",
            wraplength=self.width - 32,
        )
        self.lbl_match.pack(side="left")
        self.items = [Item("title", lambda: self._type_into(self.entry_title), "Type", widget=self.entry_title)]
        self._rows_above = ctk.CTkFrame(self.list, fg_color="transparent")
        self._rows_above.pack(anchor="w", pady=(sized(14, 6), 0))
        self._draw_rows()
        self._show_match()

    def _draw_rows(self) -> None:
        """The folder, and the file that starts the game."""
        for child in self._rows_above.winfo_children():
            child.destroy()
        del self.items[1:]
        found = self._starts_with or ("Several files could start it" if not self.problem else "No file found")
        maybe, closest = self._maybe, []
        if maybe is not None:
            made = ", ".join(filter(None, (maybe.maker, maybe.year)))
            closest = [("cover", f"Is it this one? {made}".strip(), self._title_of(maybe), _CONFIRM, functools.partial(self._use, maybe))]
        rows: Tuple[Tuple[str, str, str, str, Optional[Callable[[], Any]]], ...] = (
            *closest,
            ("cover", "Visual novel", "Choose it yourself", "Search VNDB", self.choose_novel),
            ("folder", "Folder", self._way(), "Another game" if self.any_game else "", self.choose_game if self.any_game else None),
            ("play", "Starts with", found, "Another file" if self._starts_with else "Choose a file", self.choose_file),
            ("chat", "Other titles", "From VNDB", "Choose a title", self.choose_title),
        )
        sized = self.layout.sized
        for symbol, above, name, does, press in rows:
            row = Row(
                self._rows_above, symbol, name, above=above, does=does, width=self.width, height=sized(68, 60),
                size=sized(17, 16), press=press, canvas=self.list._parent_canvas,
            )
            row.pack(anchor="w", pady=(0, sized(6, 0)))
            if press is not None:
                self.items.append(Item(does, press, does, widget=row))
        self._no_patch_row = Row(
            self._rows_above, "archive", NO_PATCH, width=self.width, height=sized(68, 60), size=sized(17, 16),
            below="For a full version, for example from another shop. Furokuya then doesn't look for a patch.",
            press=self.tick_no_patch, canvas=self.list._parent_canvas, ticked=self.no_patch,
        )
        self._no_patch_row.pack(anchor="w", pady=(0, sized(6, 0)))
        self.items.append(Item(NO_PATCH, self.tick_no_patch, "Tick or untick", widget=self._no_patch_row))
        self._hide_row = Row(
            self._rows_above, "eye", steam_hiding.HIDE, width=self.width, height=sized(68, 60), size=sized(17, 16),
            below="The game stays out of your Steam library. You play it from Furokuya.",
            press=self.tick_hide, canvas=self.list._parent_canvas, ticked=self.hide,
        )
        self._hide_row.pack(anchor="w", pady=(0, sized(6, 0)))
        self.items.append(Item(steam_hiding.HIDE, self.tick_hide, "Tick or untick", widget=self._hide_row))
        self._stretch()

    def _line(self, text: str, above: int) -> None:
        ctk.CTkLabel(
            self.list, text=text, font=ctk.CTkFont(size=self.layout.sized(16, 15)), text_color=COLOR_TEXT_SECONDARY,
            justify="left", wraplength=self.width - 32,
        ).pack(anchor="w", padx=RING_SPACE, pady=(above, 0))

    def _way(self) -> str:
        """The folders down to the game. The first ones go when there is no room for all."""
        names = places.way_to(self.folder, places.device_places())
        font = ctk.CTkFont(size=self.layout.sized(17, 16), weight="bold")
        whole = len(names)
        while len(names) > 1 and text_width(font, " / ".join(("…", *names))) > self.width - 230:
            names = names[1:]
        return " / ".join(names if len(names) == whole else ("…", *names))

    def _show_match(self) -> None:
        if not self.title_now():
            text = "The game needs a title."
        elif self.match.get("vndb_id"):
            text = found_text(self.match, self._details, self.title_now())
        elif self._maybe is not None:
            text = "Furokuya is not sure which visual novel this is. The closest one on VNDB is below."
        else:
            text = self._searched or "Furokuya does not know this title. Search VNDB for it, or add the game anyway."
        self.lbl_match.configure(text=text)
        if self.title_now() and self.match.get("vndb_id"):
            self._check.pack(side="left", padx=(0, 10), before=self.lbl_match)
        else:
            self._check.pack_forget()

    # -- the title, and what VNDB knows about it

    def _fields(self) -> Tuple[Any, ...]:
        return (self.entry_title,) if self.entry_title is not None else ()

    def _typed(self) -> None:
        before = self.title_text
        title = self.title_now()
        if self.title_text == before:
            return
        self._own_title = bool(title)
        if self.novel is None:
            self.match = self.app.non_steam_manager.match_vn_metadata(title) if title else {}
            self._details = {}
            self._found, self._searched = None, ""
            self._suggest(None)
        self._show_match()
        self._later("look", _TYPED_MS, self._look)

    def _look(self) -> None:
        """Show what is known about the novel now, and ask for the rest."""
        self._show_cover()
        novel = str(self.match.get("vndb_id") or "")
        if not novel:
            self._ask_for_title()
            return
        scanner = self.app.vndb_scanner
        if isinstance(scanner, VNDBScanner):
            self._details = scanner.stored_details(novel)
            self._show_match()
        if novel in self._covers:
            return

        def show(result: Tuple[str, Any]) -> bool:
            kind, found = result
            if kind == "cover":
                self._covers[novel] = found
            if novel == self.match.get("vndb_id"):  # else another title was typed since
                if kind == "cover":
                    self._show_cover()
                elif kind == "names":
                    self._take_names(found)
                else:
                    self._details = found
                    self._show_match()
            return kind != "cover"

        self._start(functools.partial(_look_up, scanner, self.app.cover_manager, dict(self.match)), show)

    def _ask_for_title(self) -> None:
        """The stored list has only novels with a Steam release, so search VNDB for a title it does not have."""
        title, scanner = self.title_now(), self.app.vndb_scanner
        if not title or not isinstance(scanner, VNDBScanner):
            return
        scanner.clear_offline()  # the user waits for this game
        self._searched = _ASKING
        self._show_match()

        def show(found: Optional[List[Novel]]) -> bool:
            if title != self.title_now() or self.match.get("vndb_id"):
                return False  # another title was typed since
            self._searched = _NOTHING if found == [] else ""
            novel = novel_search.named(found or [], title)
            if novel is not None:
                self._found = novel.record
                self.match = self.app.non_steam_manager.match_of(novel.record)
                self._take_names(novel)
                self._look()
            elif found:
                self._suggest(found[0])
            self._show_match()
            return False

        self._start(functools.partial(_search, scanner, title), show)

    def _suggest(self, novel: Optional[Novel]) -> None:
        """Show the row for the closest novel, or take it away. The focus stays on what it is on."""
        if novel is self._maybe:
            return
        zone, index = self.zone, self.focus_index
        name = self.items[index].name if zone == ITEMS and index < len(self.items) else ""
        self._maybe = novel
        self._draw_rows()
        if zone == ITEMS:
            index = next((at for at, item in enumerate(self.items) if item.name == name), 0)
        self._focus(zone, index)

    def _title_of(self, novel: Novel) -> str:
        return novel.title(titles.chosen(self.app.config_manager.config))

    def _take_names(self, novel: Optional[Novel]) -> None:
        """VNDB's names for the novel that fits the folder. The setting says which one is the title until the user does."""
        if novel is None:
            return
        self._novels[novel.record["vn_id"]] = novel
        if self._own_title or self.novel is not None or self._adding or self._typing():
            return
        self.title_text = self._title_of(novel)
        self.entry_title.delete(0, "end")
        self.entry_title.insert(0, self.title_text)
        self._show_match()

    # -- another title, novel, game or file

    def tick_no_patch(self) -> None:
        if not self._adding:
            self.no_patch = not self.no_patch
            self._no_patch_row.tick(self.no_patch)

    def tick_hide(self) -> None:
        def tick() -> None:
            if self.alive() and not self._adding:
                self.hide = not self.hide
                self._hide_row.tick(self.hide)

        if self._adding:
            return
        if self.hide:
            tick()
        else:
            steam_hiding.with_debugger(self.app, tick, host=self.scrim)

    def choose_title(self) -> None:
        def picked(title: str) -> None:
            if self.alive() and not self._adding:
                self.title_text, self._own_title, self.entry_title = title, True, None
                self._draw()
                self._focus_next_step()
                self._show_cover()

        novel = str(self.match.get("vndb_id") or "")
        if self._adding:
            return
        if not novel:
            self.choose_novel()
            return
        known = self._novels.get(novel)
        TitlePage(
            self.app, self.title_now(), known.names if known else titles.plain_names({**(self.novel or {}), "vn_title": self.match["title"]}),
            picked, host=self.scrim, ask=None if known else functools.partial(ask_vndb, self.app.vndb_scanner, novel),
        )

    def choose_novel(self) -> None:
        if not self._adding:
            NovelPage(self.app, self.title_now(), self._use, host=self.scrim)

    def _use(self, novel: Novel) -> None:
        """The user says that this is the novel."""
        if not self.alive() or self._adding:
            return
        self.novel = novel.record
        self.match = self.app.non_steam_manager.match_of(novel.record)
        self._details = {}
        self._found, self._maybe, self._searched = None, None, ""
        self._novels[novel.record["vn_id"]] = novel
        if not self._own_title:
            self.title_text = self._title_of(novel)
            self.entry_title = None
        self.problem = ""
        self._check_file()
        self._show_state()
        self._draw()
        self._focus_next_step()
        self._look()
        if not self._own_title and len(novel.names) > 1:
            self.choose_title()

    def choose_game(self) -> None:
        def picked(chosen: Any) -> None:
            if not chosen or not self.alive():
                return
            self._take(Path(chosen))
            self.entry_title = None
            self._details = {}
            self._show_state()
            self._draw()
            self._focus_next_step()
            self._look()

        if not self._adding:
            _pick_game(self.app, picked, host=self.scrim)

    def choose_file(self, then_add: bool = False) -> None:
        def picked(chosen: Any) -> None:
            if not self.alive():
                return
            if not chosen:
                if then_add:
                    self.say("Several files could start this game, and none was chosen.")
                return
            self.game_path, self._own_file = Path(chosen), True
            self._check_file()
            self._show_state()
            self._draw_rows()
            if then_add:
                self.add()
            else:
                self._focus(STRIP)

        if not self._adding:
            pick_path(self.app, starting_file(EXECUTABLE_PATTERNS), picked, initial=self._folder_of_files(), host=self.scrim)

    def _focus_next_step(self) -> None:
        """The button that adds the game, or the one for another game when this is none."""
        if self.problem:
            self._focus(ITEMS, 2 if self._maybe is None else 3)
        else:
            self._focus(STRIP)

    def _folder_of_files(self) -> Path:
        """Where the files are that could start the game."""
        try:
            equals = self.app.non_steam_manager.equal_executables(self.game_path)
        except OSError:
            equals = []
        return equals[0].parent if equals else self.game_path.parent if self.game_path.is_file() else self.folder

    # -- adding it

    def say(self, problem: str) -> None:
        """What keeps the game from being added now. The strip turns red."""
        self.problem, self._adding = problem, False
        self._show_state()
        self._focus(STRIP)

    def add(self) -> None:
        title = self.title_now()
        if not title:
            self.say("The game needs a title.")
            self._focus(ITEMS, 0)
            return
        # Said now: in the queue the game would only be dropped later.
        if not self._check_file():
            self.say(self.problem)
            return
        if self._busy():
            return
        # The path goes into the queue too, so the answer holds when the game is added later.
        if not self._starts_with:
            self.choose_file(then_add=True)
            return
        # A different shortcut with the same name is never replaced without asking.
        try:
            conflicts = self.app.non_steam_manager.find_same_name_shortcuts(self.game_path, title)
        except Exception as exc:
            logger.warning("Could not check for same-name shortcuts: %s", exc)
            conflicts = []
        if conflicts:
            self._ask_to_replace(title, conflicts)
        else:
            self._register(title)

    def _busy(self) -> bool:
        if jobs.busy(self.app) or jobs.closing(self.app) or getattr(self.app, "_rescan_pending", False):
            self.say(BUSY)
            return True
        return False

    def _ask_to_replace(self, title: str, conflicts: List[Dict[str, Any]]) -> None:
        # Only the one that would be replaced; the others stay.
        shown = conflicts[0]
        others = "\nOther shortcuts with this name stay as they are." if len(conflicts) > 1 else ""

        def answer(replace: bool) -> None:
            if not self.alive():
                return
            if replace:
                self._register(title, replaces=shown["ref"])
            else:
                self.say(f"Nothing changed: a different shortcut is already named “{title}”.")

        dialogs.confirm(
            self.app,
            "Replace existing shortcut?",
            f"Steam already has a shortcut named “{shown['AppName']}” that starts:\n{shown['Exe'] or '(no executable)'}\n\n"
            "When you replace it, it starts this game. Its launch options, play time, art and Proton prefix are kept.\n"
            f"When you keep it, nothing is changed, and you can use another title.{others}",
            answer,
            yes_text="Replace",
            no_text="Keep it",
            danger=True,
            host=self.scrim,
        )

    def _register(self, title: str, *, replaces: Optional[ShortcutRef] = None) -> None:
        app, game_path, novel = self.app, self.game_path, self.novel or self._found
        no_patch, hide = self.no_patch, self.hide
        file_name = Path(self._starts_with).name
        change = new_shortcut(game_path, title, novel, replaces, no_patch, hide)

        def work() -> None:
            added = jobs.on_main_thread(app, self._added)
            success, message = False, ""

            def write() -> bool:
                nonlocal success, message
                # A yes counts only for the shortcut the question named.
                success, message, _ = app.non_steam_manager.register_non_steam_game(
                    game_path=game_path, app_name=title, replace_same_name=replaces is not None, replace_target=replaces,
                    novel=novel, no_patch=no_patch, hide=hide,
                )
                return success

            try:
                write_in_order(app, change, write)
            except Exception as exc:
                logger.error("Could not add the game: %s", exc, exc_info=True)
                success, message = False, str(exc)
            added(success, message)

        def work_live() -> None:
            """Steam runs: it adds the game itself, and nothing has to be closed."""
            added, not_live = jobs.on_main_thread(app, self._added), jobs.on_main_thread(app, no_live)
            try:
                titled, waits = add_while_it_runs(app.non_steam_manager, change)
            except SteamLiveError as exc:
                logger.info("The running Steam did not add %s: %s", game_path, exc)
                not_live(str(exc))
                return
            except Exception as exc:
                logger.error("Could not add the game: %s", exc, exc_info=True)
                added(False, str(exc))
                return
            message = f"Added '{title}' to Steam."
            if not titled:
                message += f" Steam calls it '{file_name}'"
                message += " until Steam has been closed once." if waits else ". You can rename it there."
            elif waits:
                message += " Its icon is there once Steam has been closed."
            added(True, message)

        def no_live(why: str) -> None:
            self._adding = False
            if self.alive():
                self._show_state()
                self._focus(STRIP)
                gate(why)
            else:
                self._added(False, f"{why} Add it again.")

        def start(work: Callable[[], None] = work) -> None:
            # Closed while Furokuya waited for Steam to exit: nothing is added.
            if not self.alive() or self._busy():
                return
            self.problem, self._adding, self._said = "", True, self.answer()
            self._show_state()
            self._focus(STRIP)
            self.scrim.update_idletasks()
            # Through the app's mutation guard: one Steam write at a time, a second click is ignored.
            app._job_text = f"Adding '{title}' to Steam…"
            app._start_mutation(work)

        def queued(entry: Mapping[str, Any]) -> None:
            app.config_manager.note_game_answer(self.folder, self.answer())
            self.close()
            app.lbl_status.configure(text=queued_message(entry), text_color=COLOR_SUCCESS)

        def gate(why: str = "") -> None:
            gate_steam_write(
                app, change, start, action="Adding this shortcut", on_queued=queued, on_cancel=self._not_added, host=self.scrim,
                why=why,
            )

        def go() -> None:
            if not self.alive():
                return
            if replaces is None and steam_can_add(app, change):
                start(work_live)
            else:
                gate("A shortcut can start another game only once Steam has been closed." if replaces is not None else "")

        connection_question.before_change(app, go, host=self.scrim)

    def _not_added(self) -> None:
        if self.alive():
            self.say("Steam is running, so the game was not added.")

    def _added(self, success: bool, message: str) -> None:
        """The user may have closed this page meanwhile."""
        app = self.app
        try:
            if success:
                app.config_manager.note_game_answer(self.folder, self._said)
                tell(app, None, "Add to Steam", message, worked=True)
                self.close()
                # Game actions wait for the rescan that shows the new shortcut.
                jobs.expect_rescan(app, (f"✅ {message}", COLOR_SUCCESS))
                app.refresh_data()
            else:
                closing.keep_open(app)
                text = f"The game was not added: {message}"
                tell(app, functools.partial(self.say, text) if self.alive() else None, "Add to Steam", text, worked=False)
        finally:
            finish_steam_change(app)

    # -- moving

    def go_back(self) -> None:
        self.close()

    def _hints(self) -> List[Hint]:
        return self._common_hints("Close" if self._adding else "Cancel")
