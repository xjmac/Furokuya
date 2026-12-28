"""One entry for what belongs together: a game with its add-ons, and the parts of one visual novel."""

import re
from typing import Any, Dict, List, Mapping, MutableMapping, NamedTuple, Optional, Sequence, Tuple

from .steam_addons import Addon

_BETWEEN = " -–—:~,.|("
# "Season" in "Sample VN - Season 1" belongs to the number behind it.
_PART_WORDS = {
    "season", "chapter", "ch", "volume", "vol", "part", "pt", "episode", "ep", "act", "book", "route", "arc", "disc",
}
_ONLY_SMALL_WORDS = {"the", "a", "an"}


def _plain(word: str) -> str:
    return word.casefold().strip(_BETWEEN + ")")


def _title_words(names: Sequence[str]) -> int:
    """How many words from the start of these names are the title they share."""
    split = [name.split() for name in names]
    shared = 0
    for words in zip(*split):
        if len({_plain(word) for word in words}) > 1:
            break
        shared += 1
    while shared and _plain(split[0][shared - 1]) in {"", *_PART_WORDS}:
        shared -= 1
    return 0 if all(_plain(word) in _ONLY_SMALL_WORDS for word in split[0][:shared]) else shared


def shared_title(names: Sequence[str]) -> str:
    """The title these names begin with, without "Season" or a dash at its end. "" when they share none."""
    return " ".join(names[0].split()[:_title_words(names)]).rstrip(_BETWEEN) if names else ""


def part_name(name: str, title: str) -> str:
    """What ``name`` adds to the shared ``title``: "Season 2". The whole name when it adds nothing."""
    words = name.split()
    count = len(title.split())
    if not title or [_plain(word) for word in words[:count]] != [_plain(word) for word in title.split()]:
        return name
    rest = " ".join(words[count:]).lstrip(_BETWEEN)
    if rest.count(")") > rest.count("("):
        rest = rest.replace(")", "", 1)
    return rest or name


def in_order(name: str) -> List[Tuple[int, int, str]]:
    """A sort key that puts "Ch.10" behind "Ch.9"."""
    return [(0, int(piece), "") if piece.isdecimal() else (1, 0, piece) for piece in re.split(r"(\d+)", name.casefold()) if piece]


def fold_addons(games: MutableMapping[str, Any], addons: Mapping[str, Addon]) -> None:
    """Take the add-ons out of the library ``games`` whose game is in it too.

    The game gets ``addons``: the names of the ones that are installed with it. "Sample VN - Season 1" is
    called "Sample VN" then, because it holds the other seasons as well.
    """
    folded: Dict[str, Dict[str, str]] = {}  # by game and add-on: the name of the add-on
    for app_id, addon in addons.items():
        game = games.get(addon.game)
        if game is None or addon.game == app_id:
            continue
        own = games.get(app_id)
        if own is not None and own.get("path"):
            continue  # it has a folder of its own after all
        if own is not None:
            del games[app_id]
            folded.setdefault(addon.game, {})[app_id] = addon.name or str(own.get("name") or "")
    for app_id, names in folded.items():
        game = games[app_id]
        name = str(game.get("name") or "")
        title = shared_title([name, *filter(None, names.values())])
        rest = part_name(name, title)
        if rest != name and re.match(r"(?:[^\W\d]+[\s.]*)?\d", rest):
            game["name"] = title
        installed = {names[one] for one in map(str, game.get("installed_addons") or ()) if names.get(one)}
        if installed:
            game["addons"] = sorted((part_name(one, title) for one in installed), key=in_order)


def includes(addons: Optional[Sequence[str]]) -> str:
    """The add-ons of a game in a sentence, or ""."""
    if not addons:
        return ""
    if len(addons) > 4:
        return f"Includes {len(addons)} add-ons."
    return f"Includes {' and '.join(filter(None, (', '.join(addons[:-1]), addons[-1])))}."


class Novel(NamedTuple):
    """A visual novel that is several games: parts, or editions."""

    title: str
    parts: Tuple[Tuple[str, str], ...]  # the app id of each, and what it is called beside the title

    def name_of(self, app_id: str) -> str:
        return next((name for part, name in self.parts if part == app_id), "")


def find_novels(games: Mapping[str, Mapping[str, Any]]) -> Dict[str, Novel]:
    """The novels that are several of these games, by the app id of each part. They share a page on VNDB."""
    by_page: Dict[str, List[str]] = {}
    for app_id, game in games.items():
        page = (game.get("vndb") or {}).get("vn_id")
        if page:
            by_page.setdefault(str(page), []).append(str(app_id))
    novels: Dict[str, Novel] = {}
    for app_ids in by_page.values():
        if len(app_ids) < 2:
            continue
        names = {app_id: str(games[app_id].get("name") or "") for app_id in app_ids}
        title = shared_title(list(names.values()))
        parts = {app_id: part_name(name, title) for app_id, name in names.items()}
        for app_id, name in parts.items():
            if games[app_id].get("is_non_steam") and list(parts.values()).count(name) > 1:
                parts[app_id] = f"{name} (not from Steam)"
        ordered = sorted(parts.items(), key=lambda part: (part[1] != names[part[0]], in_order(part[1])))
        novel = Novel(title or str(games[app_ids[0]]["vndb"].get("vn_title") or names[app_ids[0]]), tuple(ordered))
        novels.update(dict.fromkeys(app_ids, novel))
    return novels
