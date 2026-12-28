"""Searching VNDB by name or id, and the novel the user chose for a non-Steam game.

A choice is stored with the settings, under the app id of the shortcut, so the library shows the right novel
whatever the title of the shortcut is.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, NamedTuple, Optional

from .vndb_details import read_details

MAX_FOUND = 20
FIELDS = (
    "title, alttitle, olang, rating, votecount, released, developers.name, image.url, image.thumbnail, image.sexual"
)
# "v97", "97" is a title, and the address of the page
_ID = re.compile(r"(?:(?:https?://)?(?:www\.)?vndb\.org/)?(v[1-9]\d*)(?:[/?#].*)?", re.IGNORECASE)
_NOVEL_ID = re.compile(r"v[1-9]\d*")


class Novel(NamedTuple):
    """One answer of VNDB."""

    record: Dict[str, Any]  # what is stored when it is chosen
    original_title: str
    maker: str
    year: str
    image: Dict[str, Any]

    @property
    def about(self) -> str:
        """What tells it apart from others with a similar title."""
        made = ", ".join(filter(None, (self.maker, self.year)))
        return " · ".join(filter(None, (self.original_title, made)))


def query_for(text: str) -> Optional[Dict[str, Any]]:
    """What to ask VNDB for the text the user typed. None when there is nothing to ask."""
    text = " ".join(text.split())
    if not text:
        return None
    asked = {"fields": FIELDS, "results": MAX_FOUND}
    if found := _ID.fullmatch(text):
        return {**asked, "filters": ["id", "=", found.group(1).lower()]}
    return {**asked, "filters": ["search", "=", text], "sort": "searchrank"}


def read_novels(answer: Any) -> Optional[List[Novel]]:
    """The novels in an answer, best first. None when it is no answer."""
    rows = answer.get("results") if isinstance(answer, dict) else None
    if not isinstance(rows, list):
        return None
    return [novel for novel in map(_read, rows) if novel is not None]


def _read(row: Any) -> Optional[Novel]:
    if not isinstance(row, dict):
        return None
    rating, image = row.get("rating"), row.get("image")
    is_number = isinstance(rating, (int, float)) and not isinstance(rating, bool)
    record = usable({
        "vn_id": row.get("id"),
        "vn_title": row.get("title"),
        "rating": round(rating / 10.0, 1) if is_number and rating else None,
        "votecount": row.get("votecount"),
        "original_language": row.get("olang"),
    })
    if record is None:
        return None
    details = read_details(row)
    other = row.get("alttitle")
    return Novel(
        record,
        other if isinstance(other, str) and other != record["vn_title"] else "",
        details.get("developer", ""),
        details.get("released", "")[:4],
        image if isinstance(image, dict) else {},
    )


def usable(saved: Any) -> Optional[Dict[str, Any]]:
    """The record of a chosen novel, from the settings, the queue or VNDB. None when it names none."""
    if not isinstance(saved, Mapping):
        return None
    vn_id, title = saved.get("vn_id"), saved.get("vn_title")
    if not (isinstance(vn_id, str) and _NOVEL_ID.fullmatch(vn_id) and isinstance(title, str) and title.strip()):
        return None
    rating, votes, language = saved.get("rating"), saved.get("votecount"), saved.get("original_language")
    return {
        "vn_id": vn_id,
        "vn_title": title,
        "rating": rating if isinstance(rating, (int, float)) and not isinstance(rating, bool) else None,
        "votecount": votes if isinstance(votes, int) and not isinstance(votes, bool) else 0,
        "original_language": language if isinstance(language, str) else None,
    }
