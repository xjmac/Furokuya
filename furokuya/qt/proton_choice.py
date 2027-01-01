"""Changes the Proton version of a game, on a page of its own, and takes that back."""

from __future__ import annotations

import functools
import logging
from pathlib import Path
from typing import Any, Callable, List, NamedTuple, Optional, Tuple

from .. import steam_compat, steam_guard
from ..exceptions import SteamLiveError
from ..proton_builds import shown_name
from ..steam_compat import Place, Setting, Tool
from ..types import LibraryGame
from . import closing, connection_question, dialogs, jobs
from .action_state import game_action_blocked
from .column_page import ITEMS, OUTLINE, ColumnPage, Hint, Item, StripButton, Work
from .game_status import STEAMS_CHOICE
from .how_it_runs import place_of
from .page_look import ONE_LINE, RING_SPACE, row
from .steam_gate import CANCELLED, FAILED, QUEUED, WRITTEN_NOW, finish_steam_change, gate_steam_write, queued_message, write_in_order
from .theme import COLOR_ERROR, COLOR_SUCCESS, COLOR_TEXT_SECONDARY, STRIP_NOTICE

logger = logging.getLogger(__name__)

TITLE = "Proton version"
AT_ONCE = "It counts from the next start of the game."
AFTER_EXIT = "Steam has to close for this. Furokuya asks first."
ONCE_CLOSED = "It changes once Steam is closed, not at once."
MADE_FOR_LINUX = "If this game is made for Linux, Steam downloads its Windows version."
MORE = "Is one missing? ProtonPlus installs more, such as GE-Proton. Steam lists them after its next start."


class Choice(NamedTuple):
    setting: Setting
    tools: List[Tool]
    ran: bool  # with Proton, at least once
    when: str  # it counts
    waiting: Optional[str] = None  # the tool that was chosen before and is set once Steam is closed


def when_it_counts(steam_root: Path) -> str:
    """When a choice counts, for the page to say before anything is chosen."""
    if not steam_guard.is_steam_running(steam_root=steam_root) or steam_compat.steam_takes_it():
        return AT_ONCE
    return ONCE_CLOSED if steam_guard.is_game_mode() else AFTER_EXIT


def change(app: Any, app_id: str, game_data: LibraryGame, back: Callable[[], None]) -> None:
    """``back`` opens the page this one was opened from."""
    place = place_of(app, app_id, game_data)
    if place is None:
        app.lbl_status.configure(text="Furokuya does not know where Steam keeps this game's settings.", text_color=COLOR_ERROR)
        return

    def read() -> Choice:
        return Choice(
            steam_compat.setting(place.steam_root, place.app_id), steam_compat.tools(place.steam_root, place.library),
            place.compatdata.is_dir(), when_it_counts(place.steam_root),
            steam_guard.pending_proton(place.app_id),
        )

    ProtonPage(app, str(game_data.get("name") or app_id), read, functools.partial(_chosen, app, place, game_data), back)


class ProtonPage(ColumnPage):
    """Answers with Steam's name of the tool, "" for Steam's choice, and whether that is what is set now.

    The last happens only when another one waits, which is then given up. Leaving the page changes nothing.
    """

    head = 0

    def __init__(
        self, app: Any, name: str, read: Callable[[], Choice], on_pick: Callable[[str, bool], None], back: Callable[[], None],
    ) -> None:
        super().__init__(app, TITLE)
        self.name, self.on_pick, self.back = name, on_pick, back
        self.choice: Optional[Choice] = None
        self.open()
        self._focus(ITEMS)

        def work(mine: Work) -> None:
            try:
                mine.results.put(read())
            except Exception as exc:
                logger.warning("Could not look for Proton versions: %s", exc, exc_info=True)
                mine.results.put(Choice(Setting("", None), [], True, ""))

        self._start(work, self._take)

    def _take(self, choice: Choice) -> bool:
        self.choice = choice
        self._build()
        self._draw()
        self._focus(ITEMS, next((at for at, item in enumerate(self.items) if item.name == choice.setting.tool.lower()), 0), glide=False)
        return False

    def _lay_out(self, column: Tuple[int, int] = (0, 0)) -> None:
        super()._lay_out(column)

    def _build(self) -> None:
        choice, buttons = self.choice, [StripButton("cancel", "Cancel", self.go_back, OUTLINE)]
        if choice is not None and choice.setting.undo is not None:
            buttons.append(StripButton("undo", "Undo", functools.partial(self.choose, choice.setting.undo)))
        self._show_strip(STRIP_NOTICE, TITLE, (self.name, choice.when if choice is not None else ""), *buttons)

    def _draw(self) -> None:
        self._begin()
        choice, size = self.choice, self.layout.sized(16, 15)
        if choice is None:
            self._put_text("Looking for Proton versions…", size=size, color=COLOR_TEXT_SECONDARY, above=8, x=8, width=self.width - 20)
        else:
            setting, tools = choice.setting, list(choice.tools)
            if setting.tool and setting.tool.lower() not in [tool.name.lower() for tool in tools]:
                tools.insert(0, Tool(setting.tool, shown_name(setting.tool)))
            for tool in (Tool("", STEAMS_CHOICE), *tools):
                self._add(tool, choice, tool in choice.tools or not tool.name)
            self._put_text(MORE, size=size, color=COLOR_TEXT_SECONDARY, above=8, x=8, width=self.width - 20, least=ONE_LINE)
        self._end()
        self.say(MADE_FOR_LINUX if choice is not None and not choice.ran and not choice.setting.tool else "")

    def _add(self, tool: Tool, choice: Choice, installed: bool) -> None:
        setting, name, sized = choice.setting, tool.name.lower(), self.layout.sized
        now = name == setting.tool.lower()
        before = setting.undo is not None and name == setting.undo.lower()
        note = "Set now" if now else "Set before" if before else ""
        if choice.waiting is not None and name == choice.waiting.lower():
            note = "Once Steam is closed"
        if not installed:
            note = "Set now, not installed"
        key = self._put("row", sized(60, 54) + 2 * RING_SPACE, functools.partial(
            row, "check" if now else "play", tool.shown, width=self.width, size=sized(19, 17), note=note,
        ), key=f"tool {name}")
        self.items.append(Item(key, name, functools.partial(self.choose, tool.name), "This one"))

    def choose(self, tool: str) -> None:
        if not self.closed:
            self.close()
            choice = self.choice
            if choice is not None and tool.lower() != (choice.setting.tool if choice.waiting is None else choice.waiting).lower():
                self.on_pick(tool, tool.lower() == choice.setting.tool.lower())

    def go_back(self) -> None:
        if not self.closed:
            self.close()
            self.back()

    def _hints(self) -> List[Hint]:
        return self._common_hints("Cancel")


def _chosen(app: Any, place: Place, game_data: LibraryGame, tool: str, is_set: bool) -> None:
    if game_action_blocked(app):
        return
    if is_set:
        steam_guard.drop_pending_proton(place.app_id)
        app.lbl_status.configure(text="The Proton version stays as it is.", text_color=COLOR_SUCCESS)
        app._remount_game_page()
        return

    def after(how: str) -> None:
        if how in (WRITTEN_NOW, QUEUED):
            app._remount_game_page()

    set_tool(app, place, str(game_data.get("name") or place.app_id), tool, after)


def set_tool(app: Any, place: Place, name: str, tool: str, after: Callable[[str], None]) -> None:
    """Have Steam start the game with this one, then call ``after`` with how that went, as ``steam_gate`` says it."""
    update = {"kind": steam_guard.KIND_PROTON, "app_id": place.app_id, "tool": tool, "app_name": name}

    def live() -> None:
        """Steam runs: it changes its setting itself, and nothing has to be closed."""
        done, not_live = jobs.on_main_thread(app, changed), jobs.on_main_thread(app, gate)
        try:
            steam_compat.tell_steam(place.steam_root, place.app_id, tool)
        except SteamLiveError as exc:
            logger.info("The running Steam did not change the Proton version of %s: %s", place.app_id, exc)
            not_live()
        except Exception as exc:
            logger.error("Could not change the Proton version of %s: %s", place.app_id, exc, exc_info=True)
            done(str(exc))
        else:
            done("")

    def closed() -> None:
        done, problem = jobs.on_main_thread(app, changed), ""

        def write() -> bool:
            steam_compat.write(place.steam_root, place.app_id, tool)
            return True

        try:
            write_in_order(app, update, write)
        except Exception as exc:
            logger.error("Could not change the Proton version of %s: %s", place.app_id, exc, exc_info=True)
            problem = str(exc)
        done(problem)

    def start(work: Callable[[], None] = closed) -> None:
        if game_action_blocked(app):
            after(CANCELLED)
            return
        jobs.announce(app, "Changing the Proton version…")
        app._start_mutation(work)

    def gate() -> None:
        app._stop_progress()
        jobs.over(app)
        ask()

    def ask() -> None:
        gate_steam_write(app, update, start, action="Changing the Proton version", on_queued=queued, on_cancel=lambda: after(CANCELLED))

    def queued(entry: Any) -> None:
        app.lbl_status.configure(text=queued_message(entry), text_color=COLOR_SUCCESS)
        after(QUEUED)

    def changed(problem: str) -> None:
        app._stop_progress()
        if problem:
            closing.keep_open(app)
            after(FAILED)  # first, so that the message is above what that shows
            app.lbl_status.configure(text=f"❌ The Proton version was not changed: {problem}", text_color=COLOR_ERROR)
            dialogs.notify(app, "Could not change the Proton version", problem, level="error")
        else:
            what = f"starts with {shown_name(tool)} from now on" if tool else "starts with the version Steam chooses again"
            app.lbl_status.configure(text=f"✅ {name} {what}.", text_color=COLOR_SUCCESS)
            after(WRITTEN_NOW)
        finish_steam_change(app)

    def go() -> None:
        if steam_guard.is_steam_running(steam_root=place.steam_root):
            start(live)
        elif game_action_blocked(app):
            after(CANCELLED)
        else:
            ask()

    connection_question.before_change(app, go)
