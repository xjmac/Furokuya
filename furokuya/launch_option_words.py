"""Find and remove Furokuya's wrappers in Steam launch-option text.

Steam hands launch options to a shell, so the text is read as shell words
(quotes, backslashes, ``$HOME`` and ``~``) instead of being searched for the
path. The wrapper is removed only where that leaves the same command without
it:

- in command position: ``"W" %command%``, ``PROTON_LOG=1 "W" %command%``;
- in front of ``%command%`` after a program that runs its arguments, which is
  where Furokuya puts it: ``gamemoderun "W" %command%``. Another wrapper of Furokuya may stand between the two.

Anything else that names the wrapper (``bash "W" %command%``,
``VAR=W %command%``, ``bash -c "W ..."``) is left as it is. The file Furokuya keeps
at the wrapper's path runs the game, so such an option still works.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import List, NamedTuple, Optional

COMMAND_TOKEN = "%command%"
WRAPPER_NAMES = frozenset({"luna-launch", "furokuya-launch"})

_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
_HOME_VAR = re.compile(r"\$(?:HOME(?![A-Za-z0-9_])|\{HOME\})")

# Programs that read their first argument as a script. Taking the wrapper away
# would hand them the game's executable instead.
_INTERPRETERS = frozenset({
    ".", "ash", "bash", "busybox", "dash", "eval", "fish", "ksh", "node", "perl",
    "python", "python2", "python3", "ruby", "sh", "source", "zsh",
})


class Word(NamedTuple):
    start: int
    end: int
    value: str      # after quote removal, with $HOME and a leading ~ filled in
    command: int    # number of the simple command the word belongs to
    redirect: bool  # a redirection target, not an argument


def _home() -> str:
    return os.path.expanduser("~")


def split_words(text: str) -> Optional[List[Word]]:
    """The shell words of ``text``, or None when a quote is not closed."""
    words: List[Word] = []
    home = _home()
    command = 0
    redirect = False
    pos, size = 0, len(text)
    while pos < size:
        char = text[pos]
        if char in " \t":
            pos += 1
            continue
        if char in ";|&()<>\n":
            start = pos
            while pos < size and text[pos] in ";|&()<>\n":
                pos += 1
            if "<" in text[start:pos] or ">" in text[start:pos]:
                redirect = True
            else:
                command += 1
                redirect = False
            continue
        start = pos
        parts: List[str] = []
        while pos < size and text[pos] not in " \t;|&()<>\n":
            char = text[pos]
            if char == "'":
                end = text.find("'", pos + 1)
                if end < 0:
                    return None
                parts.append(text[pos + 1:end])
                pos = end + 1
            elif char == '"':
                pos += 1
                while pos < size and text[pos] != '"':
                    home_var = _HOME_VAR.match(text, pos)
                    if home_var:
                        parts.append(home)
                        pos = home_var.end()
                    elif text[pos] == "\\" and pos + 1 < size and text[pos + 1] in '$`"\\':
                        parts.append(text[pos + 1])
                        pos += 2
                    else:
                        parts.append(text[pos])
                        pos += 1
                if pos >= size:
                    return None
                pos += 1
            elif char == "\\" and pos + 1 < size:
                parts.append(text[pos + 1])
                pos += 2
            elif char == "~" and pos == start and (pos + 1 == size or text[pos + 1] in "/ \t"):
                parts.append(home)
                pos += 1
            else:
                home_var = _HOME_VAR.match(text, pos)
                if home_var:
                    parts.append(home)
                    pos = home_var.end()
                else:
                    parts.append(char)
                    pos += 1
        words.append(Word(start, pos, "".join(parts), command, redirect))
        redirect = False
    return words


def _is_wrapper(value: str, wrapper_path: Path) -> bool:
    return bool(value) and Path(value) == Path(wrapper_path)


def _spellings(wrapper_path: Path) -> List[str]:
    path = str(wrapper_path)
    found = [path]
    prefix = _home().rstrip("/") + "/"
    if path.startswith(prefix):
        rest = path[len(prefix):]
        found += [f"$HOME/{rest}", f"${{HOME}}/{rest}", f"~/{rest}"]
    return found


def names_wrapper(text: str, wrapper_path: Path) -> bool:
    """True when ``text`` names exactly the wrapper, not merely a longer path that starts with it."""
    raw = text or ""
    if Path(wrapper_path).name not in raw:
        return False
    if any(_is_wrapper(word.value, wrapper_path) for word in split_words(raw) or []):
        return True
    paths = "|".join(re.escape(item) for item in _spellings(wrapper_path))
    return re.search(rf"(?<![\w./~-])(?:{paths})(?![\w./-])", raw) is not None


def _removable(words: List[Word], index: int) -> bool:
    word = words[index]
    if word.redirect:
        return False
    same = [item for item in words if item.command == word.command and not item.redirect]
    place = same.index(word)
    before = [item for item in same[:place] if not _ASSIGNMENT.match(item.value)]
    after = same[place + 1:]
    if not before:
        # Command position. Alone it is only removable when nothing else depends on it.
        return bool(after) or all(item.command == word.command for item in words)
    if any(os.path.basename(item.value) in _INTERPRETERS for item in before):
        return False
    while after and os.path.basename(after[0].value) in WRAPPER_NAMES:
        after = after[1:]
    return bool(after) and COMMAND_TOKEN in after[0].value


def strip_wrapper(text: str, wrapper_path: Path) -> str:
    """``text`` without the wrapper, or ``text`` itself when that cannot be done safely.

    ``names_wrapper`` on the result tells the two apart. Text that never held
    the wrapper comes back unchanged.
    """
    raw = text or ""
    if not names_wrapper(raw, wrapper_path):
        return raw
    result = raw
    while True:
        words = split_words(result)
        if words is None:
            return raw
        for index, word in enumerate(words):
            if _is_wrapper(word.value, wrapper_path) and _removable(words, index):
                # The spaces after it go too. The user's own text keeps its spacing.
                result = result[:word.start] + result[word.end:].lstrip(" \t")
                break
        else:
            break
    if names_wrapper(result, wrapper_path):
        return raw
    result = result.strip()
    return "" if result == COMMAND_TOKEN else result
