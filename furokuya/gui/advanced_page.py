"""How one game is started: its Proton version, the Japanese language, and the launch options Steam has for it."""

import functools
import logging
from typing import Any, Callable, List, NamedTuple, Optional

import customtkinter as ctk

from .. import game_starter, steam_compat, steam_guard
from ..exceptions import SteamLiveError
from ..game_starter import JAPANESE, State
from ..proton_builds import ProtonUse, shown_name, used_by
from ..steam_launch_options import unsupported_reason
from ..types import LibraryGame
from . import closing, connection_question, dialogs, jobs, proton_choice
from .action_state import game_action_blocked
from .column_page import ITEMS, Item, OverlayPage, Work
from .page_parts import OUTLINE, StripButton
from .parts import Hint
from .picker_parts import RING_SPACE, Row, ToggleRow
from .proton_choice import Place
from .scroll_focus import FittedScrollFrame
from .status import STEAMS_CHOICE, proton_text
from .steam_gate import finish_steam_change, gate_steam_write, write_in_order
from .theme import COLOR_ERROR, COLOR_HINT_BAR, COLOR_SUCCESS, COLOR_TEXT_PRIMARY, COLOR_TEXT_SECONDARY, STRIP_PATCHED

logger = logging.getLogger(__name__)

TITLE = "Advanced settings"
PROTON, LANGUAGE, VIDEO = "Proton version", "Japanese language and time", "Fix video"
WHAT_FOR = "For garbled text, or a game that only runs on a Japanese computer"
BY_USER = "Set by you in the launch options"
COUNTS = "Changes count from the next start of the game."
NOT_IN_FLATPAK = "Not possible with the Flatpak version of Steam"


class Found(NamedTuple):
    proton: Optional[ProtonUse]
    waiting_proton: Optional[str]
    state: Optional[State]  # None: the launch options could not be read
    possible: bool
    when: str  # a change counts


def show(app: Any, app_id: str, game_data: LibraryGame) -> None:
    place = proton_choice.place_of(app, app_id, game_data)
    if place is None:
        app.lbl_status.configure(text="Furokuya does not know where Steam keeps this game's settings.", text_color=COLOR_ERROR)
        return
    AdvancedPage(app, app_id, game_data, place)


class AdvancedPage(OverlayPage):
    is_page = True

    def __init__(self, app: Any, app_id: str, game_data: LibraryGame, place: Place):
        super().__init__(app, None, TITLE)
        self.app_id, self.game_data, self.place = app_id, game_data, place
        self.name = str(game_data.get("name") or app_id)
        self.non_steam = bool(game_data.get("is_non_steam"))
        self.found: Optional[Found] = None
        self._build()
        self._draw()
        self._take_input()
        self._focus(ITEMS)
        self.look()

    def look(self) -> None:
        """Read again how everything is set."""
        place, non_steam = self.place, self.non_steam

        def work(mine: Work) -> None:
            state: Optional[State] = None
            try:
                state = game_starter.state(place.steam_root, place.app_id, non_steam)
            except OSError as exc:
                logger.warning("%s", exc)
            mine.results.put(Found(
                used_by(steam_compat.setting(place.steam_root, place.app_id).tool, place.compatdata), steam_guard.pending_proton(place.app_id), state,
                not unsupported_reason(place.steam_root), proton_choice.when_it_counts(place.steam_root),
            ))

        self._start(work, self._take)

    def _take(self, found: Found) -> bool:
        before = self.focused()
        self.found = found
        self._show_question()
        self._draw()
        self._focus(ITEMS, next((at for at, item in enumerate(self.items) if before and item.name == before.name), 0))
        return False

    def _build(self) -> None:
        self._lay_out_wide()
        self._add_bar()
        self._show_question()

    def _show_question(self) -> None:
        when = self.found.when if self.found is not None else ""
        lines = (self.name, COUNTS if when == proton_choice.AT_ONCE else when)
        self._show_strip(STRIP_PATCHED, TITLE, lines, StripButton("done", "Done", self.go_back, OUTLINE))

    def _draw(self) -> None:
        for child in self._side.winfo_children():
            child.destroy()
        self.items = []
        self.list = FittedScrollFrame(self._side)
        self.list.grid(row=1, column=0, sticky="nsew")
        found = self.found
        if found is None:
            self._words("Looking at the settings…")
        else:
            runs = proton_text(found.proton) if found.proton else STEAMS_CHOICE
            if found.waiting_proton is not None:
                runs = f"{shown_name(found.waiting_proton) or STEAMS_CHOICE} once Steam is closed"
            self._row("play", PROTON, runs, "Change", self._proton)
            self._language(found)
            self._row("picture", VIDEO, "Sets how Proton plays videos. Try another Proton version first", "Open", self._video)
            self._options(found.state)
        self._stretch()

    def _row(self, symbol: str, name: str, below: str, does: str = "", press: Optional[Callable[[], None]] = None, note: str = "") -> None:
        sized = self.layout.sized
        row = Row(
            self.list, symbol, name, width=self.width, height=sized(76, 66), size=sized(19, 17), below=below, does=does, note=note,
            press=press, canvas=self.list._parent_canvas,
        )
        row.pack(anchor="w")
        if press is not None:
            self.items.append(Item(name, press, does, widget=row))

    def _language(self, found: Found) -> None:
        state, sized = found.state, self.layout.sized
        if state is None:
            self._row("chat", LANGUAGE, "Steam's launch options could not be read, so this cannot be changed now")
        elif state.own:
            self._row("chat", LANGUAGE, BY_USER, note="On")
        elif not found.possible and not state.on:
            self._row("chat", LANGUAGE, NOT_IN_FLATPAK, note="Off")
        else:
            below = WHAT_FOR if not state.on else "On once Steam is closed" if state.waiting else "Turned on by Furokuya"
            toggle = ToggleRow(
                self.list, LANGUAGE, state.on, self._switched, below=below, width=self.width, height=sized(76, 66),
                size=sized(19, 17), canvas=self.list._parent_canvas, symbol="chat",
            )
            toggle.pack(anchor="w")
            self.items.append(Item(LANGUAGE, toggle.toggle, "Turn off" if state.on else "Turn on", widget=toggle))

    def _options(self, state: Optional[State]) -> None:
        sized = self.layout.sized
        self._words("Launch options in Steam", COLOR_TEXT_PRIMARY, sized(20, 10))
        if state is None or not state.options:
            self._words("None set for this game" if state is not None else "They could not be read")
            return
        box = ctk.CTkFrame(self.list, fg_color=COLOR_HINT_BAR, corner_radius=4)
        box.pack(anchor="w", padx=RING_SPACE, pady=(6, 0))
        ctk.CTkLabel(
            box, text=state.options, font=ctk.CTkFont(size=sized(16, 15)), text_color=COLOR_TEXT_PRIMARY, justify="left",
            anchor="w", wraplength=self.width - 60,
        ).pack(anchor="w", padx=14, pady=8)
        if state.named:
            self._words(f"The part with {game_starter.NAME} is from Furokuya. It turns on what is set above.")

    def _words(self, text: str, color: str = COLOR_TEXT_SECONDARY, above: int = 6) -> None:
        ctk.CTkLabel(
            self.list, text=text, font=ctk.CTkFont(size=self.layout.sized(16, 15)), text_color=color, justify="left", anchor="w",
            wraplength=self.width - 20,
        ).pack(anchor="w", padx=RING_SPACE, pady=(above, 0))

    # -- what the rows do

    def _again(self) -> None:
        show(self.app, self.app_id, self.game_data)

    def _proton(self) -> None:
        if not self.closed:
            self.close()
            proton_choice.change(self.app, self.app_id, self.game_data, self._again)

    def _video(self) -> None:
        if not self.closed:
            self.close()
            page = self.app._game_page  # perhaps built again since this page was opened
            if page is not None:
                page._fix_video()

    def _switched(self, on: bool) -> None:
        if game_action_blocked(self.app):
            self._changed()
            return
        change = _Change(self.app, self.place, self.name, self.non_steam, on, self._changed)
        if on and self.found is not None and self.found.state is not None and not self.found.state.named:
            connection_question.before_change(self.app, change.begin)
        else:  # Furokuya's own file is enough
            change.begin()

    def _changed(self) -> None:
        """Show how it is now, and what the footer below this page says."""
        if not self.closed:
            self.note.configure(text=self.app.lbl_status.cget("text"))
            self.look()

    def go_back(self) -> None:
        self.close()

    def _hints(self) -> List[Hint]:
        return self._common_hints("Back to the game")


class _Change:
    """Turns the Japanese language on or off for one game.

    Furokuya's own file is changed at once. Steam is needed only the first time, for the starter in the launch options,
    and to take that out again. Nobody has to close Steam for the last: without its file the starter does nothing.
    """

    def __init__(self, app: Any, place: Place, name: str, non_steam: bool, on: bool, shown: Callable[[], None]):
        self.app, self.place, self.name, self.non_steam, self.on, self.shown = app, place, name, non_steam, on, shown
        self.update = {
            "kind": steam_guard.KIND_STARTER, "app_id": place.app_id, "enabled": on, "is_non_steam": non_steam,
            "wrapper_path": str(game_starter.path()), "app_name": name,
        }

    def begin(self) -> None:
        self._run(self._own_file_first)

    def _run(self, work: Callable[[], bool]) -> None:
        """``work`` returns False when Steam has to be closed for it."""
        if game_action_blocked(self.app):
            self.shown()
            return
        jobs.announce(self.app, "Changing the launch options…")

        def task() -> None:
            done, gate = jobs.on_main_thread(self.app, self._done), jobs.on_main_thread(self.app, self._gate)
            try:
                if work():
                    done("")
                else:
                    gate()
            except Exception as exc:
                logger.error("Could not change the language of %s: %s", self.place.app_id, exc, exc_info=True)
                done(str(exc) or type(exc).__name__)

        self.app._start_mutation(task)

    def _own_file_first(self) -> bool:
        place, on = self.place, self.on
        if on:
            game_starter.ensure()
        left = game_starter.change(place.app_id, JAPANESE if on else dict.fromkeys(JAPANESE))
        now = game_starter.state(place.steam_root, place.app_id, self.non_steam)
        if now.named == on or (left and not on):
            steam_guard.drop_pending_starter(place.app_id)
            return True
        if not steam_guard.is_steam_running(steam_root=place.steam_root):
            return self._write()
        try:
            game_starter.tell_steam(place.app_id, on, self.non_steam)
        except SteamLiveError as exc:
            logger.info("The running Steam did not change the launch options of %s: %s", place.app_id, exc)
            return False
        return True

    def _write(self) -> bool:
        problem = ""

        def write() -> bool:
            nonlocal problem
            ok, message = steam_guard.default_handlers(self.place.steam_root)[steam_guard.KIND_STARTER](self.update)
            problem = "" if ok else message
            return ok

        write_in_order(self.app, self.update, write)
        if problem:
            raise RuntimeError(problem)
        return True

    def _gate(self) -> None:
        self.app._stop_progress()
        jobs.over(self.app)
        if self.on:
            gate_steam_write(
                self.app, self.update, functools.partial(self._run, self._write), action="Turning this on",
                on_queued=lambda _entry: self._done(""), on_cancel=self._given_up,
            )
            return
        try:
            steam_guard.queue_change(self.update, steam_root=self.place.steam_root)
        except (OSError, ValueError) as exc:
            logger.warning("Furokuya's starter stays in the launch options of %s: %s", self.place.app_id, exc)
        self._done("")

    def _take_back(self) -> None:
        try:
            game_starter.change(self.place.app_id, dict.fromkeys(JAPANESE))
        except OSError as exc:
            logger.error("Could not take back the settings of %s: %s", self.place.app_id, exc)

    def _given_up(self) -> None:
        self._take_back()
        self.shown()

    def _done(self, problem: str) -> None:
        app = self.app
        app._stop_progress()
        if problem:
            if self.on:
                self._take_back()
            closing.keep_open(app)
            app.lbl_status.configure(text="❌ The language was not changed.", text_color=COLOR_ERROR)
            dialogs.notify(app, "Could not change the language", problem, level="error")
        else:
            waits = self.on and bool(steam_guard.pending_starter(self.place.app_id))
            starts = "starts" if self.on else "no longer starts"
            text = f"✅ {self.name} {starts} with the Japanese language and time{' once Steam was closed' if waits else ''}."
            app.lbl_status.configure(text=text, text_color=COLOR_SUCCESS)
        self.shown()
        finish_steam_change(app)
