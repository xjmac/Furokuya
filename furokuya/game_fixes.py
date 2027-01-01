"""What to try when a game does not run right, in which order, and what was tried before.

One fix is tried at a time. The user says whether it helped: one that did stays on while the next is tried, because
a game can need several together, and one that did not is taken back. What was tried is kept for each game in
``fixes.json``.

The order comes from player reports on ProtonDB, matched with the engines VNDB names, and from Proton's own
documents. An engine without a rule gets the usual order. What the reports say about videos is counted in
``docs/video-fixes.csv``.
"""

from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple

from . import steam_guard
from .file_lock import file_lock
from .game_starter import GRAPHICS, LANGUAGE, State
from .proton_builds import ProtonUse
from .safe_write import atomic_write_text
from .steam_compat import Setting, Tool

logger = logging.getLogger(__name__)

VIDEO, TEXT, START, PICTURE, CRASH, SLOW = PROBLEMS = ("video", "text", "start", "picture", "crash", "slow")
# LANGUAGE and GRAPHICS are fixes too. NO_GRAPHICS turns that off again, and FILES are Microsoft's own for videos.
GE_11, GE_10, VALVE, NO_GRAPHICS, FILES = "ge-proton-11", "ge-proton-10", "valve-proton", "no-graphics", "video-files"
_VERSIONS = {GE_11: r"GE-Proton ?11\b", GE_10: r"GE-Proton ?10\b", VALVE: r"proton[_ ]\d|Proton \d"}
TRYING, YES, PARTLY, NO, SKIPPED = "", "yes", "partly", "no", "skipped"

_USUAL: Dict[str, Tuple[str, ...]] = {
    VIDEO: (GE_11, GE_10, FILES),
    TEXT: (LANGUAGE,),
    START: (LANGUAGE, GRAPHICS, GE_11),
    PICTURE: (GRAPHICS, GE_11),
    CRASH: (GRAPHICS, LANGUAGE, GE_11),
    SLOW: (NO_GRAPHICS, GE_11, VALVE, GRAPHICS),
}
_BY_ENGINE: Dict[Tuple[str, str], Tuple[str, ...]] = {
    # GE-Proton 11 shows a black picture with sound. What is left is to turn the videos off in the game.
    ("CatSystem2", VIDEO): (GE_10,),
    ("FVP", CRASH): (LANGUAGE, GRAPHICS, GE_11),
    # These games find no DirectX without the older graphics mode, and can crash at a video without the files.
    ("ISM", START): (GRAPHICS, LANGUAGE, GE_11),
    ("ISM", CRASH): (GRAPHICS, FILES, LANGUAGE, GE_11),
    ("ISM", VIDEO): (FILES, GE_11),
    # Most of them crash at a video with GE-Proton 10 alone.
    ("KiriKiri", VIDEO): (GE_11, FILES),
    # In our own tests the older graphics mode made slow games of these two quick. Most other games get slower with it.
    ("ExHibit", SLOW): (NO_GRAPHICS, GRAPHICS, GE_11, VALVE),
    ("Flash Player", SLOW): (NO_GRAPHICS, GRAPHICS, GE_11, VALVE),
}

NOTES_FILE = "fixes.json"
_LOCK_SECONDS = 5.0


class Try(NamedTuple):
    problem: str
    fix: str
    said: str = TRYING  # what the user said about it
    tool: str = ""  # the Proton version it set, by Steam's name
    before: str = ""  # and the one that was set before
    shown: str = ""  # the name of the fix, as the user saw it


class Files(NamedTuple):
    """Microsoft's video files."""

    there: bool = False
    possible: bool = False  # the game ran before, and is not a 64-bit program
    protontricks: bool = False


class Now(NamedTuple):
    """How the game is set now."""

    engine: str
    japanese: Optional[bool]  # whether the novel was written in Japanese. None: not known
    setting: Setting
    proton: Optional[ProtonUse]
    tools: Sequence[Tool]
    state: Optional[State]  # None: the launch options could not be read
    possible: bool  # that Furokuya puts its starter in the launch options
    files: Files = Files()


class Next(NamedTuple):
    fix: str
    tool: Optional[Tool] = None
    missing: bool = False  # the Proton version or the program it needs is not installed


def is_proton(fix: str) -> bool:
    return fix in _VERSIONS


def order(problem: str, engine: str = "", japanese: Optional[bool] = None) -> List[str]:
    """The fixes for this problem, the likeliest first."""
    fixes = _BY_ENGINE.get((engine, problem)) or _USUAL[problem]
    # Text can also be garbled in a translation of another language, so the switch stays for that.
    return [fix for fix in fixes if fix != LANGUAGE or japanese is not False or problem == TEXT]


def tool_for(fix: str, tools: Sequence[Tool]) -> Optional[Tool]:
    """The newest one that is installed."""
    pattern = _VERSIONS[fix]
    return next((tool for tool in tools if any(re.match(pattern, name) for name in (tool.made, tool.shown, tool.name))), None)


def _runs_with(fix: str, now: Now) -> bool:
    """Also when the version has another name, such as "Proton-GE Latest", which ProtonPlus keeps up to date."""
    tool, ran = now.setting.tool, now.proton.name if now.proton is not None else ""
    # Without a setting for the game only the name of the folder is known, from what the game ran with.
    installed = next((one for one in now.tools if (one.name.lower() == tool.lower() if tool else one.shown == ran)), None)
    return any(re.match(_VERSIONS[fix], name) for name in (tool, ran, installed.made if installed else ""))


def is_on(fix: str, now: Now) -> bool:
    if is_proton(fix):
        return _runs_with(fix, now)
    if fix == FILES:
        return now.files.there
    if now.state is None:
        return False
    if fix == NO_GRAPHICS:
        return GRAPHICS not in now.state.on
    return fix in now.state.on | now.state.own


def files_clash(now: Now) -> bool:
    """GE-Proton 11 has a video system of its own, and Microsoft's files take its place. In a test with a KiriKiri game
    the videos worked without them, and stopped the game with them."""
    return _runs_with(GE_11, now)


def in_the_way(now: Now) -> bool:
    """Whether that is why the files cannot be installed."""
    return now.files.possible and not now.files.there and files_clash(now)


def _can_do(fix: str, now: Now) -> bool:
    if fix == FILES:
        return now.files.possible and not in_the_way(now)
    if fix == GE_11 and now.files.there:
        return False
    return is_proton(fix) or now.state is not None and (now.possible or now.state.named)


def in_effect(one: Try, now: Now) -> bool:
    """Whether this fix still is as Furokuya set it. The user may have changed it since."""
    if is_proton(one.fix):
        return bool(one.tool) and one.tool.lower() == now.setting.tool.lower()
    if one.fix in (NO_GRAPHICS, FILES):
        return is_on(one.fix, now)
    return now.state is not None and one.fix in now.state.on


def kept(tries: Sequence[Try], now: Optional[Now] = None) -> List[Try]:
    """The fixes that helped, and still are on when it is known how the game is set ``now``."""
    return [one for one in tries if one.said in (YES, PARTLY) and (now is None or in_effect(one, now))]


def on_trial(tries: Sequence[Try]) -> Optional[Try]:
    """The one the user has not said anything about yet."""
    return next((one for one in tries if one.said == TRYING), None)


def next_fix(problem: str, now: Now, tries: Sequence[Try]) -> Optional[Next]:
    """What to try next, or None when nothing is left."""
    done = {one.fix for one in tries if one.problem == problem and one.said in (NO, SKIPPED)}
    # Another version would take back one that helped.
    keep = {one.fix for one in kept(tries, now)}
    against = {NO_GRAPHICS: GRAPHICS, GRAPHICS: NO_GRAPHICS}
    fixes = order(problem, now.engine, now.japanese)
    for fix in fixes:
        if fix in done or is_on(fix, now) or not _can_do(fix, now) or against.get(fix) in keep:
            continue
        if is_proton(fix) and any(map(is_proton, keep)):
            continue
        if not is_proton(fix):
            return Next(fix, missing=fix == FILES and not now.files.protontricks)
        tool = tool_for(fix, now.tools)
        if tool is not None:
            return Next(fix, tool)
        if fix == fixes[0]:  # the likeliest one is worth getting
            return Next(fix, missing=True)
    return None


def other_proton_first(problem: str, now: Now, tries: Sequence[Try]) -> bool:
    """Whether the files can be tried once the game runs with another version than GE-Proton 11. For when ``next_fix``
    has nothing. A game that this version helped with something keeps it."""
    if FILES not in order(problem, now.engine, now.japanese) or not in_the_way(now):
        return False
    done = any(one.problem == problem and one.fix == FILES and one.said in (NO, SKIPPED) for one in tries)
    return not done and not any(is_proton(one.fix) for one in kept(tries, now))


# ---------------------------------------------------------------- what was tried


def _path(share_dir: Optional[Path]) -> Path:
    return steam_guard.pending_file(share_dir).with_name(NOTES_FILE)


def _load(share_dir: Optional[Path]) -> Dict[str, List[Dict[str, Any]]]:
    try:
        stored = json.loads(_path(share_dir).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        logger.warning("Could not read which fixes were tried: %s", exc)
        return {}
    if not isinstance(stored, dict):
        return {}
    return {app_id: [one for one in tries if isinstance(one, dict)] for app_id, tries in stored.items() if isinstance(tries, list)}


def tries(app_id: str, share_dir: Optional[Path] = None) -> List[Try]:
    """What was tried for this game, the oldest first."""
    found = []
    for one in _load(share_dir).get(app_id, []):
        texts = {name: one.get(name, "") for name in Try._fields}
        if texts["problem"] in PROBLEMS and texts["fix"] and all(isinstance(text, str) for text in texts.values()):
            found.append(Try(**texts))
    return found


def _edit(app_id: str, change: Callable[[List[Dict[str, Any]]], List[Dict[str, Any]]], share_dir: Optional[Path]) -> None:
    """Raises OSError."""
    path = _path(share_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(path.with_name(path.name + ".lock"), _LOCK_SECONDS) as mine:
        if not mine:
            raise OSError("another Furokuya is using it")
        notes = _load(share_dir)
        notes[app_id] = change(notes.get(app_id, []))
        if not notes[app_id]:
            del notes[app_id]
        atomic_write_text(path, json.dumps(notes, indent=1), mode=0o600)


def note(app_id: str, one: Try, share_dir: Optional[Path] = None) -> None:
    """Remember this one, in place of what was noted about the same fix for the same problem. Raises OSError."""
    def change(notes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        others = [n for n in notes if (n.get("problem"), n.get("fix")) != (one.problem, one.fix)]
        return [*others, {**one._asdict(), "at": time.time()}]

    _edit(app_id, change, share_dir)


def forget(app_id: str, problem: Optional[str] = None, fix: Optional[str] = None, share_dir: Optional[Path] = None) -> None:
    """Forget everything about this game, or what was tried in vain for one problem, or one fix for it. Raises OSError."""
    def change(notes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        if problem is None:
            return []
        if fix is not None:
            return [n for n in notes if (n.get("problem"), n.get("fix")) != (problem, fix)]
        return [n for n in notes if n.get("problem") != problem or n.get("said") not in (NO, SKIPPED)]

    if _path(share_dir).exists():
        _edit(app_id, change, share_dir)
