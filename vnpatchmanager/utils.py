"""
Shared utilities for Visual Novel Patch Manager (VNPM).
"""

import logging
import os
import re
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


def find_database_file(explicit_path: Optional[Path] = None) -> Path:
    """
    Locates the bundled or cached VNDB visual novel database file.
    Searches standard installation, repository, and user cache locations.
    """
    if explicit_path and explicit_path.exists():
        return explicit_path

    candidates = [
        Path(__file__).parent.parent / "vndb_steam_database.json",
        Path(__file__).parent / "vndb_steam_database.json",
        Path.home() / ".local/share/vnpm/vndb_steam_database.json",
        Path.home() / ".cache/vnpatchmanager/vndb_cache.json"
    ]
    for c in candidates:
        if c.exists():
            return c
    return candidates[0]


def user_folder(text: object) -> Optional[Path]:
    """The folder a user typed: without spaces around it and with ``~`` expanded. None when there is none."""
    typed = str(text or "").strip()
    if not typed:
        return None
    try:
        return Path(typed).expanduser()
    except RuntimeError:  # "~name" without such a user
        return Path(typed)


def redact_secret(value, secret) -> str:
    """Text of ``value`` with the secret removed, for log lines and messages."""
    text = str(value)
    if isinstance(secret, str) and secret:
        text = text.replace(secret, "***")
    return text


def ensure_private_cache_dir(path: Path) -> None:
    """Create `path`. Set mode 0700 only when the directory name is vnpatchmanager.

    Ancestors such as `~/.cache` keep the mode mkdir already applied. Any other
    directory name is created and left unchanged so tests can use a temporary parent.
    """
    path.mkdir(parents=True, exist_ok=True)
    if path.name != "vnpatchmanager":
        return
    os.chmod(path, 0o700)


_ROMAN_PARTS = {
    "i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6, "vii": 7, "viii": 8, "ix": 9, "x": 10,
}
_PART_WORD = r"(?:part|pt|vol(?:ume)?|ch(?:apter)?|offence|ep(?:isode)?)"
# "18+" is an age rating.
_PART_VALUE = r"(?!18\s*\+)\d{1,3}(?:\.\d)?(?![\d])"
_LABELLED_PART = re.compile(
    rf"\b{_PART_WORD}[\s.:#-]*({_PART_VALUE}(?:(?:\s*[&,+]\s*|\s+and\s+|[-~]){_PART_VALUE})*)", re.I
)
_LABELLED_ROMAN = re.compile(rf"\b{_PART_WORD}[\s.:#-]+([ivx]+)\b", re.I)
_ORDINAL_PART = re.compile(rf"\b(\d+)(?:st|nd|rd|th)\s+{_PART_WORD}\b", re.I)
# A number at the end of a title, or before its subtitle or volume. Larger numbers
# belong to the title ("Sample 2000"), and a single I, V or X is as often a word.
_BARE_PART = re.compile(
    r"[^\W\d_][^:]*?\s#?(\d{1,2}(?:\.5)?|ii|iii|iv|vi|vii|viii|ix)"
    rf"(?=\s*$|\s*[:~]|\s+[-–—]\s|\s+{_PART_WORD}[\s.]*\d)",
    re.I,
)
_LARGEST_BARE_PART = 17


def labelled_part_numbers(title: str) -> set[float]:
    """The numbers of ``title`` that say what they count: Part I, Vol.2, Vol. 1-3, 2nd chapter."""
    text = (title or "").replace("_", " ")
    parts: set[float] = set()
    for match in _LABELLED_PART.finditer(text):
        parts.update(float(value) for value in re.findall(r"\d+(?:\.\d)?", match.group(1)))
        for first, last in re.findall(r"(\d+)[-~](\d+)", match.group(1)):
            if int(last) - int(first) < 20:
                parts.update(float(value) for value in range(int(first), int(last)))
    for match in _LABELLED_ROMAN.finditer(text):
        value = _ROMAN_PARTS.get(match.group(1).lower())
        if value:
            parts.add(value)
    for match in _ORDINAL_PART.finditer(text):
        parts.add(int(match.group(1)))
    return parts


def extract_part_numbers(title: str) -> set[float]:
    """
    The part numbers of a title: Part I -> 1, Vol.2 -> 2, Vol. 5.5 -> 5.5, 1st offence -> 1.

    Also a small number, or a Roman one from II, at the end of the title or before
    its subtitle ("Title 2", "Title III: Subtitle"). A number that belongs to the
    title ("Title 2000", "Title 18+") is not a part.
    """
    parts = labelled_part_numbers(title)
    bare = _BARE_PART.match((title or "").replace("_", " ").strip())
    if bare:
        text = bare.group(1).lower()
        value = _ROMAN_PARTS.get(text) or float(text)
        if 0 < value <= _LARGEST_BARE_PART:
            parts.add(value)
    return parts
