"""Changes the Proton version of a game, on a page of its own, and takes that back."""

import functools
import logging
from pathlib import Path
from typing import Any, Callable, List, NamedTuple, Optional, cast

import customtkinter as ctk

from .. import steam_compat, steam_guard
from ..exceptions import ProtonExecutionError, SteamLiveError
from ..patch_execution import PatchExecutionEngine
from ..proton_builds import shown_name
from ..steam_compat import Setting, Tool
from ..types import GameData, LibraryGame
from . import closing, connection_question, dialogs, jobs
from .action_state import game_action_blocked
from .column_page import ITEMS, Item, OverlayPage, Work
from .page_parts import OUTLINE, StripButton
from .parts import Hint
from .picker_parts import Row
from .scroll_focus import FittedScrollFrame
from .status import STEAMS_CHOICE
from .steam_gate import CANCELLED, FAILED, QUEUED, WRITTEN_NOW, finish_steam_change, gate_steam_write, queued_message, write_in_order
from .theme import COLOR_ERROR, COLOR_SUCCESS, COLOR_TEXT_SECONDARY, STRIP_NOTICE

logger = logging.getLogger(__name__)

TITLE = "Proton version"
AT_ONCE = "It counts from the next start of the game."
AFTER_EXIT = "Steam has to close for this. Furokuya asks first."
ONCE_CLOSED = "It changes once Steam is closed, not at once."
MADE_FOR_LINUX = "If this game is made for Linux, Steam downloads its Windows version."
MORE = "Is one missing? ProtonPlus installs more, such as GE-Proton. Steam lists them after its next start."


class Place(NamedTuple):
    steam_root: Path
    app_id: str  # the one Steam knows the game by. A shortcut has its own
    library: Path
    compatdata: Path


class Choice(NamedTuple):
    setting: Setting
    tools: List[Tool]
    ran: bool  # with Proton, at least once
    when: str  # it counts
    waiting: Optional[str] = None  # the tool that was chosen before and is set once Steam is closed


def place_of(app: Any, app_id: str, game_data: LibraryGame) -> Optional[Place]:
    """Where Steam keeps what belongs to the Proton of this game. None when that is not known."""
    scanner = getattr(app, "steam_scanner", None)
    steam_root = scanner.get_steam_root() if scanner is not None else None
    if steam_root is None:
        return None
    try:
        library, steam_id = PatchExecutionEngine._proton_location(cast(GameData, game_data), app_id, steam_root)
    except ProtonExecutionError:
        return None
    return Place(Path(steam_root), steam_id, library, library / "steamapps" / "compatdata" / steam_id)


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


class ProtonPage(OverlayPage):
    """Answers with Steam's name of the tool, "" for Steam's choice, and whether that is what is set now.

    The last happens only when another one waits, which is then given up. Leaving the page changes nothing.
    """

    def __init__(
        self, app: Any, name: str, read: Callable[[], Choice], on_pick: Callable[[str, bool], None], back: Callable[[], None],
        *, host: Any = None,
    ):
        super().__init__(app, host, TITLE)
        self.name, self.on_pick, self.back = name, on_pick, back
        self.choice: Optional[Choice] = None
        self._build()
        self._draw()
        self._take_input()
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
        self._show_question()
        self._draw()
        self._focus(ITEMS, next((at for at, item in enumerate(self.items) if item.name == choice.setting.tool.lower()), 0))
        return False

    def _build(self) -> None:
        self._lay_out_wide()
        self._add_bar()
        self._show_question()

    def _show_question(self) -> None:
        choice, buttons = self.choice, [StripButton("cancel", "Cancel", self.go_back, OUTLINE)]
        if choice is not None and choice.setting.undo is not None:
            buttons.append(StripButton("undo", "Undo", functools.partial(self.choose, choice.setting.undo)))
        self._show_strip(STRIP_NOTICE, TITLE, (self.name, choice.when if choice is not None else ""), *buttons)
        new = choice is not None and not choice.ran and not choice.setting.tool
        self.note.configure(text=MADE_FOR_LINUX if new else "")

    def _draw(self) -> None:
        for child in self._side.winfo_children():
            child.destroy()
        self.items = []
        self.list = FittedScrollFrame(self._side)
        self.list.grid(row=1, column=0, sticky="nsew")
        if self.choice is None:
            self._say("Looking for Proton versions…")
        else:
            setting, tools = self.choice.setting, list(self.choice.tools)
            if setting.tool and setting.tool.lower() not in [tool.name.lower() for tool in tools]:
                tools.insert(0, Tool(setting.tool, shown_name(setting.tool)))
            for tool in (Tool("", STEAMS_CHOICE), *tools):
                self._add(tool, setting, tool in self.choice.tools or not tool.name)
            self._say(MORE)
        self._stretch()

    def _say(self, text: str) -> None:
        ctk.CTkLabel(
            self.list, text=text, font=ctk.CTkFont(size=self.layout.sized(16, 15)), text_color=COLOR_TEXT_SECONDARY,
            justify="left", anchor="w", wraplength=self.width - 20,
        ).pack(anchor="w", padx=8, pady=(8, 0))

    def _add(self, tool: Tool, setting: Setting, installed: bool) -> None:
        now = tool.name.lower() == setting.tool.lower()
        before = setting.undo is not None and tool.name.lower() == setting.undo.lower()
        note = "Set now" if now else "Set before" if before else ""
        if self.choice is not None and self.choice.waiting is not None and tool.name.lower() == self.choice.waiting.lower():
            note = "Once Steam is closed"
        if not installed:
            note = "Set now, not installed"
        sized, press = self.layout.sized, functools.partial(self.choose, tool.name)
        row = Row(
            self.list, "check" if now else "play", tool.shown, width=self.width, height=sized(60, 54), size=sized(19, 17),
            note=note, press=press, canvas=self.list._parent_canvas,
        )
        row.pack(anchor="w")
        self.items.append(Item(tool.name.lower(), press, "This one", widget=row))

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
