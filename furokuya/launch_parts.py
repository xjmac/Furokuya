"""Says in plain words what each part of a game's Steam launch options does, and which part is Furokuya's."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Dict, List, Mapping, NamedTuple, Optional, Tuple

from . import game_starter
from .launch_option_words import COMMAND_TOKEN, Word, split_words
from .luna import luna_wrapper_path

_ASSIGNMENT = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=(.*)", re.DOTALL)
OTHERS = "Other programs. Furokuya leaves them as they are"
FOR_THE_GAME = "Handed to the game when it starts"
UNKNOWN = "Furokuya doesn't know this setting, and leaves it as it is"
UNREADABLE = "A quote isn't closed, so Furokuya can't tell the parts apart"
_LANGUAGE, _CARD, _NUMBERS = "The language the game sees", "Which graphics card the game uses", "Shows numbers over the game, such as its speed"
_SYNC = "Turns off one of the ways Proton makes games faster"
# With "" for every value that has no words of its own.
_MEANINGS: Dict[str, Dict[str, str]] = {
    "PROTON_USE_WINED3D": {"": "Older graphics mode", "0": "Newer graphics mode, as usual"},
    "HOST_LC_ALL": {"": _LANGUAGE}, "LC_ALL": {"": _LANGUAGE}, "LANG": {"": _LANGUAGE},
    "TZ": {"": "The time zone the game sees"},
    "PROTON_LOG": {"": "Proton writes a log of every start", "0": "Proton writes no log, as usual"},
    "PROTON_LOG_DIR": {"": "Where Proton writes its log"},
    "WINEDEBUG": {"": "What the log says"},
    "WINEDLLOVERRIDES": {"": "Which Windows files come from the game, and which from Proton"},
    "PROTON_NO_ESYNC": {"": _SYNC}, "PROTON_NO_FSYNC": {"": _SYNC}, "PROTON_NO_NTSYNC": {"": _SYNC},
    "DXVK_HUD": {"": _NUMBERS}, "MANGOHUD": {"": _NUMBERS, "0": "No numbers over the game"},
    "DXVK_FRAME_RATE": {"": "How many pictures a second the game may draw"},
    "DRI_PRIME": {"": _CARD}, "__NV_PRIME_RENDER_OFFLOAD": {"": _CARD}, "__GLX_VENDOR_LIBRARY_NAME": {"": _CARD},
}
_TURNS_ON = {game_starter.LANGUAGE: "Japanese language and time", game_starter.GRAPHICS: "the older graphics mode"}


class Part(NamedTuple):
    text: str
    means: str
    below: str = ""
    ours: Optional[bool] = False  # None: neither Furokuya's nor the user's


def _wrappers(share_dir: Optional[Path]) -> Dict[Path, str]:
    return {game_starter.path(share_dir): "starter", luna_wrapper_path(share_dir): "luna"}


def marked(options: str, share_dir: Optional[Path] = None) -> List[Tuple[str, bool]]:
    """The options cut into pieces, and which of them Furokuya put there."""
    wrappers, pieces, at = _wrappers(share_dir), [], 0
    for word in split_words(options) or []:
        if Path(word.value) in wrappers:
            pieces += [(options[at:word.start], False), (options[word.start:word.end], True)]
            at = word.end
    return [(text, ours) for text, ours in (*pieces, (options[at:], False)) if text]


def parts(options: str, values: Mapping[str, str], records: bool = False, share_dir: Optional[Path] = None) -> List[Part]:
    """``values`` are the settings Furokuya's starter has for this game, and ``records`` says that the next start gets a log."""
    words = split_words(options)
    if words is None:
        return [Part(options, UNREADABLE)]
    game = next((at for at, word in enumerate(words) if COMMAND_TOKEN in word.value), -1)
    if game < 0:  # Steam puts them behind the game
        return [Part(options.strip(), FOR_THE_GAME)] if words else []
    wrappers = _wrappers(share_dir)
    found: List[Part] = []
    others: List[Word] = []

    def close() -> None:
        if others:
            found.append(Part(_from_to(options, others), OTHERS))
            others.clear()

    for word in words[:game]:
        kind, assignment = wrappers.get(Path(word.value)), _ASSIGNMENT.fullmatch(word.value)
        if kind is None and (assignment is None or others):  # behind a program it is a word for that program
            others.append(word)
            continue
        close()
        if kind == "starter":
            found.append(_starter(values, records))
        elif kind is not None:
            found.append(Part(os.path.basename(word.value), "Starts LunaTranslator together with the game", ours=True))
        elif assignment is not None:
            meanings = _MEANINGS.get(assignment[1], {"": UNKNOWN})
            found.append(Part(options[word.start:word.end], meanings.get(assignment[2], meanings[""])))
    close()
    found.append(Part(COMMAND_TOKEN, "The game itself", ours=None))
    if words[game + 1:]:
        found.append(Part(_from_to(options, words[game + 1:]), FOR_THE_GAME))
    return found


def _from_to(options: str, words: List[Word]) -> str:
    return options[words[0].start:words[-1].end]


def _starter(values: Mapping[str, str], records: bool) -> Part:
    on = [name for what, name in _TURNS_ON.items() if game_starter.SETS[what].items() <= values.items()]
    if records:
        on.append("Proton's log for the next start")
    means = f"Turns on {' and '.join(on) if len(on) < 3 else ', '.join(on)}" if on else "Turns on nothing now, and only starts the game"
    return Part(game_starter.NAME, means, " ".join(f"{name}={value}" for name, value in values.items()), True)
