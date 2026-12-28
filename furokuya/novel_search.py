"""Searching VNDB by name or id, and the novel the user chose for a non-Steam game.

A choice is stored with the settings, under the app id of the shortcut, so the library shows the right novel
whatever the title of the shortcut is.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, NamedTuple, Optional, Sequence, Tuple

from . import titles
from .titles import letters as _letters
from .vndb_details import read_details

MAX_FOUND = 20
MOST_IDS = 100  # in one question, a limit of VNDB
FIELDS = (
    "title, alttitle, aliases, titles.lang, titles.title, titles.latin, titles.official, olang, rating, votecount, released, developers.name, "
    "image.url, image.thumbnail, image.sexual"
)
# "v97", "97" is a title, and the address of the page
_ID = re.compile(r"(?:(?:https?://)?(?:www\.)?vndb\.org/)?(v[1-9]\d*)(?:[/?#].*)?", re.IGNORECASE)
_NOVEL_ID = re.compile(r"v[1-9]\d*")
_AND = re.compile(r"(?<![^\W_])and(?![^\W_])")


class Novel(NamedTuple):
    """One answer of VNDB."""

    record: Dict[str, Any]  # what is stored when it is chosen
    original_title: str
    maker: str
    year: str
    image: Dict[str, Any]
    names: Tuple[titles.Name, ...] = ()
    asked: str = ""  # what the user typed to find it

    @property
    def about(self) -> str:
        """What tells it apart from others with a similar title."""
        return self.about_for("")

    def about_for(self, text: str) -> str:
        """The same, with the name that ``text`` was found by when that is none of the two titles."""
        made = ", ".join(filter(None, (self.maker, self.year)))
        return " · ".join(filter(None, (self._other_name(text) or self.original_title, made)))

    def title(self, choice: str) -> str:
        """The title for a game: the name the user searched for, else the one the setting ``choice`` prefers."""
        return titles.found_by(self.names, self.asked) or titles.preferred(
            self.names, self.record["vn_title"], self.original_title, choice
        )

    def _other_name(self, text: str) -> str:
        wanted = _letters(text)
        if not wanted or any(wanted in _letters(title) for title in (self.record["vn_title"], self.original_title)):
            return ""
        return next((name for name in self.record["other_titles"] if wanted in _letters(name)), "")


def without_and(name: str) -> str:
    """``name`` in lower case without the word "and", so that "Cat and Dog", "Cat & Dog" and "Cat Dog" are one name."""
    return _AND.sub(" ", name.lower())


def _other_titles(row: Mapping[str, Any]) -> List[str]:
    """The aliases of a novel and its titles in other languages, each once."""
    aliases, listed = row.get("aliases"), row.get("titles")
    found = [row.get("alttitle")]
    for title in listed if isinstance(listed, list) else []:
        if isinstance(title, dict):
            found += [title.get("title"), title.get("latin")]
    found += aliases if isinstance(aliases, list) else []
    return list(dict.fromkeys(name for name in found if isinstance(name, str) and name.strip() and name != row.get("title")))


def query_for(text: str) -> Optional[Dict[str, Any]]:
    """What to ask VNDB for the text the user typed. None when there is nothing to ask."""
    text = " ".join(text.split())
    if not text:
        return None
    asked = {"fields": FIELDS, "results": MAX_FOUND}
    if found := _ID.fullmatch(text):
        return {**asked, "filters": ["id", "=", found.group(1).lower()]}
    return {**asked, "filters": ["search", "=", text], "sort": "searchrank"}


def query_for_ids(ids: Sequence[str]) -> Dict[str, Any]:
    """What to ask VNDB for these novels, at most MOST_IDS."""
    return {"fields": FIELDS, "results": MOST_IDS, "filters": ["or", *(["id", "=", vn_id] for vn_id in ids)]}


def named(novels: Sequence[Novel], name: str) -> Optional[Novel]:
    """The novel that has exactly this name, as its title or another one of its names. None when several have it.

    "and" and "&" are the same, but a novel that has the name as it is written comes first.
    """
    for spelled in (str, without_and):
        wanted = _letters(spelled(name))
        having = [
            novel for novel in novels if wanted and wanted in (
                _letters(spelled(title))
                for title in (novel.record["vn_title"], novel.original_title, *novel.record["other_titles"])
            )
        ]
        if having:
            return having[0] if len(having) == 1 else None
    return None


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
        "other_titles": _other_titles(row),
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
        tuple(titles.names_of(row)),
    )


def usable(saved: Any) -> Optional[Dict[str, Any]]:
    """The record of a chosen novel, from the settings, the queue or VNDB. None when it names none."""
    if not isinstance(saved, Mapping):
        return None
    vn_id, title = saved.get("vn_id"), saved.get("vn_title")
    if not (isinstance(vn_id, str) and _NOVEL_ID.fullmatch(vn_id) and isinstance(title, str) and title.strip()):
        return None
    rating, votes, language = saved.get("rating"), saved.get("votecount"), saved.get("original_language")
    others = saved.get("other_titles")
    return {
        "vn_id": vn_id,
        "vn_title": title,
        "rating": rating if isinstance(rating, (int, float)) and not isinstance(rating, bool) else None,
        "votecount": votes if isinstance(votes, int) and not isinstance(votes, bool) else 0,
        "original_language": language if isinstance(language, str) else None,
        "other_titles": [title for title in others if isinstance(title, str)] if isinstance(others, list) else [],
    }
