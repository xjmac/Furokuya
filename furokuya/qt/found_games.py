"""The page with the games in the user's folders that are not in Steam yet. The ticked ones are added."""

from __future__ import annotations

import functools
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from PIL import Image

from .. import game_search, novel_search, steam_guard, titles
from ..cover_art_manager import DOWNLOAD_POOL_SIZE
from ..exceptions import SteamLiveError
from ..pictures import open_picture
from . import closing, connection_question, jobs
from .add_page import BUSY, AddPage, Game, add_game
from .column_page import OUTLINE, STRIP, Hint, Item, StripButton, Work
from .cover_page import CoverPage
from .look import Font, line_height, wrapped
from .outcomes import tell
from .page_look import RING_SPACE, button_width, row
from .steam_adding import add_while_it_runs, new_shortcut, steam_can_add
from .steam_gate import finish_steam_change, gate_steam_write, write_in_order
from .theme import COLOR_ERROR, COLOR_SUCCESS, COLOR_TEXT_PRIMARY, STRIP_PROBLEM, STRIP_READY

logger = logging.getLogger(__name__)

MOST_SHOWN = 200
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
    key: str = ""  # of its row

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
    def load(novel: novel_search.Novel) -> None:
        if work.stop.is_set():
            return
        try:
            data = covers.small_vndb_cover(novel.image)
            if data:
                work.results.put(("cover", (novel.record["vn_id"], open_picture(data).convert("RGB"))))
        except Exception:
            logger.warning("Could not load the cover of %s", novel.record["vn_id"], exc_info=True)

    # The covers that are known load while the other names are still asked for.
    with ThreadPoolExecutor(max_workers=DOWNLOAD_POOL_SIZE) as pool:
        novels = scanner.novels_with(list(dict.fromkeys(vn_id for _each, vn_id in found if vn_id)))
        work.results.put(("names", list(novels)))
        for known in novels:
            pool.submit(load, known)
        for each in [each for each, vn_id in found if not vn_id][:MOST_ASKED]:
            if work.stop.is_set():
                return
            name = manager.clean_folder_name(each.game.folder.name)
            answer = scanner.search_novels(name)
            if answer is None:
                break
            novel = novel_search.named(answer, name)
            if novel is not None:
                work.results.put(("novel", (each, novel)))
                pool.submit(load, novel)


class ChangePage(AddPage):
    """Title, novel and starting file of one game that was found. What is saved also counts for the next search."""

    any_game = False

    def __init__(self, app: Any, found: Found, on_save: Callable[[], None], on_no_game: Callable[[], None]) -> None:
        self.found, self._on_save, self._on_no_game = found, on_save, on_no_game
        self.guess = found.file or found.game.files[0].parent
        super().__init__(app, found.game.folder, "Is this right?")

    def _taken(self, game: Game) -> bool:
        """The search knows all of it already, apart from what the user said before."""
        found, answer = self.found, self.app.config_manager.game_answers().get(str(self.found.game.folder), {})
        self.novel, self.match, self.title_text = found.novel, found.match, found.title
        self._own_title = isinstance(answer.get("title"), str) and bool(answer["title"].strip())
        self.no_patch, self.hide = found.no_patch, found.hide
        super()._taken(game._replace(answer={}))
        return False

    def _show_state(self) -> None:
        self._show_strip(
            STRIP_PROBLEM if self.problem else STRIP_READY,
            "Not saved yet" if self.problem else "Is this right?",
            (self.problem or "Furokuya remembers what you change here.",),
            StripButton("cancel", "Cancel", self.close, OUTLINE),
            StripButton("no_game", "Not a game", self.no_game, OUTLINE),
            StripButton("save", "Save", self.add),
        )

    def _add_checked(self, title: str) -> None:
        if self.problem:
            self.refuse(self.problem)
        elif not self.starts_with():
            self.choose_file(then_add=True)
        else:
            found = self.found
            found.title, found.match, found.novel = title, self.match, self.novel or self._found
            found.no_patch, found.hide, found.file = self.no_patch, self.hide, self.files.found
            self.app.config_manager.note_game_answer(found.game.folder, self.answer())
            self.close()
            self._on_save()

    def no_game(self) -> None:
        self.app.config_manager.note_game_answer(self.found.game.folder, {"no_game": True})
        self.close()
        self._on_no_game()


class FoundGamesPage(CoverPage):
    """Looks for the games while it is open. It can be closed while the ticked ones are added."""

    is_page = True
    large = False

    def __init__(self, app: Any) -> None:
        super().__init__(app, "Games that are not in Steam yet")
        self.found: List[Found] = []
        self._gone: List[str] = []
        self._cut = ""
        self._looking, self._adding = True, ""
        self.problem = ""
        self._count = 0  # of all that were found, to tell their rows apart
        self._covers: Dict[str, Image.Image] = {}  # by the id of the novel
        self.open()
        self._focus(STRIP)
        self._look()

    # -- the parts of the page

    def _build(self) -> None:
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
        buttons = [close, StripButton("other", "Another game", self.other_game, OUTLINE)]
        if ticked and not self._looking:
            buttons.append(StripButton("add", f"Add {count_of(ticked)}", self.add))
        self._show_strip(
            STRIP_PROBLEM if self.problem else STRIP_READY, "Not all were added" if self.problem else head,
            (WHAT if count else "",), *buttons,
        )

    def notice(self) -> str:
        """Above the list and not on the strip, where three buttons leave little room."""
        if self._adding:
            return ""
        gone = f"Not there now: {', '.join(self._gone)}. Is the card or drive connected?" if self._gone else ""
        nothing = "" if self._looking or self.found else (
            "All the games in your folders are in Steam already, or Furokuya did not recognize them. "
            "You can change the folders in the settings."
        )
        return "\n".join(filter(None, (self.problem, gone, self._cut, nothing)))

    def _show_again(self) -> None:
        """The strip has other words or buttons, and some games too. The focus and the list stay where they are."""
        last = self.zone == STRIP and self.focus_index == len(self.buttons) - 1
        self._show_state()
        self._draw()
        self._focus(self.zone, None if last else self.focus_index, show=False)

    def _draw(self) -> None:
        self._begin()
        self._draw_notice()
        high = self.layout.sized(94, 80) + 2 * RING_SPACE
        size = self.layout.sized(17, 16)
        wide = button_width("Change", size)
        for at, each in enumerate(self.found):
            tick, change = functools.partial(self.tick, each), functools.partial(self.change, each)
            row_key = self._put("row", high, functools.partial(self._row_of, each), key=f"game {each.key}", y=at * high,
                                width=self.width + 2 * RING_SPACE - wide - 4)
            button = self._put("button", high, lambda: {"text": "Change", "size": size, "look": "plain"}, key=f"change {each.key}",
                               x=self.width + 2 * RING_SPACE - wide, y=at * high, width=wide)
            self.items += [Item(row_key, "tick", tick, "Tick or untick"), Item(button, "change", change, "Change")]
        self._end(moving=True)

    def _draw_notice(self) -> None:
        text = self.notice()
        if not text:
            self._end_above(0)
            return
        font, color = Font(self.layout.sized(17, 16)), COLOR_ERROR if self.problem else COLOR_TEXT_PRIMARY
        lines, high = [line for part in text.split("\n") for line in wrapped(font, part, self.width)], line_height(font)
        self._put_above("text", len(lines) * high, lambda: {
            "text": "\n".join(lines), "size": font.size, "color": color, "bold": False, "line": high,
        }, key="notice", x=RING_SPACE, y=RING_SPACE)
        self._end_above(RING_SPACE + len(lines) * high + 12)

    def _row_of(self, each: Found) -> Dict[str, Any]:
        sized, thumb, novel = self.layout.sized, self._thumb(), str(each.match.get("vndb_id") or "")
        wide = self.width - button_width("Change", sized(17, 16)) - 4
        return row(
            "cover", each.title, width=wide, size=sized(20, 18), below=each.about(), sign=thumb[0], ticked=each.ticked,
            picture=self._small(novel, self._covers.get(novel)), picture_size=thumb,
        )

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
            self._count += 1
            value.key = str(self._count)
            self.found.append(value)
        elif kind == "failed":
            self.problem = "The search stopped early. The log says why."
        elif kind == "walked":
            self._looking = False
            self._gone, self._cut = value
        elif kind == "names":
            self._take_names(value)
        elif kind == "novel":
            self._take_novel(*value)
        elif kind == "cover":
            self._covers[value[0]] = value[1]
        return kind != "end"

    def _results_taken(self) -> None:
        """Once for all the results that came together."""
        self._show_again()

    def _title_of(self, novel: novel_search.Novel) -> str:
        return novel.title(titles.chosen(self.app.config_manager.config))

    def _take_names(self, novels: Sequence[novel_search.Novel]) -> None:
        """The titles by the setting, for the games the user gave none."""
        wanted = {novel.record["vn_id"]: self._title_of(novel) for novel in novels}
        for each in self.found:
            title = wanted.get(str(each.match.get("vndb_id") or ""))
            if title and not (each.named or each.touched or self._adding):
                each.title = title

    def _take_novel(self, each: Found, novel: novel_search.Novel) -> None:
        """VNDB knows the name of a game that Furokuya did not."""
        if each.touched or each not in self.found or self._adding:
            return
        each.novel, each.match = novel.record, self.app.non_steam_manager.match_of(novel.record)
        each.ticked = each.file is not None
        if not each.named:
            each.title = self._title_of(novel)

    # -- what the user does with a game

    def tick(self, each: Found) -> None:
        if self._adding:
            return
        if each.file is None:
            self.change(each)
            return
        each.ticked, each.touched, self.problem = not each.ticked, True, ""
        self._show_again()

    def change(self, each: Found) -> None:
        if self._adding:
            return

        def saved() -> None:
            each.ticked, each.problem = True, ""
            self.problem = ""
            self._show_again()

        def no_game() -> None:
            self.found = [one for one in self.found if one is not each]
            self._show_again()

        each.touched = True
        ChangePage(self.app, each, saved, no_game)

    def other_game(self) -> None:
        self.close()
        add_game(self.app)

    # -- adding them

    def refuse(self, problem: str) -> None:
        self.problem, self._adding = problem, ""
        self._show_state()
        self._draw()
        self._focus(STRIP)

    def blocked(self) -> bool:
        app = self.app
        return jobs.busy(app) or jobs.closing(app) or bool(getattr(app, "_rescan_pending", False))

    def add(self) -> None:
        chosen = [each for each in self.found if each.ticked and each.file is not None]
        if self._adding or not chosen:
            return
        if self.blocked():
            self.refuse(BUSY)
            return
        batch = _Batch(self, chosen)

        def go() -> None:
            if not self.alive():
                return
            if steam_can_add(self.app, batch.changes[0]):
                batch.start(live=True)
            else:
                batch.gate()

        connection_question.before_change(self.app, go)

    def progress(self, at: int, count: int) -> None:
        if self.alive():
            self._adding = f"Adding {at} of {count}"
            self._show_state()
            self._draw()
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
        self.found = [each for each in self.found if each not in added and each not in waiting]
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
            tell(app, functools.partial(self.refuse, text) if self.alive() else None, "Add to Steam", text, worked=False)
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
            jobs.over(self.app)  # Steam may be closed by now, and then the rest starts at once
            self.gate()
        else:
            self._finish(CLOSED if self.rest else "")

    def gate(self) -> None:
        """Steam has to be closed for the ones that are left."""
        def queued(_entry: Mapping[str, Any]) -> None:
            self.waiting, self.rest = self.rest, []
            self._finish("")

        gate_steam_write(
            self.app, self.changes[0], self.start, more=self.changes[1:], on_queued=queued,
            action="Adding these games" if len(self.rest) > 1 else "Adding this shortcut",
            on_cancel=lambda: self._finish("Steam is running, so nothing more was added." if self.added else NOT_CLOSED),
        )

    def _finish(self, stopped: str) -> None:
        try:
            self.page.done(self.added, self.waiting, self.failed, self.untitled, stopped)
        finally:
            finish_steam_change(self.app)
