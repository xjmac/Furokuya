"""The page that adds a game to Steam: which game, under which title, and the file that starts it.

The picker comes first. This page shows what Furokuya found out about the choice, and everything on it can be changed.
A folder on a network drive may take long to answer, so it is read in a thread while the page is open already.
"""

from __future__ import annotations

import functools
import logging
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, NamedTuple, Optional, Sequence, Tuple

from PIL import Image

from .. import novel_search, places, titles
from ..exceptions import SteamLiveError
from ..game_search import chosen_file
from ..novel_search import Novel, usable
from ..pictures import open_picture
from ..shortcuts_vdf import ShortcutRef
from ..vndb_scanner import VNDBScanner
from . import closing, connection_question, dialogs, jobs, steam_hiding
from .column_page import ITEMS, OUTLINE, STRIP, Hint, Item, StripButton, Work
from .cover_page import CoverPage
from .file_picker import new_game, pick_path, starting_file
from .look import Font, line_height, text_width, wrapped
from .novel_page import NovelPage
from .outcomes import tell
from .page_look import CARD, PLAIN, RING_SPACE, row
from .steam_adding import add_while_it_runs, new_shortcut, steam_can_add
from .steam_gate import finish_steam_change, gate_steam_write, queued_message, write_in_order
from .theme import COLOR_SUCCESS, COLOR_TEXT_SECONDARY, STRIP_PROBLEM, STRIP_READY
from .title_page import TitlePage, ask_vndb

logger = logging.getLogger(__name__)

EXECUTABLE_PATTERNS = ("*.exe", "*.sh", "*.bin", "*.x86_64")
NO_PATCH = "This version doesn't require a patch"
BUSY = "Another change is still running. Try again when it has finished."
_FIELD = "title"
_TYPED_MS = 600  # after the last letter VNDB is asked
_PATIENCE_MS = 200  # most folders are read before that
_ASKING = "Asking VNDB about this title…"
_NOTHING = "VNDB found nothing for this title. Search with another name, or add the game anyway."
_CONFIRM = "Yes, this one"
_SLOW = "Looking at the folder of the game…"
_FOLDER = "row folder"  # the key of this row


def add_game(app: Any) -> None:
    """Ask for the game, then show the page."""
    _pick_game(app, lambda chosen: AddPage(app, Path(chosen)) if chosen else None)


def _pick_game(app: Any, on_pick: Callable[[Any], Any], over: Any = None) -> None:
    known = [Path(game["path"]) for game in app._all_supported_games.values() if game.get("path")]
    pick_path(app, new_game(known, EXECUTABLE_PATTERNS), on_pick, over=over)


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


class Files(NamedTuple):
    """What is in the folder of the game."""

    found: Optional[Path]  # starts it, or is one of several that could
    equal: List[Path]  # when several could start it
    problem: str
    same_name: Sequence[Mapping[str, Any]] = ()  # shortcuts in Steam with the title that was asked about


class Game(NamedTuple):
    """What is known about a choice at first."""

    folder: Path
    path: Path  # what was chosen, or the file the user chose for this folder before
    own_file: bool
    match: Mapping[str, Any]
    answer: Mapping[str, Any]  # what the user said about this folder before
    files: Files


def _look_for_files(manager: Any, path: Path, title: str = "") -> Files:
    """For a thread: the file that starts the game, or the problem when there is none, and who has the title already."""
    try:
        if not path.exists():
            return Files(None, [], f"{path} is not there any more.")
        found = manager.find_game_executable(path)
        equal = list(manager.equal_executables(path)) if found is not None else []
    except OSError as exc:
        return Files(None, [], f"Furokuya cannot read {path}: {exc.strerror}")
    problem = "" if found is not None else (
        f"Furokuya found nothing that starts a game in “{path.name}”. "
        "Choose the game's own folder, or the file that starts it (.exe or .sh)."
    )
    same_name: Sequence[Mapping[str, Any]] = ()
    if title and found is not None:
        try:
            same_name = manager.find_same_name_shortcuts(path, title)
        except Exception as exc:
            logger.warning("Could not check for same-name shortcuts: %s", exc)
    return Files(found, equal, problem, same_name)


def _look_at(manager: Any, chosen: Path, answers: Mapping[str, Any], guess: Optional[Path]) -> Game:
    """For a thread: the title is read from the name of the folder. ``guess`` starts the game if the user said nothing else."""
    is_folder = chosen.is_dir()
    folder = chosen if is_folder else chosen.parent
    answer = answers.get(str(folder)) if is_folder else None
    file = chosen_file(answer) if answer else None
    path = file or guess or chosen
    return Game(
        folder, path, file is not None or chosen.is_file(), manager.match_vn_metadata(folder.name, chosen.name), answer or {},
        _look_for_files(manager, path),
    )


def _look_up(scanner: Any, covers: Any, match: Mapping[str, Any], work: Work) -> None:
    """For a thread: the details first, because the picture takes longer."""
    details: Optional[Dict[str, Any]] = None
    picture: Optional[Image.Image] = None
    try:
        if isinstance(scanner, VNDBScanner):
            work.results.put(("details", scanner.stored_details(match["vndb_id"])))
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


class AddPage(CoverPage):
    """Adds the game when the user says so. It can be closed while that runs."""

    is_page = True
    any_game = True  # the user can go on to another one here
    head = 0
    guess: Optional[Path] = None  # the file that starts it, when that was found out before

    def __init__(self, app: Any, chosen: Path, title: str = "Add this game to Steam?") -> None:
        super().__init__(app, title)
        self.folder = self.game_path = chosen
        self.title_text = ""
        self.match: Mapping[str, Any] = {}
        self.novel: Optional[Dict[str, Any]] = None  # that the user chose. It stays when the title is changed
        self._found: Optional[Dict[str, Any]] = None  # that VNDB has under exactly this title
        self._maybe: Optional[Novel] = None  # the closest one, for the user to confirm
        self._searched = ""  # what the search on VNDB came to: _ASKING, _NOTHING or "" for no answer
        self._own_title = False  # the user typed it
        self._details: Mapping[str, Any] = {}
        self._novels: Dict[str, Novel] = {}  # as VNDB has them now, by id
        self._covers: Dict[str, Optional[Image.Image]] = {}  # of the novels that were looked up
        self._drives: List[places.Place] = []
        self.files = Files(None, [], "")
        self._own_file = False
        self._reading = False  # the folder of this game was not looked at yet
        self._after_reading: List[Callable[[], None]] = []  # what the user did meanwhile that needs it
        self._slow = False  # it takes so long that the page says so
        self.no_patch = False  # the user says that this version needs none
        self.hide = False  # in Steam's own library
        self._said: Optional[Dict[str, Any]] = None  # about the game that is being added
        self._adding = False
        self.problem = ""
        self._led = True  # the focus is where the page put it, and goes along to the next step
        self._take(chosen)
        self.open()
        self._focus_next_step()
        self._look_for_drives()

    # -- the game

    def _take(self, chosen: Path) -> None:
        """Another game. What is in its folder comes from a thread."""
        self.game_path = self.folder = chosen
        named = chosen.parent if chosen.suffix.lower() in (".exe", ".sh", ".bin", ".x86_64") else chosen
        self.title_text = self.app.non_steam_manager.clean_folder_name(named.name) or named.name
        self.match, self._details = {}, {}
        self.novel, self._own_title, self._own_file = None, False, False
        self._found, self._maybe, self._searched = None, None, ""
        self.no_patch, self.hide, self._reading, self._after_reading = False, False, True, []
        self.files, self.problem = Files(None, [], ""), ""
        self._stop_work("novel")
        manager, answers, guess = self.app.non_steam_manager, self.app.config_manager.game_answers(), self.guess

        def work(mine: Work) -> None:
            try:
                mine.results.put(_look_at(manager, chosen, answers, guess))
            except Exception as exc:
                logger.error("Could not look at %s", chosen, exc_info=True)
                problem = f"Furokuya cannot read {chosen}: {getattr(exc, 'strerror', None) or exc}"
                mine.results.put(Game(chosen, chosen, False, {"title": self.title_text}, {}, Files(None, [], problem)))

        self._start(work, self._taken, "files")
        self._later("patience", _PATIENCE_MS, self._say_it_takes_long)

    def _taken(self, game: Game) -> bool:
        """The folder was looked at. What the user did meanwhile stays."""
        self._reading = False
        self.folder, self.game_path, self._own_file = game.folder, game.path, game.own_file
        if self.novel is None and not self._own_title:
            self.match, self.title_text = game.match, str(game.match["title"])
            self._take_answer(game.answer)
        self.no_patch = self.no_patch or self._marked() or game.answer.get("no_patch") is True
        self.hide = self.hide or self._hidden() or game.answer.get("hide") is True
        self._take_files(game.files)
        self.view.fieldSet.emit(_FIELD)
        self._look()
        waiting, self._after_reading = self._after_reading, []
        for call in waiting:
            call()
        return False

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
        """The novel and the title the user gave this folder before."""
        if (novel := usable(answer.get("novel"))) is not None:
            self.novel, self.match = novel, self.app.non_steam_manager.match_of(novel)
            self.title_text = str(novel["vn_title"])
        if isinstance(answer.get("title"), str) and answer["title"].strip():
            self.title_text, self._own_title = answer["title"], True

    def answer(self) -> Optional[Dict[str, Any]]:
        """What the user said that Furokuya did not find by itself."""
        said = {
            "file": str(self.game_path) if self._own_file else None, "novel": self.novel,
            "title": self.title_now() if self._own_title else None, "no_patch": self.no_patch, "hide": self.hide,
        }
        return {name: value for name, value in said.items() if value} or None

    def _take_files(self, files: Files) -> None:
        self._forget("patience")
        self._slow = False
        self.files, self.problem = files, files.problem
        self._show_state()
        self._draw()
        if self._led and not self.typing:
            self._focus_next_step()
        else:
            self._focus(self.zone, self.focus_index, show=False)

    def _check_file(self, then: Callable[[], None], title: str = "") -> None:
        """Look for the file that starts the game, then go on. What the page says about it is right by then.

        With ``title`` it is looked up too who has that title in Steam.
        """
        manager, path = self.app.non_steam_manager, self.game_path

        def work(mine: Work) -> None:
            try:
                mine.results.put(_look_for_files(manager, path, title))
            except Exception as exc:
                logger.error("Could not look at %s", path, exc_info=True)
                mine.results.put(Files(None, [], f"Furokuya cannot read {path}: {exc}"))

        def show(files: Files) -> bool:
            self._take_files(files)
            then()
            return False

        self._start(work, show, "files")
        self._later("patience", _PATIENCE_MS, self._say_it_takes_long)

    def _say_it_takes_long(self) -> None:
        self._slow = True
        self.say(_SLOW)

    def starts_with(self) -> str:
        """The file that starts the game, as far as that is clear."""
        found = self.files.found
        if found is None or self.files.equal:
            return ""
        return str(found.relative_to(self.folder)) if found.is_relative_to(self.folder) else str(found)

    def title_now(self) -> str:
        return self.title_text.strip()

    def _look_for_drives(self) -> None:
        """What the drives are called. One that does not answer must not stop the window."""
        def work(mine: Work) -> None:
            try:
                mine.results.put(places.device_places())
            except OSError:
                mine.results.put([])

        def show(found: List[places.Place]) -> bool:
            self._drives = found
            self._draw_again()
            return False

        self._start(work, show, "places")

    # -- the parts of the page

    def _build(self) -> None:
        self._show_state()
        self._show_cover()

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
        self._show_large(self._covers.get(str(self.match.get("vndb_id") or "")), self.title_now())

    def _draw(self) -> None:
        sized = self.layout.sized
        self._begin()
        if self._slow:
            self.say(_SLOW)
        self._put_text("Title in Steam", size=sized(16, 15), color=COLOR_TEXT_SECONDARY, above=RING_SPACE)
        self._put("field", sized(64, 54) + 2 * RING_SPACE, lambda: {
            "hint": "The title of the game", "size": sized(24, 20), "secret": False, "can": True,
        }, key=_FIELD, y=self._next + 2 - RING_SPACE)
        self.items.append(Item(_FIELD, _FIELD, lambda: self._type_or_stop(_FIELD), "Type"))
        self._draw_match()
        self._draw_rows()
        self._end()

    def _draw_match(self) -> None:
        """What is known about the novel, with a tick when it is clear which one it is."""
        sized = self.layout.sized
        text, room = self._match_text(), self.width - 32
        known = bool(self.title_now() and self.match.get("vndb_id"))
        size, top = sized(16, 15), self._next - RING_SPACE + sized(16, 8)
        high = len(wrapped(Font(size), text, room)) * line_height(Font(size))
        if known:
            self._put("icon", 22, lambda: {"icon": "check", "size": 22}, key="known", x=RING_SPACE, y=top + (high - 22) // 2, width=22)
        self._put_text(text, size=size, x=RING_SPACE + (32 if known else 0), y=top, width=room, key="match")
        self._next = top + high + sized(14, 6)

    def _match_text(self) -> str:
        if not self.title_now():
            return "The game needs a title."
        if self.match.get("vndb_id"):
            return found_text(self.match, self._details, self.title_now())
        if self._maybe is not None:
            return "Furokuya is not sure which visual novel this is. The closest one on VNDB is below."
        if self._reading:
            return ""
        return self._searched or "Furokuya does not know this title. Search VNDB for it, or add the game anyway."

    def _draw_rows(self) -> None:
        """The novel, the folder, and the file that starts the game."""
        starts = self.starts_with()
        found = starts or ("" if self._reading else "No file found" if self.problem else "Several files could start it")
        maybe = self._maybe
        if maybe is not None:
            made = ", ".join(filter(None, (maybe.maker, maybe.year)))
            self._row("closest", "cover", f"Is it this one? {made}".strip(), self._title_of(maybe), _CONFIRM, functools.partial(self._use, maybe))
        self._row("novel", "cover", "Visual novel", "Choose it yourself", "Search VNDB", self.choose_novel)
        self._row("folder", "folder", "Folder", self._path(), "Another game" if self.any_game else "", self.choose_game if self.any_game else None)
        self._row("file", "play", "Starts with", found, "Another file" if starts else "Choose a file", self.choose_file)
        self._row("titles", "chat", "Other titles", "From VNDB", "Choose a title", self.choose_title)
        self._tick(
            NO_PATCH, "archive", self.no_patch, self.tick_no_patch,
            "For a full version, for example from another shop. Furokuya then doesn't look for a patch.",
        )
        self._tick(
            steam_hiding.HIDE, "eye", self.hide, self.tick_hide, "The game stays out of your Steam library. You play it from Furokuya.",
        )

    def _row(self, key: str, symbol: str, above: str, name: str, does: str, press: Optional[Callable[[], Any]]) -> None:
        sized = self.layout.sized
        key = self._put("row", sized(68, 60) + 2 * RING_SPACE, functools.partial(
            row, symbol, name, above=above, does=does, look=PLAIN if press is not None else CARD, width=self.width, size=sized(17, 16),
        ), key=f"row {key}")
        self._next += sized(6, 0)
        if press is not None:
            self.items.append(Item(key, does, press, does))

    def _tick(self, name: str, symbol: str, ticked: bool, press: Callable[[], Any], below: str) -> None:
        sized = self.layout.sized
        key = self._put("row", sized(68, 60) + 2 * RING_SPACE, functools.partial(
            row, symbol, name, below=below, ticked=ticked, width=self.width, size=sized(17, 16),
        ), key=f"tick {name}")
        self._next += sized(6, 0)
        self.items.append(Item(key, name, press, "Tick or untick"))

    def _path(self) -> str:
        """The folders down to the game. The first ones go when there is no room for all."""
        names = places.way_to(self.folder, self._drives)
        font = Font(self.layout.sized(17, 16), bold=True)
        whole = len(names)
        while len(names) > 1 and text_width(font, " / ".join(("…", *names))) > self.width - 230:
            names = names[1:]
        return " / ".join(names if len(names) == whole else ("…", *names))

    def _draw_again(self) -> None:
        """Other words or rows. The focus stays on what it is on."""
        focused = self.focused() if self.zone == ITEMS else None
        zone, index = self.zone, self.focus_index
        self._draw()
        if focused is not None:
            index = next((at for at, item in enumerate(self.items) if item.key == focused.key), 0)
        self._focus(zone, index, show=False)

    # -- the title, and what VNDB knows about it

    def field_text(self, _key: str) -> str:
        return self.title_text

    def typed(self, _key: str, text: str) -> None:
        if text == self.title_text:
            return
        self.title_text, self._led = text, False
        title = self.title_now()
        self._own_title = bool(title)
        if self.novel is None:
            self.match = self.app.non_steam_manager.match_vn_metadata(title) if title else {}
            self._details = {}
            self._found, self._maybe, self._searched = None, None, ""
        self._draw_again()
        self._later("look", _TYPED_MS, self._look)

    def _look(self) -> None:
        """Show what is known about the novel now, and ask for the rest."""
        self._show_cover()
        novel = str(self.match.get("vndb_id") or "")
        if not novel:
            self._ask_for_title()
            return
        scanner = self.app.vndb_scanner
        if novel in self._covers:
            if isinstance(scanner, VNDBScanner):
                self._details = scanner.stored_details(novel)
                self._draw_again()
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
                    self._draw_again()
            return kind != "cover"

        self._start(functools.partial(_look_up, scanner, self.app.cover_manager, dict(self.match)), show, "novel")

    def _ask_for_title(self) -> None:
        """The stored list has only novels with a Steam release, so search VNDB for a title it does not have."""
        title, scanner = self.title_now(), self.app.vndb_scanner
        if not title or not isinstance(scanner, VNDBScanner):
            return
        scanner.clear_offline()  # the user waits for this game
        self._searched = _ASKING
        self._draw_again()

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
                self._maybe = found[0]
            self._draw_again()
            return False

        self._start(functools.partial(_search, scanner, title), show, "novel")

    def _title_of(self, novel: Novel) -> str:
        return novel.title(titles.chosen(self.app.config_manager.config))

    def _take_names(self, novel: Optional[Novel]) -> None:
        """VNDB's names for the novel that fits the folder. The setting says which one is the title until the user does."""
        if novel is None:
            return
        self._novels[novel.record["vn_id"]] = novel
        if self._own_title or self.novel is not None or self._adding or self.typing:
            return
        self._set_title(self._title_of(novel))
        self._draw_again()

    def _set_title(self, title: str) -> None:
        self.title_text = title
        self.view.fieldSet.emit(_FIELD)

    # -- another title, novel, game or file

    def tick_no_patch(self) -> None:
        if not self._adding:
            self.no_patch = not self.no_patch
            self._draw_again()

    def tick_hide(self) -> None:
        def tick() -> None:
            if self.alive() and not self._adding:
                self.hide = not self.hide
                self._draw_again()

        if self._adding:
            return
        if self.hide:
            tick()
        else:
            steam_hiding.with_debugger(self.app, tick)

    def choose_title(self) -> None:
        def picked(title: str) -> None:
            if self.alive() and not self._adding:
                self._own_title = True
                self._set_title(title)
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
            picked, ask=None if known else functools.partial(ask_vndb, self.app.vndb_scanner, novel),
        )

    def choose_novel(self) -> None:
        if not self._adding:
            NovelPage(self.app, self.title_now(), self._use)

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
            self._set_title(self._title_of(novel))
        self._led = True
        if self._reading:
            self._draw()
        else:
            self._check_file(lambda: None)
        self._focus_next_step()
        self._look()
        if not self._own_title and len(novel.names) > 1:
            self.choose_title()

    def choose_game(self) -> None:
        def picked(chosen: Any) -> None:
            if not chosen or not self.alive():
                return
            self._led = True
            self._take(Path(chosen))
            self.view.fieldSet.emit(_FIELD)
            self._show_state()
            self._draw()
            self._show_cover()
            self._focus_next_step()

        if not self._adding:
            _pick_game(self.app, picked, over=self)

    def choose_file(self, then_add: bool = False) -> None:
        def picked(chosen: Any) -> None:
            if not self.alive():
                return
            if not chosen:
                if then_add:
                    self.refuse("Several files could start this game, and none was chosen.")
                return
            if self._reading:
                self._after_reading.append(lambda: picked(chosen))
                return
            self.game_path, self._own_file, self._led = Path(chosen), True, True
            self._check_file(self.add if then_add else lambda: self._focus(STRIP))

        if not self._adding:
            pick_path(self.app, starting_file(EXECUTABLE_PATTERNS), picked, initial=self._folder_of_files(), over=self)

    def _focus_next_step(self) -> None:
        """The button that adds the game, or the one for another game when this is none."""
        if self.problem and any(item.key == _FOLDER for item in self.items):
            self._focus(ITEMS, next(at for at, item in enumerate(self.items) if item.key == _FOLDER))
        elif self.problem:
            self._focus(ITEMS, 2)
        else:
            self._focus(STRIP)

    def _folder_of_files(self) -> Path:
        """Where the files are that could start the game."""
        if self.files.equal:
            return self.files.equal[0].parent
        return self.game_path.parent if self.files.found == self.game_path else self.folder

    # -- adding it

    def refuse(self, problem: str) -> None:
        """What keeps the game from being added now. The strip turns red."""
        self.problem, self._adding = problem, False
        self._show_state()
        self._focus(STRIP)

    def add(self) -> None:
        if self._adding:
            return
        if not self.title_now():
            self.refuse("The game needs a title.")
            self._focus(ITEMS, 0)
        elif self._reading:
            self._after_reading.append(self.add)
        else:
            # Said now: in the queue the game would only be dropped later.
            title = self.title_now()
            self._check_file(lambda: self._add_checked(title), title)

    def _add_checked(self, title: str) -> None:
        if self.problem:
            self.refuse(self.problem)
            return
        if self._busy():
            return
        # The path goes into the queue too, so the answer holds when the game is added later.
        if not self.starts_with():
            self.choose_file(then_add=True)
            return
        # A different shortcut with the same name is never replaced without asking.
        if self.files.same_name:
            self._ask_to_replace(title, self.files.same_name)
        else:
            self._register(title)

    def _busy(self) -> bool:
        if jobs.busy(self.app) or jobs.closing(self.app) or getattr(self.app, "_rescan_pending", False):
            self.refuse(BUSY)
            return True
        return False

    def _ask_to_replace(self, title: str, conflicts: Sequence[Mapping[str, Any]]) -> None:
        # Only the one that would be replaced; the others stay.
        shown = conflicts[0]
        others = "\nOther shortcuts with this name stay as they are." if len(conflicts) > 1 else ""

        def answer(replace: bool) -> None:
            if not self.alive():
                return
            if replace:
                self._register(title, replaces=shown["ref"])
            else:
                self.refuse(f"Nothing changed: a different shortcut is already named “{title}”.")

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
        )

    def _register(self, title: str, *, replaces: Optional[ShortcutRef] = None) -> None:
        app, game_path, novel = self.app, self.game_path, self.novel or self._found
        no_patch, hide = self.no_patch, self.hide
        file_name = Path(self.starts_with()).name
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
                jobs.over(app)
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
            # Through the app's mutation guard: one Steam write at a time, a second click is ignored.
            app._job_text = f"Adding '{title}' to Steam…"
            app._start_mutation(work)

        def queued(entry: Mapping[str, Any]) -> None:
            app.config_manager.note_game_answer(self.folder, self.answer())
            self.close()
            app.lbl_status.configure(text=queued_message(entry), text_color=COLOR_SUCCESS)

        def gate(why: str = "") -> None:
            gate_steam_write(
                app, change, start, action="Adding this shortcut", on_queued=queued, on_cancel=self._not_added, why=why,
            )

        def go() -> None:
            if not self.alive():
                return
            if replaces is None and steam_can_add(app, change):
                start(work_live)
            else:
                gate("A shortcut can start another game only once Steam has been closed." if replaces is not None else "")

        connection_question.before_change(app, go)

    def _not_added(self) -> None:
        if self.alive():
            self.refuse("Steam is running, so the game was not added.")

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
                tell(app, functools.partial(self.refuse, text) if self.alive() else None, "Add to Steam", text, worked=False)
        finally:
            finish_steam_change(app)

    # -- moving

    def tapped(self, key: str) -> None:
        self._led = False
        super().tapped(key)

    def on_action(self, action: str) -> None:
        self._led = False
        super().on_action(action)

    def go_back(self) -> None:
        self.close()

    def _hints(self) -> List[Hint]:
        return self._common_hints("Close" if self._adding else "Cancel")


