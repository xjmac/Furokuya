"""Looks for a fix with the user, on the page of the game: "Doesn't run right?".

The user says what goes wrong, Furokuya makes the likeliest change, the user plays and says whether it helped.
What to try and what was tried is in ``game_fixes``, the words are in ``fix_words``, and ``fix_panel`` draws them.
"""

from __future__ import annotations

import functools
import logging
import time
import urllib.parse
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

from .. import game_fixes, game_starter, steam_compat, steam_guard, video_files
from ..game_engine import engine_in
from ..game_fixes import CRASH, FILES, GE_11, NO, NO_GRAPHICS, PARTLY, SKIPPED, SLOW, TEXT, VIDEO, YES, Files, Next, Now, Try
from ..game_starter import GRAPHICS
from ..proton_builds import shown_name, used_by
from ..steam_compat import Place
from ..steam_launch_options import unsupported_reason
from . import advanced_page, connection_question, error_log_page, furoko, jobs, proton_choice, undo_fixes
from .fix_panel import AHEAD, DONE, NOW, UNDONE, Answer, Card, Panel, Step
from .fix_words import FIXES, HOW_FILES, IN_THE_WAY, MOVIES_OFF, PROBLEMS, VIDEO_FILES, WHILE_INSTALLING, in_words, why_text
from .game_page import FIX
from .how_it_runs import place_of
from .links import open_link
from .page_question import OUTLINE
from .game_status import STEAMS_CHOICE
from .start_settings import Change
from .steam_gate import CANCELLED, FAILED, QUEUED
from .theme import COLOR_ERROR, COLOR_SUCCESS, COLOR_TEXT_MUTED, STRIP_FAILED, STRIP_NOTICE, STRIP_PATCHED, STRIP_READY
from .video_job import VideoJob, VideoRun

logger = logging.getLogger(__name__)

PROTONPLUS = "https://flathub.org/apps/com.vysp3r.ProtonPlus"
PROTONTRICKS = "https://flathub.org/apps/com.github.Matoking.protontricks"


class Known(NamedTuple):
    """What Furokuya knows about the game, for the thread that reads the rest."""

    engine: str
    path: Any
    japanese: Optional[bool]
    non_steam: bool


def look(place: Place, known: Known) -> Now:
    """Read how the game is set now. Not for the thread of the window."""
    setting = steam_compat.setting(place.steam_root, place.app_id)
    try:
        state = game_starter.state(place.steam_root, place.app_id, known.non_steam)
    except OSError as exc:
        logger.warning("%s", exc)
        state = None
    return Now(
        known.engine or engine_in(known.path), known.japanese, setting, used_by(setting.tool, place.compatdata),
        steam_compat.tools(place.steam_root, place.library), state, not unsupported_reason(place.steam_root),
        look_for_files(place, known.path),
    )


def look_for_files(place: Place, path: Any) -> Files:
    """Not for the thread of the window."""
    ran = (place.compatdata / "pfx" / "user.reg").is_file()
    return Files(
        video_files.status(place.compatdata).there, ran and not video_files.is_64_bit(path), video_files.command(place.library) is not None,
    )


def _runs_with_11(now: Now) -> str:
    name = now.proton.name if now.proton is not None else ""
    return f"This game runs with {name}, which is GE-Proton 11." if name and not name.startswith("GE-Proton") else "This game runs with GE-Proton 11."


class FixFlow:
    """One visit. The page shows one panel after the other until ``_leave``."""

    def __init__(self, page: Any, place: Place):
        self.page, self.app, self.place = page, page.host, place
        self._visit = page.visit
        self.name = str(page.game_data.get("name") or page.app_id)
        self.problem = VIDEO
        self.left = False

    @classmethod
    def start(cls, page: Any) -> None:
        place = place_of(page.host, page.app_id, page.game_data)
        if place is None:
            text = "Furokuya does not know where Steam keeps this game's settings."
            page.host.lbl_status.configure(text=text, text_color=COLOR_ERROR)
            return
        flow = cls(page, place)
        trial = game_fixes.on_trial(flow._tries())
        if trial is None:
            flow.ask()
        else:
            flow.did_it_help(trial)

    # -- the ways of the page

    @property
    def gone(self) -> bool:
        """The user has left the page since. What was begun still goes on."""
        return not self.page.is_open or self.page.visit != self._visit

    def _tries(self) -> List[Try]:
        return game_fixes.tries(self.place.app_id)

    def _show(self, panel: Panel, answers: Dict[Optional[str], Callable[[], None]]) -> None:
        """``answers`` has what each value does, and under None what B does."""
        if self.gone or self.left:
            return

        def answered(value: Optional[str]) -> None:
            if self.page.game_gone:
                self._leave()
            else:
                answers[value]()

        self.page.show_panel(panel, answered, self._leave)

    def _leave(self) -> None:
        self.left = True
        if not self.gone:
            self.page.end_panel()

    def _look_then(self, then: Callable[[Now], None]) -> None:
        if self.gone:  # the page may show another game by now
            return
        page = self.page
        language = page.novel().get("original_language") or (page.status_info.get("vn_info") or {}).get("original_language")
        known = Known(page.engine(), page.game_data.get("path"), language == "ja" if language else None, bool(page.game_data.get("is_non_steam")))
        place = self.place

        def read() -> Optional[Now]:
            try:
                return look(place, known)
            except Exception as exc:
                logger.error("Could not read how %s is set: %s", place.app_id, exc, exc_info=True)
                return None

        def done(now: Optional[Now]) -> None:
            if now is None:
                self._could_not_read()
            elif not self.left:
                then(now)

        page.ask_worker("fixes", read, done)

    def _could_not_read(self) -> None:
        self.app.lbl_status.configure(text="Furokuya could not read how the game is set.", text_color=COLOR_ERROR)
        self._leave()

    def _note(self, one: Try) -> None:
        try:
            game_fixes.note(self.place.app_id, one)
        except OSError as exc:
            logger.warning("Could not remember a fix for %s: %s", self.place.app_id, exc)

    def _forget(self, problem: str, fix: Optional[str] = None) -> None:
        try:
            game_fixes.forget(self.place.app_id, problem, fix)
        except OSError as exc:
            logger.warning("Could not forget a fix for %s: %s", self.place.app_id, exc)

    # -- what goes wrong

    def ask(self, word: str = "") -> None:
        kept = {one.problem: one for one in game_fixes.kept(self._tries())}
        cards = tuple(
            Card(key, problem.symbol, problem.name, f"{'Better' if kept[key].said == PARTLY else 'Fixed'} with {in_words(kept[key])}"
                 if key in kept else problem.signs)
            for key, problem in PROBLEMS.items()
        )
        lines = ("Your fix stays on. Furokuya looks for", "another one to go with it.") if kept else (
            "Furokuya tries one fix at a time.", "You can undo every one of them.")
        more = [Answer("advanced", advanced_page.TITLE)]
        if self.page.fixes_on:
            more.append(Answer("undo", undo_fixes.TITLE))
        first = next((key for key in PROBLEMS if key not in kept), VIDEO)
        panel = Panel(
            word or ("What broke?" if kept else "What goes wrong?"), lines, (Answer("cancel", "Cancel", OUTLINE),), cards=cards,
            more=tuple(more), focus=first, back="Cancel", pose=furoko.WORRIED if kept else furoko.QUESTION,
        )
        self._show(panel, {
            **{key: functools.partial(self._picked, key) for key in PROBLEMS},
            "advanced": self._advanced, "undo": self._undo_all, "cancel": self._leave, None: self._leave,
        })

    def _advanced(self) -> None:
        self._leave()
        advanced_page.show(self.app, self.page.app_id, self.page.game_data)

    def _undo_all(self) -> None:
        self._leave()
        undo_fixes.show(self.app, self.page.app_id, self.page.game_data)

    def _picked(self, problem: str) -> None:
        self.problem = problem
        self.suggest()

    # -- what may help

    def suggest(self, before: str = "") -> None:
        """``before`` says what happened to the last one."""
        def show(now: Now) -> None:
            found = game_fixes.next_fix(self.problem, now, self._tries())
            if found is None and game_fixes.other_proton_first(self.problem, now, self._tries()):
                self._files_need_another(now, before)
            elif found is None:
                self._nothing_left(now, before)
            elif found.missing:
                self._not_installed(found, before)
            else:
                self._offer(found, now, before)

        self._look_then(show)

    def _shown(self, found: Next) -> str:
        return found.tool.shown if found.tool is not None else FIXES[found.fix].name

    def _before(self, now: Now) -> List[Step]:
        """What was tried for this problem, and what stays on."""
        tries = self._tries()
        steps = [Step(DONE, one.shown, "Helped, stays on") for one in game_fixes.kept(tries, now)]
        vain = [one for one in tries if one.problem == self.problem and one.said in (NO, SKIPPED)]
        if len(vain) > 1:  # one for each would not fit
            steps.append(Step(UNDONE, ", ".join(one.shown for one in vain), "Tried before"))
        elif vain:
            steps.append(Step(UNDONE, vain[0].shown, "Didn't help, undone" if vain[0].said == NO else "Skipped"))
        return steps

    def _skip(self, found: Next) -> None:
        self._note(Try(self.problem, found.fix, SKIPPED, shown=self._shown(found)))
        self.suggest()

    def _offer(self, found: Next, now: Now, before: str) -> None:
        words, it, problem = FIXES[found.fix], self._shown(found), PROBLEMS[self.problem]
        kept = game_fixes.kept(self._tries(), now)
        second = f"{kept[-1].shown} stays on." if kept else "You can undo it."
        texts = why_text(found.fix, self.problem, now)
        if found.tool is not None and now.proton is None:  # it never ran with one
            texts += (proton_choice.MADE_FOR_LINUX,)
        if self.problem == CRASH:
            texts += ("A good start is not enough here: play past the place where it broke, in a new save slot.",)
        steps = (
            *self._before(now), Step(NOW, words.step.format(it=it), words.below), Step(AHEAD, problem.play),
            Step(AHEAD, "Say if it helped", "If not, Furokuya undoes this one."),
        )
        # A long name of a version stands in the steps.
        name = it if len(it) <= 16 else words.name
        first = "It is the likeliest fix for this." if len(steps) == 3 else "It is the next one to try."
        panel = Panel(
            words.word.format(it=name), (before or first, second), (Answer("yes", words.button), Answer("skip", "Skip", OUTLINE)),
            STRIP_READY, head="Why this one" if found.fix != FILES else "This one changes more", texts=texts, steps=steps,
        )
        answers: Dict[Optional[str], Callable[[], None]] = {
            "skip": lambda: self._skip(found), None: self.ask,
            "yes": lambda: self._make(found, now, lambda: self._show(panel, answers)),
        }
        self._show(panel, answers)

    def _not_installed(self, found: Next, before: str) -> None:
        if found.fix == FILES:
            self._no_protontricks(before or "It is the next one to try.", Answer("skip", "Skip", OUTLINE), lambda: self._skip(found), self.ask)
            return
        name = FIXES[found.fix].name
        panel = Panel(
            f"{name} is missing", (before or "It is the likeliest fix for this,", "but it isn't installed yet." if not before else "Now try this one."),
            (Answer("get", "Get ProtonPlus"), Answer("skip", "Skip", OUTLINE)), pose=furoko.WORRIED,
            head="Get it once, use it for every game",
            texts=("ProtonPlus is a free app that installs GE-Proton. Furokuya finds it by itself afterwards.",
                   "Skip, and Furokuya looks for the next fix."),
            steps=(Step(NOW, "Install ProtonPlus", "From the Discover app in Desktop Mode"),
                   Step(AHEAD, f"Install the newest {name} in it"), Step(AHEAD, "Restart Steam and come back here")),
        )

        def get() -> None:
            self._show(panel, answers)
            open_link(self.app, PROTONPLUS)

        answers: Dict[Optional[str], Callable[[], None]] = {"get": get, "skip": lambda: self._skip(found), None: self.ask}
        self._show(panel, answers)

    def _no_protontricks(self, before: str, other: Answer, leave: Callable[[], None], back: Callable[[], None]) -> None:
        panel = Panel(
            "Protontricks is missing", (before, f"{VIDEO_FILES} need it."), (Answer("get", "Get Protontricks"), other), pose=furoko.WORRIED,
            head="Get it once, use it for every game",
            texts=(f"Protontricks is a free app that installs parts of Windows for a game. {VIDEO_FILES} come from the internet with it.",
                   "Furokuya finds it by itself afterwards."),
            steps=(Step(NOW, "Install Protontricks", "From the Discover app in Desktop Mode"), Step(AHEAD, "Come back here")),
        )

        def get() -> None:
            self._show(panel, answers)
            open_link(self.app, PROTONTRICKS)

        answers: Dict[Optional[str], Callable[[], None]] = {"get": get, other.value: leave, None: back}
        self._show(panel, answers)

    def _files_need_another(self, now: Now, before: str) -> None:
        """The files are the next fix, and the game runs with GE-Proton 11."""
        files = Next(FILES)
        panel = Panel(
            "Not with GE-Proton 11", (before or "Microsoft's video files are next,", "The video files need another version." if before else "but they need another version."),
            (Answer("proton", "Change Proton version"), Answer("skip", "Skip", OUTLINE)), pose=furoko.WORRIED, head="Why another version",
            texts=(_runs_with_11(now), IN_THE_WAY, *why_text(FILES, self.problem, now)[:1]),
            steps=(*self._before(now), Step(NOW, "Choose another version", "Such as Proton 9.0"), Step(AHEAD, PROBLEMS[self.problem].play),
                   Step(AHEAD, f"Press \"{FIX}\" again", "If it still goes wrong, Furokuya offers the files.")),
        )

        def change() -> None:
            # Else it would be the next suggestion for the version the user picks.
            self._note(Try(self.problem, GE_11, NO, shown=FIXES[GE_11].name))
            self._leave()
            proton_choice.change(self.app, self.page.app_id, self.page.game_data, self.app._remount_game_page)

        self._show(panel, {"proton": change, "skip": lambda: self._skip(files), None: self.ask})

    def _nothing_left(self, now: Now, before: str) -> None:
        tried = [one for one in self._tries() if one.problem == self.problem and one.said in (NO, SKIPPED)]
        texts = ["Other players may have found something. If they name another Proton version, you can pick it under Advanced settings."]
        files = FILES in game_fixes.order(self.problem, now.engine, now.japanese) and FILES not in {one.fix for one in tried}
        if files and game_fixes.in_the_way(now):
            texts.insert(0, f"{_runs_with_11(now)} {IN_THE_WAY} Pick another Proton version under Advanced settings, such as Proton 9.0, and Furokuya can try them.")
        if self.problem == VIDEO and now.engine == "CatSystem2":
            texts.insert(0, MOVIES_OFF)
        if self.problem == TEXT:
            texts.insert(0, "Some games let you choose another font in their own settings. That can bring back text that is missing.")
        if self.problem == SLOW and game_fixes.is_on(GRAPHICS, now):
            texts.insert(0, "The older graphics mode is on for this game, and it can be slow.")
        if now.state is None:
            texts.append("Steam's launch options could not be read, so some fixes were left out.")
        elif not now.possible:
            texts.append("Some fixes don't work with the Flatpak version of Steam, so they were left out.")
        texts.append("If you ask someone for help, give them an error log. It says how this game is set, and what Proton noted while it ran.")
        buttons = [Answer("db", "ProtonDB"), Answer("log", error_log_page.TITLE, OUTLINE), Answer("done", "Done", OUTLINE)]
        if tried:
            buttons.insert(2, Answer("again", "Start over", OUTLINE))
        panel = Panel(
            "No fix left", (before or "Furokuya knows no other fix.",
                            "Furokuya remembers what you tried." if tried else ""),
            tuple(buttons), STRIP_FAILED, furoko.WORRIED, head="What you can still do", texts=tuple(texts), steps=tuple(self._before(now)),
        )

        def open_protondb() -> None:
            self._show(panel, answers)
            name = urllib.parse.quote(self.name)
            address = f"search?q={name}" if self.page.game_data.get("is_non_steam") else f"app/{self.page.app_id}"
            open_link(self.app, f"https://www.protondb.com/{address}")

        def save_log() -> None:
            self._show(panel, answers)
            error_log_page.show(self.app, self.page.app_id, self.page.game_data)

        def again() -> None:
            self._forget(self.problem)
            self.suggest()

        answers: Dict[Optional[str], Callable[[], None]] = {
            "db": open_protondb, "log": save_log, "again": again, "done": self._leave, None: self._leave}
        self._show(panel, answers)

    # -- the change

    def _setting(self, what: str, on: bool, after: Callable[[str], None]) -> Change:
        return Change(self.app, self.place, self.name, bool(self.page.game_data.get("is_non_steam")), what, on, after)

    def _make(self, found: Next, now: Now, give_up: Callable[[], None]) -> None:
        tool = found.tool.name if found.tool is not None else ""
        one = Try(self.problem, found.fix, tool=tool, before=now.setting.tool, shown=self._shown(found))

        def after(how: str) -> None:
            if how in (CANCELLED, FAILED):
                give_up()
                return
            self._note(one)
            if how == QUEUED:
                self._waiting(one)
            else:
                self._ready(one)

        if found.tool is not None:
            proton_choice.set_tool(self.app, self.place, self.name, tool, after)
            return
        if found.fix == FILES:
            self._install(after)
            return
        what = GRAPHICS if found.fix == NO_GRAPHICS else found.fix
        change = self._setting(what, found.fix != NO_GRAPHICS, after)
        if found.fix != NO_GRAPHICS and now.state is not None and not now.state.named:
            connection_question.before_change(self.app, change.begin)
        else:
            change.begin()

    def _install(self, after: Callable[[str], None]) -> None:
        """The page shows how far it is. When it is left meanwhile, the footer does."""
        def leave() -> None:
            self.left = True
            self.page.to_library()

        def on_step(run: VideoRun) -> None:
            if not self.gone:
                self.page.panel_moved_on(run)
            elif not jobs.closing(self.app):
                self.app.lbl_status.configure(text=run.in_one_line(), text_color=COLOR_TEXT_MUTED)

        def over(how: str) -> None:
            after(how)
            if self.gone:
                self.app._remount_game_page()  # perhaps the user is back on the page of this game

        run = VideoJob(self.app, self.place, self.name, over).install(on_step)
        if run is not None:
            panel = Panel(run.word, (), (), STRIP_READY, furoko.PATCHING, head=self.name, texts=HOW_FILES, run=run, note=WHILE_INSTALLING,
                          back="Library")
            self._show(panel, {None: leave})

    def _undo(self, one: Try, then: Callable[[], None], give_up: Callable[[], None]) -> None:
        def after(how: str) -> None:
            if how in (CANCELLED, FAILED):
                give_up()
            else:
                then()

        def undo(now: Now) -> None:
            if one.fix == FILES:
                if video_files.status(self.place.compatdata).ours:
                    VideoJob(self.app, self.place, self.name, after).undo()
                else:  # the user has undone them since
                    then()
            elif not game_fixes.is_proton(one.fix):
                what = GRAPHICS if one.fix == NO_GRAPHICS else one.fix
                self._setting(what, one.fix == NO_GRAPHICS, after).begin()
            elif steam_guard.pending_proton(self.place.app_id) == one.tool:  # Steam never got it
                steam_guard.drop_pending_proton(self.place.app_id)
                then()
            elif game_fixes.in_effect(one, now):
                proton_choice.set_tool(self.app, self.place, self.name, one.before, after)
            else:  # the user has chosen another one since
                then()

        self._look_then(undo)

    def _back(self, one: Try) -> str:
        """What the game has again after ``_undo``."""
        if game_fixes.is_proton(one.fix):
            return f"{shown_name(one.before) or STEAMS_CHOICE} is back"
        if one.fix == FILES:
            return "they are gone again"
        return "it is on again" if one.fix == NO_GRAPHICS else "it is off again"

    def _waiting(self, one: Try) -> None:
        panel = Panel(
            "Waiting for Steam", ("Steam is running, and it keeps this setting to itself.", "Furokuya makes the change when Steam closes."),
            (Answer("done", "Done"), Answer("stop", "Don't wait", OUTLINE)), STRIP_PATCHED, furoko.PATCHING,
            head="Close Steam once", texts=("Close Steam and open it again. On SteamOS, you do that from Desktop Mode.",
                                            "Then play, and come back to this page to say if it helped."),
            steps=(Step(NOW, "Close Steam and open it again"), Step(AHEAD, PROBLEMS[one.problem].play), Step(AHEAD, "Say if it helped")),
        )
        self._show(panel, {"done": self._finish, None: self._finish, "stop": lambda: self._take_back(one, self._waiting)})

    def _ready(self, one: Try) -> None:
        words, problem = FIXES[one.fix], PROBLEMS[one.problem]
        ready = {NO_GRAPHICS: "The older graphics mode is off.", FILES: f"{one.shown} are installed."}
        panel = Panel(
            "Ready to try", (ready.get(one.fix, f"{one.shown} is set for this game."),
                             f"{problem.play}, then come back."),
            (Answer("play", "Play"), Answer("undo", "Undo", OUTLINE)), STRIP_READY, furoko.DONE, head=self.name,
            texts=("Furokuya asks when you come back. You can also leave this page and answer later.",),
            steps=(Step(DONE, words.step.format(it=one.shown)), Step(NOW, problem.play, "The first start can take longer than usual."),
                   Step(AHEAD, "Say if it helped")),
        )

        def play() -> None:
            self.did_it_help(one)
            self.app.run_play(self.page.app_id, self.page.game_data)

        self._show(panel, {"play": play, "undo": lambda: self._take_back(one, self._ready), None: self._finish})

    def _take_back(self, one: Try, show_again: Callable[[Try], None]) -> None:
        """The user does not want to try it after all."""
        def then() -> None:
            self._forget(one.problem, one.fix)
            self.ask()

        self._undo(one, then, lambda: show_again(one))

    def _finish(self) -> None:
        """Leave, with the page as it is now."""
        self._leave()
        self.app._remount_game_page()

    # -- did it help

    def did_it_help(self, one: Try) -> None:
        self.problem = one.problem
        back = f"Go back to {shown_name(one.before) or STEAMS_CHOICE}, try the next" if game_fixes.is_proton(one.fix) else "Undo it, and try the next fix"
        panel = Panel(
            "Did that help?", (f"You tried {in_words(one)}", f"because {PROBLEMS[one.problem].cause}."),
            (Answer("play", "Play again", OUTLINE), Answer("later", "Ask me later", OUTLINE)), STRIP_NOTICE,
            cards=(Card("yes", "check", "Yes, fixed", "Keep it for this game"), Card("partly", "half", "Partly", "Keep it, and look for one more"),
                   Card("no", "undo", "No", back)),
            low=False, back="Ask me later",
        )

        def play() -> None:
            self._show(panel, answers)
            self.app.run_play(self.page.app_id, self.page.game_data)

        def no() -> None:
            def then() -> None:
                self._note(one._replace(said=NO))
                it = in_words(one)
                self.suggest(f"{it[0].upper()}{it[1:]} didn't help, so {self._back(one)}.")

            self._undo(one, then, lambda: self._show(panel, answers))

        def partly() -> None:
            self._note(one._replace(said=PARTLY))
            self.ask("What is still wrong?")

        def yes() -> None:
            self._note(one._replace(said=YES))
            self._fixed(one)

        answers: Dict[Optional[str], Callable[[], None]] = {
            "play": play, "later": self._finish, None: self._finish, "yes": yes, "partly": partly, "no": no,
        }
        self._show(panel, answers)

    def _fixed(self, one: Try) -> None:
        self.app.lbl_status.configure(text=f"✅ {self.name} is fixed.", text_color=COLOR_SUCCESS)
        panel = Panel(
            "Fixed", (PROBLEMS[one.problem].fixed, f"Furokuya keeps {in_words(one)} for this game."),
            (Answer("play", "Play"), Answer("done", "Done", OUTLINE)), STRIP_PATCHED, furoko.DONE, head="If something else breaks",
            texts=(f"Press \"{FIX}\" again, also when it breaks later in the story. This fix stays on, and Furokuya looks for one to go with it.",
                   "You can see and change everything under Advanced settings."),
        )

        def play() -> None:
            self._finish()
            self.app.run_play(self.page.app_id, self.page.game_data)

        self._show(panel, {"play": play, "done": self._finish, None: self._finish})

    # -- Microsoft's video files, from "Advanced settings"

    @classmethod
    def video_files(cls, page: Any) -> None:
        place = place_of(page.host, page.app_id, page.game_data)
        if place is not None:
            cls(page, place)._video_files()

    def _video_files(self) -> None:
        def look_at_it() -> Tuple[video_files.Status, bool, List[str], str]:
            compatdata = self.place.compatdata
            found = video_files.status(compatdata)
            setting = steam_compat.setting(self.place.steam_root, self.place.app_id)
            now = Now("", None, setting, used_by(setting.tool, self.place.compatdata),
                      steam_compat.tools(self.place.steam_root, self.place.library), None, False, Files(possible=True))
            return (found, video_files.command(self.place.library) is not None, video_files.newer_files(compatdata) if found.ours else [],
                    _runs_with_11(now) if game_fixes.files_clash(now) else "")

        def read() -> Optional[Tuple[video_files.Status, bool, List[str], str]]:
            try:
                return look_at_it()
            except Exception as exc:
                logger.error("Could not look for the video files of %s: %s", self.place.app_id, exc, exc_info=True)
                return None

        def show(found: Any) -> None:
            if found is None:
                self._could_not_read()
                return
            status, protontricks, newer, clash = found
            if status.ours:
                self._ask_undo(status.copied, newer)
            elif status.kept is not None:
                self._kept(status.kept, clash)
            elif clash:
                self._other_proton_first(clash)
            elif not protontricks:
                self._no_protontricks("Furokuya can't install the video files yet.", Answer("cancel", "Cancel", OUTLINE), self._leave, self._leave)
            else:
                self._ask_install()

        self.page.ask_worker("video files", read, show)

    def _then_page(self, show_again: Callable[[], None]) -> Callable[[str], None]:
        return lambda how: show_again() if how in (CANCELLED, FAILED) else self._finish()

    def _other_proton_first(self, clash: str) -> None:
        panel = Panel(
            "Not with GE-Proton 11", ("The video files need another", "Proton version."),
            (Answer("proton", "Change Proton version"), Answer("cancel", "Cancel", OUTLINE)), pose=furoko.WORRIED, head="Do the videos work?",
            texts=(clash, IN_THE_WAY, "If the videos work now, leave everything as it is."),
            steps=(Step(NOW, "Choose another version", "Such as Proton 9.0"), Step(AHEAD, "Play until you see a video"),
                   Step(AHEAD, "Install the video files", "Only if the video still doesn't play")),
        )

        def change() -> None:
            self._leave()
            proton_choice.change(self.app, self.page.app_id, self.page.game_data, self._advanced)

        self._show(panel, {"proton": change, "cancel": self._leave, None: self._leave})

    def _ask_install(self) -> None:
        panel = Panel(
            "Install video files?", (VIDEO_FILES, "for this game only."), (Answer("yes", "Install them"), Answer("cancel", "Cancel", OUTLINE)),
            STRIP_READY, head="The last resort for videos", texts=HOW_FILES, steps=tuple(Step(AHEAD, step) for step in video_files.STEPS),
        )
        self._show(panel, {
            "yes": lambda: self._install(self._then_page(self._ask_install)), "cancel": self._leave, None: self._leave})

    def _ask_undo(self, copied: Optional[float], newer: List[str]) -> None:
        day = _day(copied)
        steps = [Step(AHEAD, "Keep the folder as it is now"), Step(AHEAD, f"Bring back the copy from {day}")]
        if newer:
            files = "1 newer file" if len(newer) == 1 else f"{len(newer):,} newer files"
            steps.insert(1, Step(AHEAD, f"Carry over {files}", f"Such as {newer[0].rpartition('/')[2]}"))
        panel = Panel(
            "Undo the video files?", ("The game's Proton folder goes back", f"to the copy from {day}."),
            (Answer("yes", "Undo, keep my saves"), Answer("cancel", "Cancel", OUTLINE)), head="Your newer saves come along",
            texts=("A game can keep its saves in that folder. Furokuya carries over what was saved since the copy was made.",
                   "It also keeps the folder as it is now. If a save is missing afterwards, you can switch back."),
            steps=tuple(steps), focus="cancel",
        )
        self._show(panel, {
            "yes": lambda: VideoJob(self.app, self.place, self.name, self._then_page(lambda: self._ask_undo(copied, newer))).undo(),
            "cancel": self._leave, None: self._leave,
        })

    def _kept(self, undone: float, clash: str) -> None:
        job = VideoJob(self.app, self.place, self.name, self._then_page(lambda: self._kept(undone, clash)))
        panel = Panel(
            "Video files undone", ("The folder with them is", f"kept since {_day(undone)}."),
            (Answer("done", "Done"), Answer("back", "Bring them back", OUTLINE), Answer("delete", "Delete that folder", OUTLINE)),
            STRIP_PATCHED, furoko.QUESTION, head="Is everything there?",
            texts=("Look at your saves in the game. If one is missing, bring the folder back. What you saved since the undo then stays behind.",
                   "If all is well, delete it to free the space. After that, the video files can only be installed anew.",
                   *((f"{clash} {IN_THE_WAY} Choose another version before you bring them back.",) if clash else ())),
        )
        self._show(panel, {"back": job.bring_back, "delete": job.delete_kept, "done": self._leave, None: self._leave})


def _day(when: Optional[float]) -> str:
    then = time.localtime(when)
    return f"{then.tm_mday} {time.strftime('%B', then)}"
