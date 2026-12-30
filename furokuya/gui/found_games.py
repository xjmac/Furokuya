"""The page with the games in the user's folders that are not in Steam yet. The ticked ones are added."""

import functools
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

import customtkinter as ctk
from PIL import Image

from .. import game_search, novel_search, steam_guard, titles
from ..cover_art_manager import DOWNLOAD_POOL_SIZE
from ..exceptions import SteamLiveError
from ..pictures import open_picture
from . import closing, connection_question, jobs
from .add_page import BUSY, AddPage, add_game
from .column_page import ITEMS, STRIP, Item, OverlayPage, Work
from .outcomes import tell
from .page_parts import OUTLINE, StripButton
from .parts import Hint
from .picker_parts import RING_SPACE, PageButton, Row, fitted
from .scroll_focus import FittedScrollFrame
from .steam_adding import add_while_it_runs, new_shortcut, steam_can_add
from .steam_gate import finish_steam_change, gate_steam_write, write_in_order
from .theme import COLOR_ERROR, COLOR_SUCCESS, COLOR_TEXT_PRIMARY, STRIP_PROBLEM, STRIP_READY

logger = logging.getLogger(__name__)

_THUMB = (52, 78)
_SMALL_THUMB = (44, 66)
MOST_SHOWN = 200  # each row is made of several widgets
MOST_ASKED = 60  # names that VNDB is searched for in one go
WHAT = "Tick the games you want in Steam."
CLOSED = "The rest was not added, because Furokuya or the page was closed."
NOT_CLOSED = "Steam is running, so nothing was added."


def count_of(count: int) -> str:
    return "1 game" if count == 1 else f"{count} games"


@dataclass(eq=False)
class Found:
    """A game on the page."""

    game: game_search.FoundGame
    title: str
    match: Mapping[str, Any]
    novel: Optional[Dict[str, Any]] = None  # that was chosen, or found by a search on VNDB
    file: Optional[Path] = None  # None while several could start it
    no_patch: bool = False  # the user says that this version needs none
    hide: bool = False  # in Steam's own library
    ticked: bool = False
    named: bool = False  # the user gave it this title before
    touched: bool = False  # the user ticked or changed it, so it stays as it is
    problem: str = ""  # why it was not added
    row: Any = field(default=None, repr=False)

    def about(self) -> str:
        """The line below the title."""
        if self.problem:
            return self.problem
        folder = self.game.folder
        starts = "Several files could start it" if self.file is None else (
            f"Starts with {self.file.relative_to(folder) if self.file.is_relative_to(folder) else self.file}"
        )
        parts = (
            "" if self.match.get("vndb_id") else "Not known to VNDB", starts, "Needs no patch" if self.no_patch else "",
            "Hidden in Steam" if self.hide else "",
        )
        return " · ".join(filter(None, parts))


def _found(manager: Any, game: game_search.FoundGame, answer: Mapping[str, Any]) -> Found:
    novel = novel_search.usable(answer.get("novel"))
    match = manager.match_of(novel) if novel is not None else game_search.match(manager, game)
    file = game.files[0] if len(game.files) == 1 else None
    title = answer.get("title")
    known = bool(match.get("vndb_id"))
    named = isinstance(title, str) and bool(title.strip())
    return Found(
        game, str(title if named else match["title"]), match, novel, file, ticked=known and file is not None, named=named,
        no_patch=answer.get("no_patch") is True, hide=answer.get("hide") is True,
    )


def _search(app_parts: Tuple[Any, Any, Any, Any], folders: Sequence[str], answers: Mapping[str, Any], work: Work) -> None:
    """For a thread: ``("game", Found)`` for each, ``("walked", (folders that are not there, why there may be more))``, then what VNDB knows:
    ``("names", novels)``, ``("novel", (Found, Novel))`` and ``("cover", (its id, picture))``, and ``("end", None)``."""
    steam, manager, scanner, covers = app_parts
    found: List[Found] = []
    gone: List[str] = []
    cut = ""
    begin = time.monotonic()
    try:
        gone = [folder for folder in folders if not os.path.isdir(folder)]
        known = game_search.in_steam(steam.get_installed_games())
        known |= {
            os.path.realpath(change["game_path"]) for change in steam_guard.load_pending()
            if change["kind"] == steam_guard.KIND_ADD_SHORTCUT
        }
        roots = [Path(folder) for folder in folders if folder not in gone]
        for game in game_search.find_games(roots, known, answers, work.stop):
            if len(found) == MOST_SHOWN:
                cut = f"These are the first {MOST_SHOWN} games. Add or change some, then look again for more."
                break
            found.append(_found(manager, game, answers.get(str(game.folder), {})))
            work.results.put(("game", found[-1]))
        if time.monotonic() - begin >= game_search.SECONDS:
            cut = "The search took too long and was stopped. Name folders with fewer other files in them to find the rest."
    except Exception:
        logger.error("The search for games failed", exc_info=True)
        work.results.put(("failed", None))
    work.results.put(("walked", (gone, cut)))
    try:
        _ask_vndb(manager, scanner, covers, [(each, str(each.match.get("vndb_id") or "")) for each in found], work)
    except Exception:  # the games can be added without all of this
        logger.warning("Could not ask VNDB about the games", exc_info=True)
    work.results.put(("end", None))


def _ask_vndb(manager: Any, scanner: Any, covers: Any, found: Sequence[Tuple[Found, str]], work: Work) -> None:
    """The list that comes with Furokuya has only novels that are on Steam, so ask for the other names."""
    novels = scanner.novels_with(list(dict.fromkeys(vn_id for _each, vn_id in found if vn_id)))
    work.results.put(("names", list(novels)))
    for each in [each for each, vn_id in found if not vn_id][:MOST_ASKED]:
        if work.stop.is_set():
            return
        name = manager.clean_folder_name(each.game.folder.name)
        answer = scanner.search_novels(name)
        if answer is None:
            break
        novel = novel_search.named(answer, name)
        if novel is not None:
            novels.append(novel)
            work.results.put(("novel", (each, novel)))

    def load(novel: novel_search.Novel) -> None:
        if work.stop.is_set():
            return
        try:
            data = covers.small_vndb_cover(novel.image)
            if data:
                work.results.put(("cover", (novel.record["vn_id"], open_picture(data).convert("RGB"))))
        except Exception:
            logger.warning("Could not load the cover of %s", novel.record["vn_id"], exc_info=True)

    with ThreadPoolExecutor(max_workers=DOWNLOAD_POOL_SIZE) as pool:
        list(pool.map(load, novels))


class ChangePage(AddPage):
    """Title, novel and starting file of one game that was found. What is saved also counts for the next search."""

    any_game = False

    def __init__(self, app: Any, found: Found, on_save: Callable[[], None], on_no_game: Callable[[], None], *, host: Any):
        self.found, self._on_save, self._on_no_game = found, on_save, on_no_game
        super().__init__(app, found.game.folder, host=host, title="Is this right?")

    def _take(self, chosen: Path) -> None:
        super()._take(chosen)
        files = self.found.game.files
        if not self._own_file:
            self.game_path = self.found.file or files[0].parent
        self.match, self.novel, self.title_text = self.found.match, self.found.novel, self.found.title
        self.no_patch, self.hide = self.found.no_patch, self.found.hide
        self._check_file()

    def _show_state(self) -> None:
        self._show_strip(
            STRIP_PROBLEM if self.problem else STRIP_READY,
            "Not saved yet" if self.problem else "Is this right?",
            (self.problem or "Furokuya remembers what you change here.",),
            StripButton("cancel", "Cancel", self.close, OUTLINE),
            StripButton("no_game", "Not a game", self.no_game, OUTLINE),
            StripButton("save", "Save", self.add),
        )

    def add(self) -> None:
        title = self.title_now()
        if not title:
            self.say("The game needs a title.")
            self._focus(ITEMS, 0)
        elif not self._check_file():
            self.say(self.problem)
        elif not self._starts_with:
            self.choose_file(then_add=True)
        else:
            found = self.found
            found.title, found.match, found.novel = title, self.match, self.novel or self._found
            found.no_patch, found.hide = self.no_patch, self.hide
            found.file = self.app.non_steam_manager.find_game_executable(self.game_path)
            self.app.config_manager.note_game_answer(found.game.folder, self.answer())
            self.close()
            self._on_save()

    def no_game(self) -> None:
        self.app.config_manager.note_game_answer(self.found.game.folder, {"no_game": True})
        self.close()
        self._on_no_game()


class FoundGamesPage(OverlayPage):
    """Looks for the games while it is open. It can be closed while the ticked ones are added."""

    is_page = True

    def __init__(self, app: Any, *, host: Any = None):
        super().__init__(app, host, "Games that are not in Steam yet")
        self.found: List[Found] = []
        self._gone: List[str] = []
        self._cut = ""
        self._looking, self._adding = True, ""
        self.problem = ""
        self._longer = self._changed = False  # since the page was last brought up to date
        self._covers: Dict[str, Image.Image] = {}  # by the id of the novel
        self._build()
        self._draw()
        self._take_input()
        self._focus(STRIP)
        self._look()

    # -- the parts of the page

    def _build(self) -> None:
        self._lay_out_wide()
        self.list = None  # it went with the old page
        self._add_bar()
        # Above the list and not on the strip, where three buttons leave little room.
        self._notice = ctk.CTkLabel(
            self._side, text="", font=ctk.CTkFont(size=self.layout.sized(17, 16)), justify="left", wraplength=self.width,
        )
        self._show_state()

    def _show_state(self) -> None:
        count, ticked = len(self.found), sum(each.ticked for each in self.found)
        close = StripButton("cancel", "Close" if self._adding else "Cancel", self.close, OUTLINE)
        if self._adding:
            self._show_strip(STRIP_READY, self._adding, ("Furokuya makes the shortcuts and puts the pictures in place.",), close)
            return
        if self._looking:
            head = f"Looking for games… {count} so far" if count else "Looking for games…"
        else:
            head = f"{count_of(count)} {'is' if count == 1 else 'are'} not in Steam yet" if count else "Nothing new found"
        gone = f"Not there now: {', '.join(self._gone)}. Is the card or drive connected?" if self._gone else ""
        nothing = "" if self._looking else (
            "All the games in your folders are in Steam already, or Furokuya did not recognize them. "
            "You can change the folders in the settings."
        )
        buttons = [close, StripButton("other", "Another game", self.other_game, OUTLINE)]
        if ticked and not self._looking:
            buttons.append(StripButton("add", f"Add {count_of(ticked)}", self.add))
        self._show_strip(
            STRIP_PROBLEM if self.problem else STRIP_READY, "Not all were added" if self.problem else head,
            (WHAT if count else "",), *buttons,
        )
        self._notice.configure(
            text="\n".join(filter(None, (self.problem, gone, self._cut, "" if count else nothing))),
            text_color=COLOR_ERROR if self.problem else COLOR_TEXT_PRIMARY,
        )
        if self._notice.cget("text"):
            self._notice.grid(row=0, column=0, sticky="w", padx=RING_SPACE, pady=(RING_SPACE, 12))
        else:
            self._notice.grid_remove()

    def _show_again(self) -> None:
        """The strip has other words or buttons. The focus stays where it is."""
        last = self.zone == STRIP and self.focus_index == len(self.buttons) - 1
        self._show_state()
        self._focus(self.zone, None if last else self.focus_index)

    def _draw(self) -> None:
        if self.list is not None:
            self.list.destroy()
        self.list = FittedScrollFrame(self._side)
        self.list.grid(row=1, column=0, sticky="nsew")
        self.items = []
        for each in self.found:
            self._draw_game(each)
        self._stretch()

    def _draw_game(self, each: Found) -> None:
        sized = self.layout.sized
        line = ctk.CTkFrame(self.list, fg_color="transparent")
        line.pack(anchor="w")
        tick, change = functools.partial(self.tick, each), functools.partial(self.change, each)
        button = PageButton(line, "Change", change, height=sized(94, 80), size=sized(17, 16))
        room = self.width - int(button.button.cget("width")) - 2 * RING_SPACE - 4
        each.row = Row(
            line, "cover", each.title, width=room, height=sized(94, 80), size=sized(20, 18), below=each.about(), press=tick,
            canvas=self.list._parent_canvas, sign=self._thumb()[0], ticked=each.ticked,
        )
        each.row.pack(side="left")
        button.pack(side="left", padx=(4, 0))
        self.items += [Item("tick", tick, "Tick or untick", widget=each.row), Item("change", change, "Change", widget=button)]
        self._show_cover(each)

    def _thumb(self) -> Tuple[int, int]:
        return _SMALL_THUMB if self.layout.compact else _THUMB

    def _show_cover(self, each: Found) -> None:
        picture, size = self._covers.get(str(each.match.get("vndb_id") or "")), self._thumb()
        each.row.show(None if picture is None else fitted(picture, size, self.scrim), size)

    def _rows(self) -> List[Sequence[Any]]:
        return [self.items[at:at + 2] for at in range(0, len(self.items), 2)]

    # -- the search

    def _look(self) -> None:
        app = self.app
        app.vndb_scanner.clear_offline()  # the user asks now
        parts = (app.steam_scanner, app.non_steam_manager, app.vndb_scanner, app.cover_manager)
        config = app.config_manager
        self._start(functools.partial(_search, parts, config.game_folders(), config.game_answers()), self._take_result)

    def _take_result(self, result: Tuple[str, Any]) -> bool:
        kind, value = result
        if kind == "game":
            self.found.append(value)
            self._draw_game(value)
            self._longer = self._changed = True
        elif kind == "failed":
            self.problem = "The search stopped early. The log says why."
        elif kind == "walked":
            self._looking = False
            self._gone, self._cut = value
            self._changed = True
        elif kind == "names":
            self._take_names(value)
        elif kind == "novel":
            self._take_novel(*value)
        elif kind == "cover":
            self._covers[value[0]] = value[1]
            for each in self.found:
                if each.match.get("vndb_id") == value[0]:
                    self._show_cover(each)
        return kind != "end"

    def _results_taken(self) -> None:
        """Once for all the games that came together: each time, the whole list is looked at."""
        longer, changed = self._longer, self._changed
        self._longer = self._changed = False
        if longer:
            self._stretch()
        if changed and not self._adding:
            self._show_again()

    def _tell(self, each: Found) -> None:
        """Other words on one game. The rest of the list stays as it is."""
        each.row.say(each.title, each.about())
        each.row.tick(each.ticked)
        self._show_cover(each)
        self._changed = True

    def _title_of(self, novel: novel_search.Novel) -> str:
        return novel.title(titles.chosen(self.app.config_manager.config))

    def _take_names(self, novels: Sequence[novel_search.Novel]) -> None:
        """The titles by the setting, for the games the user gave none."""
        wanted = {novel.record["vn_id"]: self._title_of(novel) for novel in novels}
        for each in self.found:
            title = wanted.get(str(each.match.get("vndb_id") or ""))
            if title and not (each.named or each.touched or self._adding):
                each.title = title
                self._tell(each)

    def _take_novel(self, each: Found, novel: novel_search.Novel) -> None:
        """VNDB knows the name of a game that Furokuya did not."""
        if each.touched or each not in self.found or self._adding:
            return
        each.novel, each.match = novel.record, self.app.non_steam_manager.match_of(novel.record)
        each.ticked = each.file is not None
        if not each.named:
            each.title = self._title_of(novel)
        self._tell(each)

    def _take_away(self, games: Sequence[Found]) -> None:
        """These are not on the page any more. The others keep their rows: making all of them again takes seconds."""
        gone = [each for each in self.found if each in games]
        self.found = [each for each in self.found if each not in gone]
        if not gone or not self.alive():
            return
        lines = [each.row.master for each in gone]
        self.items = [item for item in self.items if item.widget.master not in lines]
        for line in lines:
            line.destroy()
        self._stretch()

    # -- what the user does with a game

    def tick(self, each: Found) -> None:
        if self._adding:
            return
        if each.file is None:
            self.change(each)
            return
        each.ticked, each.touched, self.problem = not each.ticked, True, ""
        each.row.tick(each.ticked)
        self._show_again()

    def change(self, each: Found) -> None:
        if self._adding:
            return

        def saved() -> None:
            each.ticked, each.problem = True, ""
            self.problem = ""
            self._tell(each)
            self._show_again()

        def no_game() -> None:
            self._take_away([each])
            self._show_again()

        each.touched = True
        ChangePage(self.app, each, saved, no_game, host=self.scrim)

    def other_game(self) -> None:
        self.close()
        add_game(self.app)

    # -- adding them

    def say(self, problem: str) -> None:
        self.problem, self._adding = problem, ""
        self._show_state()
        self._focus(STRIP)

    def blocked(self) -> bool:
        app = self.app
        return jobs.busy(app) or jobs.closing(app) or bool(getattr(app, "_rescan_pending", False))

    def add(self) -> None:
        chosen = [each for each in self.found if each.ticked and each.file is not None]
        if self._adding or not chosen:
            return
        if self.blocked():
            self.say(BUSY)
            return
        batch = _Batch(self, chosen)

        def go() -> None:
            if not self.alive():
                return
            if steam_can_add(self.app, batch.changes[0]):
                batch.start(live=True)
            else:
                batch.gate()

        connection_question.before_change(self.app, go, host=self.scrim)

    def progress(self, at: int, count: int) -> None:
        if self.alive():
            self._adding = f"Adding {at} of {count}"
            self._show_state()
            self._focus(STRIP)

    def done(
        self, added: Sequence[Found], waiting: Sequence[Found], failed: Mapping[Found, str], untitled: bool, stopped: str
    ) -> None:
        """The user may have closed this page meanwhile. ``stopped`` is why the rest was not tried."""
        app, said = self.app, []
        if added:
            said.append(f"Added {count_of(len(added))} to Steam.")
        if untitled:
            said.append("Steam shows the name of a file as the title until it has been closed once.")
        if waiting:
            said.append(f"{count_of(len(waiting))} will be added when Steam is closed.")
        message = " ".join(said)
        self._take_away([*added, *waiting])
        for each, problem in failed.items():
            each.problem = problem
        why = stopped
        if failed:
            first, problem = next(iter(failed.items()))
            more = f" {count_of(len(failed) - 1)} more could not be added either, see the list." if len(failed) > 1 else ""
            why = " ".join(filter(None, (f"“{first.title}” was not added: {problem}{more}", stopped)))
        self._adding = ""
        if added:
            jobs.expect_rescan(app, (f"✅ {message}", COLOR_SUCCESS))
        if not why:
            tell(app, None, "Add to Steam", message, worked=True)
            self.close()
        else:
            closing.keep_open(app)
            text = f"{message} {why}".strip()
            if self.alive():
                for each in failed:
                    self._tell(each)
            tell(app, functools.partial(self.say, text) if self.alive() else None, "Add to Steam", text, worked=False)
        if added:
            app.refresh_data()

    # -- moving

    def go_back(self) -> None:
        self.close()

    def _hints(self) -> List[Hint]:
        return self._common_hints("Close" if self._adding else "Cancel")


class _Batch:
    """The games that are added in one go: by the Steam that runs, and the rest when Steam is closed."""

    def __init__(self, page: FoundGamesPage, chosen: Sequence[Found]):
        self.page, self.app = page, page.app
        self.rest = list(chosen)
        self.count = len(self.rest)
        self.changes = [
            new_shortcut(each.file, each.title, each.novel, no_patch=each.no_patch, hide=each.hide)
            for each in self.rest if each.file is not None
        ]
        self.added: List[Found] = []
        self.waiting: List[Found] = []  # in the queue, until Steam is closed
        self.failed: Dict[Found, str] = {}
        self.untitled = False  # Steam has not got the title of one of them yet

    def start(self, *, live: bool = False) -> None:
        if not self.page.alive() or self.page.blocked():
            self._finish(BUSY if self.page.alive() else CLOSED)
            return
        self.page.problem = ""
        done = self.count - len(self.rest)
        self.page.progress(done + 1, self.count)
        self.page.scrim.update_idletasks()
        app = self.app
        app._job_text = f"Adding {count_of(len(self.rest))} to Steam…"
        app._start_mutation(self._work_live if live else self._work)

    # -- on the worker thread

    def _work(self) -> None:
        """Steam is closed."""
        self._each(self._write)
        jobs.on_main_thread(self.app, self._finish)(CLOSED if self.rest else "")

    def _work_live(self) -> None:
        """Steam runs: it adds the games itself, and nothing has to be closed."""
        self._each(self._ask_steam)
        jobs.on_main_thread(self.app, self._asked)()

    def _each(self, add: Callable[[Found, Mapping[str, Any]], bool]) -> None:
        """Try all that are left. ``add`` says whether to go on: the game it was at stays for later when not."""
        games = list(zip(self.rest, self.changes))
        for each, change in games:
            jobs.on_main_thread(self.app, self.page.progress)(self.count - len(self.rest) + 1, self.count)
            try:
                problem = self._problem_with(change)
                if problem:
                    self.failed[each] = problem
                elif jobs.closing(self.app) or not add(each, change):
                    break
            except Exception as exc:
                logger.error("Could not add %s: %s", change["game_path"], exc, exc_info=True)
                self.failed[each] = str(exc)
            self.rest, self.changes = self.rest[1:], self.changes[1:]

    def _problem_with(self, change: Mapping[str, Any]) -> str:
        if not os.path.isfile(change["game_path"]):
            return "The file that starts it is not there any more."
        if self.app.non_steam_manager.find_same_name_shortcuts(Path(change["game_path"]), change["app_name"]):
            return "Steam has another game with this title. Give this one a different title."
        return ""

    def _write(self, each: Found, change: Mapping[str, Any]) -> bool:
        success, message = False, ""

        def write() -> bool:
            nonlocal success, message
            success, message, _ = self.app.non_steam_manager.register_non_steam_game(
                game_path=Path(change["game_path"]), app_name=change["app_name"], novel=change["novel"],
                no_patch=change["no_patch"], hide=change["hide"],
            )
            return success

        write_in_order(self.app, change, write)
        if success:
            self.added.append(each)
        else:
            self.failed[each] = message
        return True

    def _ask_steam(self, each: Found, change: Mapping[str, Any]) -> bool:
        if not steam_can_add(self.app, change):
            return False
        try:
            titled, _waits = add_while_it_runs(self.app.non_steam_manager, change)
        except SteamLiveError as exc:
            logger.info("The running Steam did not add %s: %s", change["game_path"], exc)
            return False
        self.untitled |= not titled
        self.added.append(each)
        return True

    # -- on the main thread

    def _asked(self) -> None:
        if self.rest and self.page.alive() and not jobs.closing(self.app):
            self.gate()
        else:
            self._finish(CLOSED if self.rest else "")

    def gate(self) -> None:
        """Steam has to be closed for the ones that are left."""
        def queued(_entry: Mapping[str, Any]) -> None:
            self.waiting, self.rest = self.rest, []
            self._finish("")

        gate_steam_write(
            self.app, self.changes[0], self.start, more=self.changes[1:], host=self.page.scrim, on_queued=queued,
            action="Adding these games" if len(self.rest) > 1 else "Adding this shortcut",
            on_cancel=lambda: self._finish("Steam is running, so nothing more was added." if self.added else NOT_CLOSED),
        )

    def _finish(self, stopped: str) -> None:
        try:
            self.page.done(self.added, self.waiting, self.failed, self.untitled, stopped)
        finally:
            finish_steam_change(self.app)
