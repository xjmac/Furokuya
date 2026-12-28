"""Which game the name of a patch folder or archive means.

One cleaner is used for the names of patches and of games. A name is compared as
it is first, then without what is usually added to it ("Patch", "[English]",
"v1.2"), so an exact title always wins over a shortened one.

VNDB often lists several Steam apps under one title. All of them are kept as
candidates, and the volume in the patch name, then the games that are installed
or owned, decide between them. When that leaves several, nothing is chosen.
"""

import functools
import hashlib
import json
import logging
import re
import unicodedata
from pathlib import Path
from typing import Any, Dict, FrozenSet, Iterable, Iterator, List, NamedTuple, Optional, Sequence, Set, Tuple

from . import archive_types, utils
from .archive_types import later_volume, strip_archive_suffix
from .safe_write import atomic_write_text
from .steam_addons import Addon
from .utils import ensure_private_cache_dir, extract_part_numbers, labelled_part_numbers

logger = logging.getLogger(__name__)

_MARKS = str.maketrans("", "", "™®©℠")
_ROMAN = {
    "i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6", "vii": "7", "viii": "8", "ix": "9", "x": "10",
}
_PART_WORDS = {"volume": "vol", "chapter": "ch", "episode": "ep"}
_PART_LABEL = re.compile(r"\b(?:part|pt|vol|ch|ep) (?=\d)")
_JOINED_PART = re.compile(r"\b(part|vol|volume|ch|chapter|ep|episode)(?=\d)")

_LANGUAGE = r"english|eng|en|japanese|jpn|jp|chinese|chs|cht|cn|german|ger|de|french|fra|fr|spanish|esp|es|russian|rus|ru"
_ADDED = (
    r"perfect\s+edition|edition|patch(?:es)?|steam|dlc|uncensored|uncensor|decensored|decensor|restoration"
    r"|adult(?:\s+content)?|nsfw|r[\s-]?18|18\s*\+|18\s+plus"
)
# "[English]", "(18+ Patch)": brackets that hold nothing but such words.
_TAG = re.compile(rf"[\[(【]\s*(?:(?:{_ADDED}|{_LANGUAGE}|translation)[\s,/&+-]*)+[\])】]")
_ENDING = re.compile(rf"(?:(?<=[\s\-:~,.])|^)(?:{_ADDED}|english|eng|en|translation)[\s\-:~,.!]*$")
_ANYWHERE = re.compile(
    r"\b(?:perfect\s+edition|edition|r-?18|patch|steam|dlc|uncensored|restoration)\b|(?<!\w)18\s*\+|\b18\s+plus\b"
)
_VERSION = re.compile(r"(?<![^\W_])(?:v|ver(?:sion)?[\s.]*)\d+(?:\.\d+)*[a-z]?(?![^\W_])")
_GLUED = re.compile(r"(r-?18|18\s*\+)(?=patch|dlc)")
_RAR_VOLUME = re.compile(r"\.part(\d+)$")
_SMALL_WORDS = frozenset({"the", "a", "an", "edition"})
# Joined names shorter than this fit too much.
_MIN_JOINED = 4
# Bytes. A smaller database is quick enough to work out each time.
_WORTH_KEEPING = 500_000

# Words that say what a file is, not which game it is for.
_GENERIC = frozenset(
    "patch r18 r 18 plus adult uncensored uncensor decensored decensor restoration nsfw english eng en translation "
    "voice voices sound sounds bgm music movie movies video videos image images cg art text script scripts font fonts "
    "data file files game update fix hotfix main base extra extras bonus common full steam dlc edition perfect "
    "part vol ch ep v ver version install installer setup content contents append".split()
)


def _readable(text: str) -> str:
    return unicodedata.normalize("NFKC", str(text).translate(_MARKS)).casefold().replace("_", " ")


def _plain_words(text: str) -> List[str]:
    readable = _readable(text).replace("+", " plus ").replace("&", " and ")
    words = re.findall(r"\w+", _JOINED_PART.sub(r"\1 ", readable))
    if not words:
        words = readable.split()  # a title of symbols only
    return [(word.lstrip("0") or "0") if word.isdecimal() else word for word in words]


def title_key(text: str) -> str:
    """The words of a title in one spelling: "Sample™ VN: Vol.02" and "sample vn vol 2" are the same."""
    return " ".join(_ROMAN.get(word) or _PART_WORDS.get(word) or word for word in _plain_words(text))


def _without_spaces(text: str) -> str:
    joined = "".join(_plain_words(text))
    return joined if len(joined) >= _MIN_JOINED else ""


def _strip_endings(text: str) -> str:
    text = _GLUED.sub(r"\1 ", _TAG.sub(" ", text)).strip()
    while True:
        shorter = _ENDING.sub("", text).rstrip(" -:~,")
        if shorter == text or not shorter.strip():
            return text
        text = shorter


def _names_something(text: str) -> bool:
    """False when only part numbers and words such as "patch" are left."""
    return any(word not in _GENERIC and not (word.isdecimal() and int(word) < 18) for word in title_key(text).split())


def is_generic(name: str) -> bool:
    """True for a file or folder name that does not say which game it is for, such as "Patch 2024" or "Voice"."""
    words = title_key(_GLUED.sub(r"\1 ", _VERSION.sub(" ", _readable(strip_archive_suffix(name))))).split()
    return all(word in _GENERIC or word.isdecimal() for word in words)


def repeats(name: str, longer: str) -> bool:
    """True when ``name`` says no more than ``longer`` does: "sample_patch" in "Sample VN"."""
    short, full = PatchName(name), PatchName(longer)
    return bool(short.keys and full.keys) and f" {short.keys[-1]} " in f" {full.keys[0]} "


# "Sample: Deluxe Edition", "Sample HD Remaster", "Sample Director's Cut". Databases of games and novels
# rarely have an entry for each edition.
_EDITION_WORD = (
    r"(?:all[\s-]ages|anniversary|\d+(?:st|nd|rd|th)|collector['’]?s?|complete|definitive|deluxe|digital|director['’]?s"
    r"|enhanced|extended|final|full|game\s+of\s+the\s+year|goty|hd|international|limited|premium|remastered|special"
    r"|standard|ultimate)"
)
_EDITION_ENDING = re.compile(
    rf"(?:(?<=[\s\-–—:~,.(\[])|^)(?:(?:the\s+)?(?:{_EDITION_WORD}\s+)+(?:edition|version|ver\.?)|director['’]?s\s+cut"
    r"|[\-–—:]\s[^\-–—:]+\sedition|(?:hd\s+)?remaster(?:ed)?|hd|(?:完全|通常|限定|豪華|廉価|新装|hd|フルボイス)版)[\s\-–—:~,.!)\]]*$"
)


def without_edition(title: str) -> str:
    """The title without what names an edition, a version or a language, in lower case."""
    text = " ".join(_VERSION.sub(" ", _TAG.sub(" ", _readable(title))).split())
    while True:
        shorter = _EDITION_ENDING.sub("", text)
        if shorter == text:
            shorter = _strip_endings(text)
        shorter = shorter.rstrip(" -–—:~,.([")
        if shorter == text or not _names_something(shorter):
            return text
        text = shorter


def search_names(title: str) -> List[str]:
    """What to search a database for: the title, and then without its edition when it names one."""
    if not title.strip():
        return []
    shorter = without_edition(title)
    return [title] if title_key(shorter) in ("", title_key(title)) else [title, shorter]


def _title_forms(title: str) -> Tuple[Set[str], ...]:
    """The spellings two titles are compared by, the strictest first."""
    keys = {title_key(title), title_key(without_edition(title))} - {""}
    joined = {_without_spaces(title), _without_spaces(without_edition(title))} - {""}
    unlabelled = {key for key in (_PART_LABEL.sub("", key) for key in keys) if _names_something(key)}
    return {title_key(title)} - {""}, keys, joined, unlabelled


def find_title(title: str, entries: Sequence[Iterable[Any]]) -> Optional[int]:
    """Index of the entry that has ``title`` among its titles, or None. The closest spelling wins, then the first one."""
    wanted = _title_forms(title)
    known = [
        [_title_forms(name) for name in names if isinstance(name, str) and name] for names in entries
    ]
    for level, forms in enumerate(wanted):
        for index, names in enumerate(known):
            if any(forms & name[level] for name in names):
                return index
    return None


class PatchName:
    """The name of a patch, or a title, cut back step by step to the title in it."""

    def __init__(self, name: str) -> None:
        #: N of a lone "Sample.partN.rar" from 2: the patch for part N, or a piece without its first one.
        base, self.later_volume = later_volume(str(name))
        plain = strip_archive_suffix(base)
        readable = _readable(plain)
        # ".part1" may be the first piece of an archive, or the game's own part.
        volume = _RAR_VOLUME.search(readable) if plain != base else None
        shorter = _strip_endings(readable[:volume.start()] if volume else readable)
        unversioned = _strip_endings(_VERSION.sub(" ", shorter))
        bare = _ANYWHERE.sub(" ", unversioned)
        steps = [readable, *(step for step in (shorter, unversioned, bare) if _names_something(step))]
        #: From the full name to the shortest form, without repeats.
        self.keys: List[str] = [key for key in dict.fromkeys(map(title_key, steps)) if key]
        #: The same without spaces: "SampleVN".
        self.joined: List[str] = [key for key in dict.fromkeys(map(_without_spaces, steps)) if key]
        self.parts: Set[float] = extract_part_numbers(unversioned)
        #: A number that rules out other parts, but may not be one.
        self.maybe_parts: Set[float] = {float(volume.group(1))} if volume else set()
        if self.later_volume:
            number = self.later_volume
            self.keys = [f"{key}{label} {number}" for key in self.keys for label in (" part", " vol", "")]
            self.joined = [f"{key}{label}{number}" for key in self.joined for label in ("part", "vol", "")]
            self.parts.add(float(number))


def _words(key: str) -> Optional[str]:
    """The words of a key in any order, each as often as it is there, with the numbers in their order."""
    words = [word for word in key.split() if word not in _SMALL_WORDS]
    if not words:
        return None
    return " ".join([*sorted(words), "\n", *(word for word in words if word.isdecimal())])


class _Titles:
    """Titles of apps, looked up by the forms of a name. The strictest look-up comes first."""

    def __init__(self) -> None:
        self.exact: Dict[str, Dict[str, None]] = {}
        self.short: Dict[str, Dict[str, None]] = {}
        self.words: Dict[str, Dict[str, None]] = {}
        self.joined: Dict[str, Dict[str, None]] = {}
        #: The game's own title "Sample Vol. 2" as "sample 2".
        self.unlabelled: Dict[str, Dict[str, None]] = {}

    def add(self, app_id: str, title: str, own: bool = True) -> List[str]:
        """Index ``title`` and return its keys. ``own`` is False for the title of a patch."""
        name = PatchName(title)
        for index, key in enumerate(name.keys):
            (self.short if index else self.exact).setdefault(key, {})[app_id] = None
            words = _words(key)
            if words is not None:
                self.words.setdefault(words, {})[app_id] = None
            unlabelled = _PART_LABEL.sub("", key)
            if own and unlabelled != key and _names_something(unlabelled):
                self.unlabelled.setdefault(unlabelled, {})[app_id] = None
        for joined in name.joined:
            self.joined.setdefault(joined, {})[app_id] = None
        return name.keys


class _Database:
    """The titles of the VNDB database file. Read once for each state of the file."""

    _loaded: Dict[str, Tuple[Tuple[int, int], "_Database"]] = {}

    def __init__(self, entries: Dict[str, Any]) -> None:
        self.titles = _Titles()
        self.names: Dict[str, List[str]] = {}
        self.with_patch: Set[str] = set()
        self.releases: Dict[str, Set[str]] = {}
        for raw_id, entry in entries.items():
            app_id = str(raw_id)
            if app_id.startswith("_") or not isinstance(entry, dict):
                continue
            names = [entry.get("steam_title") or entry.get("title"), entry.get("vn_title")]
            self.names[app_id] = [name for name in names if isinstance(name, str) and name]
            for name in self.names[app_id]:
                self.titles.add(app_id, name)
            if entry.get("has_18plus_en_patch"):
                self.with_patch.add(app_id)
            releases = entry.get("patch_releases")
            for release in releases if isinstance(releases, list) else ():
                title = release.get("title") if isinstance(release, dict) else None
                if isinstance(title, str) and title:
                    for key in self.titles.add(app_id, title, own=False):
                        self.releases.setdefault(key, set()).add(app_id)

    @classmethod
    def load(cls, path: Optional[Path]) -> "_Database":
        """Raises ``OSError`` or ``ValueError`` when the file cannot be used."""
        if path is None or not path.exists():
            return cls({})
        info = path.stat()
        state = (info.st_mtime_ns, info.st_size)
        known = cls._loaded.get(str(path))
        if known is None or known[0] != state:
            known = (state, cls._stored(path, state) or cls._read(path, state))
            cls._loaded = {str(path): known}
        return known[1]

    @classmethod
    def _read(cls, path: Path, state: Tuple[int, int]) -> "_Database":
        with open(path, "r", encoding="utf-8") as handle:
            entries = json.load(handle)
        if not isinstance(entries, dict):
            raise ValueError("not a JSON object")
        made = cls(entries)
        if state[1] >= _WORTH_KEEPING:
            stored = _titles_file()
            try:
                ensure_private_cache_dir(stored.parent)
                atomic_write_text(stored, json.dumps({"made_of": _made_of(path, state), **made._packed()}), mode=0o600)
            except OSError as exc:
                logger.warning("Could not store the titles: %s", exc)
        return made

    @classmethod
    def _stored(cls, path: Path, state: Tuple[int, int]) -> Optional["_Database"]:
        """What was made of this file before. Working out all spellings of 10,000 titles takes a Steam Deck seconds."""
        if state[1] < _WORTH_KEEPING:
            return None
        try:
            kept = json.loads(_titles_file().read_text(encoding="utf-8"))
            return cls._unpacked(kept) if kept["made_of"] == _made_of(path, state) else None
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            logger.warning("Could not use the stored titles, they are worked out again: %s", exc)
            return None

    def _packed(self) -> Dict[str, Any]:
        return {
            "titles": vars(self.titles),
            "names": self.names,
            "with_patch": sorted(self.with_patch),
            "releases": {key: sorted(app_ids) for key, app_ids in self.releases.items()},
        }

    @classmethod
    def _unpacked(cls, kept: Dict[str, Any]) -> "_Database":
        made = cls({})
        for name in vars(made.titles):
            setattr(made.titles, name, dict(kept["titles"][name]))
        made.names, made.with_patch = dict(kept["names"]), set(kept["with_patch"])
        made.releases = {key: set(app_ids) for key, app_ids in kept["releases"].items()}
        return made


def _titles_file() -> Path:
    return Path.home() / ".cache" / "furokuya" / "titles.json"


def _made_of(path: Path, state: Tuple[int, int]) -> List[Any]:
    return [_rules(), str(path), *state]


@functools.lru_cache(maxsize=1)
def _rules() -> str:
    """Another value once Furokuya or Python may split titles in another way."""
    code = b"".join(Path(str(module)).read_bytes() for module in (__file__, archive_types.__file__, utils.__file__))
    return f"{hashlib.sha256(code).hexdigest()} {unicodedata.unidata_version}"


class Match(NamedTuple):
    """``app_id`` is the game a name means. When that is not clear it is None, and ``candidates`` may hold some."""

    app_id: Optional[str]
    title: Optional[str]
    candidates: Tuple[Tuple[str, str], ...] = ()


NO_MATCH = Match(None, None)


def in_doubt(match: Match) -> Match:
    """The game of ``match`` as something to ask about."""
    return Match(None, None, ((match.app_id, match.title or ""),)) if match.app_id else match


class TitleIndex:
    """All known titles: the games in Steam, and the VNDB database."""

    def __init__(
        self,
        installed: Dict[str, Dict[str, Any]],
        owned: Dict[str, Dict[str, Any]],
        database: Optional[Path] = None,
        addons: Optional[Dict[str, Addon]] = None,
    ) -> None:
        self._database = _Database({})
        self._titles = _Titles()
        self._steam_names: Dict[str, str] = {}
        self._steam_keys: Dict[str, List[str]] = {}
        self._installed: FrozenSet[str] = frozenset(
            str(app_id) for app_id, game in installed.items() if game.get("is_installed", True)
        )
        self._owned: FrozenSet[str] = frozenset(str(app_id) for app_id in (*installed, *owned))
        #: The game of each add-on. A patch for "Sample VN Season 2" goes into the folder of "Sample VN".
        self.game_of: Dict[str, str] = {
            app_id: addon.game for app_id, addon in (addons or {}).items() if addon.game in self._owned
        }
        for app_id, game in {**owned, **installed}.items():
            name = game.get("name")
            if str(app_id) in self.game_of and (addons or {})[str(app_id)].name:
                name = (addons or {})[str(app_id)].name
            if isinstance(name, str) and name and not name.startswith("Steam App #"):
                self._steam_names[str(app_id)] = name
                self._steam_keys[str(app_id)] = self._titles.add(str(app_id), name)
        self._known: Dict[str, Match] = {}
        self.database_path = database

    def load_database(self) -> None:
        """Raises ``OSError`` or ``ValueError`` when the file cannot be used; the games in Steam still match."""
        self._known = {}
        self._database = _Database.load(self.database_path)

    def owns(self, app_id: str) -> bool:
        return app_id in self._owned

    def name(self, app_id: str) -> str:
        return next(iter(self._own_titles(app_id)), f"App {app_id}")

    def _own_titles(self, app_id: str) -> List[str]:
        """The game's own titles. What Steam calls it comes first: VNDB may have one title for all volumes."""
        steam_name = self._steam_names.get(app_id)
        return [*([steam_name] if steam_name else []), *self._database.names.get(app_id, [])]

    def contradicts(self, app_id: str, parts: Iterable[float]) -> bool:
        """True when ``parts`` are those of another volume than the game's."""
        wanted = set(parts)
        if not wanted:
            return False
        own = next(filter(None, (PatchName(title).parts for title in self._own_titles(app_id))), set())
        return bool(wanted - own) and bool(own - wanted)

    def confirms(self, app_id: str, name: PatchName) -> bool:
        """True when the game's titles bear out the part numbers in ``name``."""
        if not name.parts:
            return True
        own = [PatchName(title) for title in self._own_titles(app_id)]
        if any(key == title.keys[0] for title in own if title.keys for key in name.keys):
            return True
        if name.parts <= set().union(*(title.parts for title in own)):
            return True
        # A patch release that VNDB lists for this one Steam app.
        return any(self._database.releases.get(key) == {app_id} for key in name.keys)

    def _lookups(self, name: PatchName) -> Iterator[List[str]]:
        """The apps each look-up finds, the strictest look-up first."""
        both = (self._titles, self._database.titles)
        for key in name.keys:
            yield list({**both[0].exact.get(key, {}), **both[1].exact.get(key, {})})
        for key in name.keys:
            yield list({**both[0].short.get(key, {}), **both[1].short.get(key, {})})
        for key in name.keys:
            form = _words(key)
            if form is not None:
                yield list({**both[0].words.get(form, {}), **both[1].words.get(form, {})})
        for key in name.joined:
            yield list({**both[0].joined.get(key, {}), **both[1].joined.get(key, {})})
        for key in name.keys:
            # "Sample 2" for "Sample Vol. 2". A single "I" is no part number elsewhere, so look at them all here.
            numbers = {float(word) for word in key.split() if word.isdecimal()}
            found = {**both[0].unlabelled.get(key, {}), **both[1].unlabelled.get(key, {})}
            yield [app_id for app_id in found if not self.contradicts(app_id, numbers)]

    def match(self, query: str) -> Match:
        """The game ``query`` names, or the ones it may be for."""
        if not query:
            return NO_MATCH
        known = self._known.get(query)
        if known is None:
            known = self._known[query] = self._for_games(self._look_up(query))
        return known

    def _for_games(self, match: Match) -> Match:
        """``match`` with the game in place of its add-ons."""
        if match.app_id in self.game_of:
            game = self.game_of[str(match.app_id)]
            return Match(game, self.name(game))
        if not any(app_id in self.game_of for app_id, _title in match.candidates):
            return match
        left: Dict[str, str] = {}
        for app_id, title in match.candidates:
            game = self.game_of.get(app_id, app_id)
            left.setdefault(game, title if game == app_id else self.name(game))
        if len(left) == 1 and len(match.candidates) > 1:
            return Match(*next(iter(left.items())))
        return Match(None, None, tuple(left.items()))

    def _look_up(self, query: str) -> Match:
        name = PatchName(query)
        match = next(filter(None, (self._decide(found, name) for found in self._lookups(name))), NO_MATCH)
        if name.maybe_parts and match.app_id:
            # "Sample.part1.rar" names "Sample Part 1", or is the first piece of "Sample".
            other = self.match(name.keys[-1])
            either = {match.app_id: match.title or "", **dict(other.candidates)}
            if other.app_id:
                either.setdefault(other.app_id, other.title or "")
            if len(either) > 1:
                return Match(None, None, tuple(either.items()))
        return in_doubt(match) if name.later_volume else match

    def _decide(self, found: List[str], name: PatchName) -> Optional[Match]:
        left = [app_id for app_id in found if not self.contradicts(app_id, name.parts | name.maybe_parts)]
        if not left:
            return None
        for group in (self._installed, self._owned, self._database.with_patch):
            best = [app_id for app_id in left if app_id in group]
            if best:
                left = best
                break
        if len(left) > 1:
            for key in name.keys:
                named = [app_id for app_id in left if self._steam_keys.get(app_id, [None])[0] == key]
                if named:
                    left = named if len(named) == 1 else left
                    break
        if len(left) == 1 and self.confirms(left[0], name):
            return Match(left[0], self.name(left[0]))
        return Match(None, None, tuple((app_id, self.name(app_id)) for app_id in left))

    def match_in_folder(self, archive: str, folder: Match, folder_name: str) -> Match:
        """The game of an archive whose own name does not say it, in a folder that does.

        A volume in the archive's name still counts: "Vol. 2.zip" is not for the first one.
        """
        name = PatchName(archive)
        parts = labelled_part_numbers(_VERSION.sub(" ", _readable(strip_archive_suffix(archive))))
        parts = parts - name.maybe_parts
        if not parts:
            return folder
        match = self._with_part(archive, parts, folder, folder_name)
        return in_doubt(match) if name.later_volume else match

    def _with_part(self, archive: str, parts: Set[float], folder: Match, folder_name: str) -> Match:
        both = self.match(f"{folder_name} {strip_archive_suffix(archive)}")
        if both.app_id or both.candidates:
            return both
        candidates = ((folder.app_id, folder.title or ""),) if folder.app_id else folder.candidates
        left = tuple((app_id, title) for app_id, title in candidates if not self.contradicts(app_id, parts))
        if folder.app_id and left and parts <= set().union(
            *(PatchName(title).parts for title in self._own_titles(folder.app_id))
        ):
            return folder
        return Match(None, None, left)
