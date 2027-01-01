"""The words for the problems a game can have, and for the fixes Furokuya tries.

What to try, and in which order, is in ``game_fixes``.
"""

from __future__ import annotations

from typing import Dict, NamedTuple, Tuple

from ..game_fixes import (
    CRASH, FILES, GE_10, GE_11, NO_GRAPHICS, PICTURE, SLOW, START, TEXT, VALVE, VIDEO, Now, Try, is_proton,
)
from ..game_starter import GRAPHICS, LANGUAGE

VIDEO_FILES = "Microsoft's video files"
HOW_FILES = (
    "It installs Windows Media Player 9 for this game only. Protontricks downloads it from the internet.",
    "Furokuya copies the game's Proton folder first, so you can still undo it. That takes a few minutes and some space.",
)
WHILE_INSTALLING = "Don't start the game before this is done. You can look around the library in the meantime."
MOVIES_OFF = (
    "Some CatSystem2 games can leave out their videos, and the story goes on. In the game's settings, look for \"Movie Skip\" "
    "under Sound, or for \"Launch System Config\" and then \"Don't play movies\"."
)
IN_THE_WAY = "That version has a video system of its own, and Microsoft's video files can stop a game that runs with it."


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
    FILES: Words(
        VIDEO_FILES, "Try video files", "Install them", HOW_FILES, f"Install {VIDEO_FILES}", "That takes a few minutes",
    ),
}


def why_text(fix: str, problem: str, now: Now) -> Tuple[str, ...]:
    """The reason, with what players of such games reported."""
    why, engine = FIXES[fix].why, now.engine
    if problem == VIDEO and fix == GE_11:
        if engine == "KiriKiri":
            first = "This game is made with KiriKiri. Players tried GE-Proton 11 with 14 such games: the videos played in 11, and only one crashed."
        elif engine in ("BGI/Ethornell", "Artemis Engine", "HuneX"):
            first = f"This game is made with {engine}. Players of such games report that GE-Proton 11 plays the videos."
        else:
            first = "GE-Proton 11 has a new video system. It plays many videos that other versions don't."
        return (first, *why)
    if problem == VIDEO and fix == GE_10:
        if engine == "CatSystem2":
            return ("This game is made with CatSystem2. Players of such games had black videos with GE-Proton 11, and GE-Proton 10-34 worked.", *why)
        return ("It plays videos in another way than GE-Proton 11.", *why)
    if fix == FILES and engine == "KiriKiri":
        return ("This game is made with KiriKiri. Players got the videos of more than 40 such games to play with Microsoft's files.", *why)
    if fix == FILES and engine == "ISM":
        return ("This game is made with ISM. In our own test with such a game it crashed at its first video until it had these files. "
                "It ran with Proton 9.0 and the older graphics mode.", *why)
    if problem == START and fix == GRAPHICS and engine == "ISM":
        return ("This game is made with ISM. Such a game said that it found no DirectX, until this mode was on.", why[1])
    if fix == GE_11:
        return ("Some games only run with another version of Proton. GE-Proton has fixes for single games in it.",)
    if problem == CRASH and fix == LANGUAGE and engine == "FVP":
        return ("This game is made with FVP. Players of two such games report that they crash without this.", why[1])
    if problem == START and fix == LANGUAGE:
        return (why[0], 'One sign of that is a box that says "Syntax error" when the game starts.', why[1])
    if problem == SLOW and fix == GRAPHICS:
        if engine in ("ExHibit", "Flash Player"):
            return (f"This game is made with {engine}. In our own tests this mode made slow games of that kind run well.",
                    "It draws the game in an older way.")
        return ("It draws the game in an older way. Most games get slower with it, but a few only run well like this.",)
    return why


def in_words(one: Try) -> str:
    """A fix in the middle of a sentence."""
    if is_proton(one.fix) or one.fix == FILES:
        return one.shown
    first = one.shown[0] if one.fix == LANGUAGE else one.shown[0].lower()
    return f"the {first}{one.shown[1:]}"


def question(one: Try) -> str:
    """The line on the page of a game with a fix that waits for an answer."""
    return f"You tried {in_words(one)} because {PROBLEMS[one.problem].cause}. Did it help?"
