"""What VNDB says about one visual novel: who made it, when, how long it is, and what it is about.

``VNDBScanner`` keeps this in the record of the game, beside what its lists say.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, Mapping

# The fields of a record that come from here. ``details_at`` is there when VNDB was asked, the
# others only when it knew them.
DETAIL_KEYS = ("developer", "released", "length_str", "description", "usual_engine", "details_at")
QUERY_FIELDS = "developers.name, released, length, length_minutes, description"

# The engine belongs to the releases of a novel, not to the novel.
RELEASE_FIELDS = "engine"

# VNDB's own classes, for a novel nobody reported a play time for.
_LENGTHS = {
    1: "Very short (under 2 hours)",
    2: "Short (2 to 10 hours)",
    3: "Medium (10 to 30 hours)",
    4: "Long (30 to 50 hours)",
    5: "Very long (over 50 hours)",
}

_TAG = re.compile(r"\[(/?)(b|i|u|s|quote|spoiler|raw|code|url)(=[^\]\n]*)?\]", re.IGNORECASE)
_DATE = re.compile(r"\d{4}(-\d\d){0,2}")


def plain_text(markup: str) -> str:
    """A VNDB description without its markup. Spoilers are left out, and a link keeps only its text."""
    parts = []
    spoilers = 0  # how many are open
    literal = ""  # inside [raw] or [code] nothing but its own end counts
    position = 0
    for tag in _TAG.finditer(markup):
        closing, name, target = bool(tag.group(1)), tag.group(2).lower(), tag.group(3)
        if literal and not (closing and name == literal):
            continue
        if (name == "url") is not bool(target) and not closing:
            continue  # "[url]" and "[b=1]" are no tags
        if not spoilers:
            parts.append(markup[position:tag.start()])
        position = tag.end()
        if name in ("raw", "code"):
            literal = "" if closing else name
        elif name == "spoiler":
            spoilers = max(0, spoilers - 1) if closing else spoilers + 1
    if not spoilers:  # one that is never closed goes on to the end
        parts.append(markup[position:])
    text = re.sub(r"[ \t]+", " ", "".join(parts).replace("\r\n", "\n"))
    return re.sub(r"\n{3,}", "\n\n", re.sub(r" ?\n ?", "\n", text)).strip()


def _length(novel: Mapping[str, Any]) -> str:
    minutes = novel.get("length_minutes")
    if isinstance(minutes, int) and not isinstance(minutes, bool) and minutes > 0:
        if minutes < 55:
            return f"About {minutes} minutes"
        hours = max(1, round(minutes / 60))
        return f"About {hours} hour{'' if hours == 1 else 's'}"
    length = novel.get("length")
    return _LENGTHS.get(length, "") if isinstance(length, int) else ""


def read_details(novel: Mapping[str, Any]) -> Dict[str, Any]:
    """The fields of a record from VNDB's answer, without the ones it does not know."""
    developers = novel.get("developers")
    names = [
        maker["name"].strip()
        for maker in (developers if isinstance(developers, list) else [])
        if isinstance(maker, dict) and isinstance(maker.get("name"), str)
    ]
    released, description = novel.get("released"), novel.get("description")
    details = {
        "developer": ", ".join(filter(None, names)),
        "released": released if isinstance(released, str) and _DATE.fullmatch(released) else "",  # not "TBA"
        "length_str": _length(novel),
        "description": plain_text(description) if isinstance(description, str) else "",
    }
    return {key: value for key, value in details.items() if value}


def usual_engine(releases: Iterable[Any]) -> str:
    """The engine of all releases that name one, or "" when they name several or none."""
    named = {release.get("engine") for release in releases if isinstance(release, dict)}
    engines = {name.strip() for name in named if isinstance(name, str)} - {""}
    return engines.pop() if len(engines) == 1 else ""
