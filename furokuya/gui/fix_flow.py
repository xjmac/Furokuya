"""Looks for a fix with the user, on the page of the game: "Doesn't run right?".

The user says what goes wrong, Furokuya makes the likeliest change, the user plays and says whether it helped.
What to try and what was tried is in ``game_fixes``, and ``fix_panel`` draws what is said here.
"""

import functools
import logging
import urllib.parse
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

from .. import game_fixes, game_starter, steam_compat, steam_guard
from ..game_engine import engine_in
from ..game_fixes import (
    CRASH, GE_10, GE_11, NO, NO_GRAPHICS, PARTLY, PICTURE, SKIPPED, SLOW, START, TEXT, VALVE, VIDEO, YES, Next, Now, Try,
)
from ..game_starter import GRAPHICS, LANGUAGE
from ..proton_builds import shown_name, used_by
from ..steam_launch_options import unsupported_reason
from . import advanced_page, connection_question, furoko, proton_choice, undo_fixes
from .fix_panel import AHEAD, DONE, NOW, UNDONE, Answer, Card, Panel, Step
from .links import open_link
from .page_parts import OUTLINE
from .proton_choice import Place
from .start_settings import Change
from .status import STEAMS_CHOICE
from .steam_gate import CANCELLED, FAILED, QUEUED
from .theme import COLOR_ERROR, COLOR_SUCCESS, STRIP_FAILED, STRIP_NOTICE, STRIP_PATCHED, STRIP_READY

logger = logging.getLogger(__name__)

BUTTON = "Doesn't run right?"
PROTONPLUS = "https://flathub.org/apps/com.vysp3r.ProtonPlus"


class Problem(NamedTuple):
    symbol: str
    name: str
    signs: str
    cause: str  # "You tried ... because ..."
    play: str  # what to do in the game
    fixed: str


PROBLEMS: Dict[str, Problem] = {
    VIDEO: Problem("play", "Videos", "Black, silent or skipped", "of the videos", "Play until you see a video", "The videos work now."),
    TEXT: Problem("letters", "Text", "Garbled, empty boxes or missing", "of the text", "Play until you see the text", "The text is right now."),
    START: Problem("power", "It doesn't start", "An error, or nothing happens", "it didn't start", "Start the game", "The game starts now."),
    PICTURE: Problem("picture", "Picture", "Flickers, broken or the wrong size", "of the picture", "Play until you see the picture that was wrong",
                     "The picture is right now."),
    CRASH: Problem("warning", "Crashes or freezes", "Starts, but stops later", "it crashed", "Play past the place where it broke",
                   "The crashes are gone."),
    SLOW: Problem("clock", "Slow", "Stutters or reacts late", "it was slow", "Play where it was slow", "The game isn't slow any more."),
}


class Words(NamedTuple):
    """How a fix is suggested. ``{it}`` is its name."""

    name: str
    word: str  # on the strip
    button: str
    why: Tuple[str, ...]
    step: str
    below: str


_NEWER = "GE-Proton is a version of Proton with better video support. You already have it."
FIXES: Dict[str, Words] = {
    GE_11: Words("GE-Proton 11", "Try {it}", "Use it", (_NEWER,), "Switch to {it}", "Your saves and your patch stay as they are."),
    GE_10: Words("GE-Proton 10", "Try {it}", "Use it", (_NEWER,), "Switch to {it}", "Your saves and your patch stay as they are."),
    VALVE: Words(
        "Proton", "Try {it}", "Use it", ("In a test with one game, Valve's own Proton was much faster than GE-Proton.",), "Switch to {it}",
        "Your saves and your patch stay as they are.",
    ),
    LANGUAGE: Words(
        "Japanese language and time", "Try Japanese", "Turn it on",
        ("Many Japanese games expect a Japanese computer. On any other they show garbled text, or they stop.",
         "Only this game gets the Japanese language and time. The rest of your device stays as it is."),
        "Turn on Japanese language and time", "It is the easiest one to try.",
    ),
    GRAPHICS: Words(
        "Older graphics mode", "Try older graphics", "Turn it on",
        ("It helps against DirectX errors, flicker and crashes in some games.", "It draws the game in an older way. That can be slower."),
        "Turn on the older graphics mode", "It can make the game slower.",
    ),
    NO_GRAPHICS: Words(
        "Newer graphics mode", "Try newer graphics", "Switch back",
        ("This game uses the older graphics mode, and that is often slow.",), "Turn off the older graphics mode", "",
    ),
}


def _why(fix: str, problem: str, now: Now) -> Tuple[str, ...]:
    """The reason, with what players of such games reported."""
    why, engine = FIXES[fix].why, now.engine
    if problem == VIDEO and fix == GE_11:
        if engine == "KiriKiri":
            first = "This game is made with KiriKiri. Of 35 player reports on KiriKiri games with GE-Proton 11, only one was a failure."
        elif engine in ("BGI/Ethornell", "Artemis Engine", "HuneX"):
            first = f"This game is made with {engine}. Players of such games report that GE-Proton 11 plays the videos."
        else:
            first = "GE-Proton 11 has a new video system. It plays many videos that other versions don't."
        return (first, *why)
    if problem == VIDEO and fix == GE_10:
        if engine == "CatSystem2":
            return ("This game is made with CatSystem2. Players of such games had black videos with GE-Proton 11, and GE-Proton 10-34 worked.", *why)
        return ("It plays videos in another way than GE-Proton 11.", *why)
    if fix == GE_11:
        return ("Some games only run with another version of Proton. GE-Proton has fixes for single games in it.",)
    if problem == CRASH and fix == LANGUAGE and engine == "FVP":
        return ("This game is made with FVP. Players of two such games report that they crash without this.", why[1])
    return why


class Known(NamedTuple):
    """What Furokuya knows about the game, for the thread that reads the rest."""

    engine: str
    path: Any
    japanese: Optional[bool]
    non_steam: bool


def look(place: Place, known: Known) -> Now:
    """Read how the game is set now. Not for the Tk thread."""
    setting = steam_compat.setting(place.steam_root, place.app_id)
    try:
        state = game_starter.state(place.steam_root, place.app_id, known.non_steam)
    except OSError as exc:
        logger.warning("%s", exc)
        state = None
    return Now(
        known.engine or engine_in(known.path), known.japanese, setting, used_by(setting.tool, place.compatdata),
        steam_compat.tools(place.steam_root, place.library), state, not unsupported_reason(place.steam_root),
    )


def question(one: Try) -> str:
    """The line on the page of a game with a fix that waits for an answer."""
    return f"You tried {_in_words(one)} because {PROBLEMS[one.problem].cause}. Did it help?"


def _in_words(one: Try) -> str:
    return one.shown if game_fixes.is_proton(one.fix) else f"the {one.shown[0].lower() if one.fix != LANGUAGE else one.shown[0]}{one.shown[1:]}"


class FixFlow:
    """One visit. The page shows one panel after the other until ``_leave``."""

    def __init__(self, page: Any, place: Place):
        self.page, self.app, self.place = page, page.parent, place
        self.name = str(page.game_data.get("name") or page.app_id)
        self.problem = VIDEO
        self.left = False

    @classmethod
    def start(cls, page: Any) -> None:
        place = proton_choice.place_of(page.parent, page.app_id, page.game_data)
        if place is None:
            text = "Furokuya does not know where Steam keeps this game's settings."
            page.parent.lbl_status.configure(text=text, text_color=COLOR_ERROR)
            return
        flow = cls(page, place)
        trial = game_fixes.on_trial(flow._tries())
        if trial is None:
            flow.ask()
        else:
            flow.did_it_help(trial)

    # -- the ways of the page

    def _tries(self) -> List[Try]:
        return game_fixes.tries(self.place.app_id)

    def _show(self, panel: Panel, answers: Dict[Optional[str], Callable[[], None]]) -> None:
        """``answers`` has what each value does, and under None what B does."""
        if self.page._destroyed or self.left:
            return

        def answered(value: Optional[str]) -> None:
            if self.page.game_gone:
                self._leave()
            else:
                answers[value]()

        self.page.show_panel(panel, answered, self._leave)

    def _leave(self) -> None:
        self.left = True
        if not self.page._destroyed:
            self.page.end_panel()

    def _look_then(self, then: Callable[[Now], None]) -> None:
        page = self.page
        language = page._novel().get("original_language") or (page.status_info.get("vn_info") or {}).get("original_language")
        known = Known(page._engine(), page.game_data.get("path"), language == "ja" if language else None, bool(page.game_data.get("is_non_steam")))
        place = self.place

        def failed() -> None:
            self.app.lbl_status.configure(text="Furokuya could not read how the game is set.", text_color=COLOR_ERROR)
            self._leave()

        def read() -> Optional[Now]:
            try:
                return look(place, known)
            except Exception as exc:
                logger.error("Could not read how %s is set: %s", place.app_id, exc, exc_info=True)
                return None

        def done(now: Optional[Now]) -> None:
            if now is None:
                failed()
            elif not self.left:
                then(now)

        page._run_off_tk(read, done, "fixes")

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
            Card(key, problem.symbol, problem.name, f"{'Better' if kept[key].said == PARTLY else 'Fixed'} with {_in_words(kept[key])}"
                 if key in kept else problem.signs)
            for key, problem in PROBLEMS.items()
        )
        lines = ("Your fix stays on. Furokuya looks for", "another one to go with it.") if kept else (
            "Furokuya tries one fix at a time.", "You can undo every one of them.")
        more = [Answer("advanced", advanced_page.TITLE)]
        if self.page._running.fixes:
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
            if found is None:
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
        return steps + [
            Step(UNDONE, one.shown, "Didn't help, undone" if one.said == NO else "Skipped")
            for one in tries if one.problem == self.problem and one.said in (NO, SKIPPED)
        ]

    def _skip(self, found: Next) -> None:
        self._note(Try(self.problem, found.fix, SKIPPED, shown=self._shown(found)))
        self.suggest()

    def _offer(self, found: Next, now: Now, before: str) -> None:
        words, it, problem = FIXES[found.fix], self._shown(found), PROBLEMS[self.problem]
        kept = game_fixes.kept(self._tries(), now)
        second = f"{kept[-1].shown} stays on." if kept else "You can undo it."
        texts = _why(found.fix, self.problem, now)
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
            STRIP_READY, head="Why this one", texts=texts, steps=steps,
        )
        answers: Dict[Optional[str], Callable[[], None]] = {
            "skip": lambda: self._skip(found), None: self.ask,
            "yes": lambda: self._make(found, now, lambda: self._show(panel, answers)),
        }
        self._show(panel, answers)

    def _not_installed(self, found: Next, before: str) -> None:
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

    def _nothing_left(self, now: Now, before: str) -> None:
        tried = [one for one in self._tries() if one.problem == self.problem and one.said in (NO, SKIPPED)]
        texts = ["Other players may have found something. If they name another Proton version, you can pick it under Advanced settings."]
        if self.problem == TEXT:
            texts.insert(0, "Some games let you choose another font in their own settings. That can bring back text that is missing.")
        if self.problem == SLOW and game_fixes.is_on(GRAPHICS, now):
            texts.insert(0, "The older graphics mode is on for this game, and it can be slow.")
        if now.state is None:
            texts.append("Steam's launch options could not be read, so some fixes were left out.")
        elif not now.possible:
            texts.append("Some fixes don't work with the Flatpak version of Steam, so they were left out.")
        buttons = [Answer("db", "Look on ProtonDB"), Answer("done", "Done", OUTLINE)]
        if tried:
            buttons.insert(1, Answer("again", "Start over", OUTLINE))
        panel = Panel(
            "No fix left to try", (before or "Furokuya knows no other fix.",
                                   "Furokuya remembers what you tried." if tried else ""),
            tuple(buttons), STRIP_FAILED, furoko.WORRIED, head="What you can still do", texts=tuple(texts), steps=tuple(self._before(now)),
        )

        def open_protondb() -> None:
            self._show(panel, answers)
            name = urllib.parse.quote(self.name)
            address = f"search?q={name}" if self.page.game_data.get("is_non_steam") else f"app/{self.page.app_id}"
            open_link(self.app, f"https://www.protondb.com/{address}")

        def again() -> None:
            self._forget(self.problem)
            self.suggest()

        answers: Dict[Optional[str], Callable[[], None]] = {
            "db": open_protondb, "again": again, "done": self._leave, None: self._leave}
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
        what = GRAPHICS if found.fix == NO_GRAPHICS else found.fix
        change = self._setting(what, found.fix != NO_GRAPHICS, after)
        if found.fix != NO_GRAPHICS and now.state is not None and not now.state.named:
            connection_question.before_change(self.app, change.begin)
        else:
            change.begin()

    def _undo(self, one: Try, then: Callable[[], None], give_up: Callable[[], None]) -> None:
        def after(how: str) -> None:
            if how in (CANCELLED, FAILED):
                give_up()
            else:
                then()

        def undo(now: Now) -> None:
            if not game_fixes.is_proton(one.fix):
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
        panel = Panel(
            "Ready to try", (f"{one.shown} is set for this game." if one.fix != NO_GRAPHICS else "The older graphics mode is off.",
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
            "Did that help?", (f"You tried {_in_words(one)}", f"because {PROBLEMS[one.problem].cause}."),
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
                it = _in_words(one)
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
            "Fixed", (PROBLEMS[one.problem].fixed, f"Furokuya keeps {_in_words(one)} for this game."),
            (Answer("play", "Play"), Answer("done", "Done", OUTLINE)), STRIP_PATCHED, furoko.DONE, head="If something else breaks",
            texts=(f"Press \"{BUTTON}\" again, also when it breaks later in the story. This fix stays on, and Furokuya looks for one to go with it.",
                   "You can see and change everything under Advanced settings."),
        )

        def play() -> None:
            self._finish()
            self.app.run_play(self.page.app_id, self.page.game_data)

        self._show(panel, {"play": play, "done": self._finish, None: self._finish})
