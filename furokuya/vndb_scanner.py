import json
import logging
import math
import re
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Optional, cast
import requests
from . import novel_search
from .file_lock import file_lock
from .safe_write import atomic_write_text
from .types import PatchRelease, VNInfo
from .utils import ensure_private_cache_dir, extract_part_numbers, find_database_file as _find_db
from .vndb_details import DETAIL_KEYS, QUERY_FIELDS, RELEASE_FIELDS, read_details, usual_engine

logger = logging.getLogger(__name__)

VNDB_SNAPSHOT_SQL = '''
WITH steam_releases AS (
    SELECT DISTINCT
        e.value AS steam_appid,
        rel.id AS steam_rel_id,
        rel.title AS steam_rel_title,
        rel.minage AS steam_minage,
        rel.uncensored AS steam_uncensored,
        rel.patch AS steam_patch,
        eng.name AS engine,
        COALESCE(rel.released, 20100101) AS steam_released,
        v.id AS vn_id,
        v.title AS vn_title,
        v.olang,
        concat_ws(E'\\n', v.alias, (
            SELECT string_agg(concat_ws(E'\\n', t.title, t.latin), E'\\n' ORDER BY t.lang) FROM vn_titles t WHERE t.id = v.id
        )) AS other_titles,
        v.c_rating,
        v.c_votecount
    FROM extlinks e
    JOIN releases_extlinks re ON re.link = e.id
    JOIN releases rel ON rel.id = re.id
    JOIN releases_vn rv ON rv.id = rel.id
    JOIN vn v ON v.id = rv.vid
    LEFT JOIN engines eng ON eng.id = rel.engine
    WHERE e.site = 'steam'
),
patch_releases AS (
    SELECT DISTINCT
        sr.steam_appid,
        rel.id AS patch_release_id,
        rel.title AS patch_title,
        rel.minage,
        COALESCE(rel.released, 20300101) AS patch_released
    FROM steam_releases sr
    JOIN releases_vn rv ON rv.vid = sr.vn_id
    JOIN releases rel ON rel.id = rv.id
    JOIN releases_lang rl ON rl.id = rel.id
    WHERE rel.patch = true
      AND (rel.minage = 18 OR rel.uncensored = true)
      AND rl.lang = 'en'
)
SELECT
    sr.steam_appid,
    sr.steam_rel_id,
    sr.steam_rel_title,
    sr.steam_minage,
    sr.steam_uncensored,
    sr.steam_patch,
    sr.engine,
    sr.steam_released,
    sr.vn_id,
    sr.vn_title,
    sr.olang,
    sr.other_titles,
    sr.c_rating,
    sr.c_votecount,
    pr.patch_release_id,
    pr.patch_title,
    pr.minage,
    pr.patch_released
FROM steam_releases sr
LEFT JOIN patch_releases pr ON pr.steam_appid = sr.steam_appid;
'''

# Words in the title of a patch that make it one for the Steam version, whenever it was released.
_STEAM_PATCH_WORDS = (
    "steam", "uncensor", "restoration", "r-18", "adult patch", "18+ patch", "18+ dlc", "director",
)
_EDITION_OF_RELEASE = re.compile(
    r"(?i)\s*[-~–—]\s*(?:censored|all-ages|steam|download|package|english)?\s*(?:edition|version|ver\.?|release)\b.*$"
)

# A row of the snapshot has these, or None.
_ROW_TYPES: dict[str, tuple[type, ...]] = {
    "vn_id": (str,),
    "vn_title": (str,),
    "olang": (str,),
    "other_titles": (str,),
    "steam_rel_title": (str,),
    "steam_minage": (int,),
    "steam_uncensored": (bool,),
    "steam_patch": (bool,),
    "steam_released": (int,),
    "engine": (str,),
    "c_rating": (int, float),
    "c_votecount": (int,),
    "patch_release_id": (str,),
    "patch_title": (str,),
    "minage": (int,),
    "patch_released": (int,),
}
# The same for a stored record. A value of another kind is left out when it is read.
_RECORD_TYPES: dict[str, tuple[type, ...]] = {
    "vn_id": (str,),
    "vn_title": (str,),
    "steam_title": (str,),
    "vndb_url": (str,),
    "original_language": (str,),
    "other_titles": (list,),
    "engine": (str,),
    "rating": (int, float),
    "votecount": (int,),
    "patch_releases": (list,),
    "developer": (str,),
    "released": (str,),
    "length_str": (str,),
    "description": (str,),
    "usual_engine": (str,),
    "details_at": (int, float),
}


_OTHER_NOVELS = "_other_novels"  # in the cache file, beside the records by app id
_SYNC_FAILING_SINCE = "_sync_failing_since"  # there too: the first failure to fetch the whole list after it last worked
_NOVELS_BY_NAME = "_novels_by_name"  # there too: what VNDB said about the names of non-Steam games


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _usable_record(entry: Any) -> Any:
    """A stored record without the values that would break its readers. None when it is no record."""
    if not isinstance(entry, dict):
        return None
    wrong = [key for key, types in _RECORD_TYPES.items() if entry.get(key) is not None and not isinstance(entry[key], types)]
    if wrong:
        entry = {key: value for key, value in entry.items() if key not in wrong}
    patches = entry.get("patch_releases")
    if patches is None or not all(isinstance(patch, dict) for patch in patches):
        entry = {**entry, "patch_releases": [patch for patch in patches or [] if isinstance(patch, dict)]}
    return entry


def _date_number(date: Any) -> Optional[int]:
    """A date of the VNDB API as the snapshot has it: "2021-04" is 20210499. None for "TBA"."""
    if not isinstance(date, str) or not re.fullmatch(r"\d{4}(-\d\d){0,2}", date):
        return None
    return int(date.replace("-", "").ljust(8, "9"))


class VNDBScanner:
    """Scans Steam AppIDs against VNDB (Visual Novel Database) to identify Visual Novels and 18+ English patches."""

    API_URL = "https://api.vndb.org/kana/release"
    NOVEL_URL = "https://api.vndb.org/kana/vn"
    SNAPSHOT_URL = "https://query.vndb.org/"
    CACHE_FILE = Path.home() / ".cache" / "furokuya" / "vndb_cache.json"
    CACHE_TTL_SECONDS = 86400 * 7 # 7 days (bundled DB provides instant offline baseline)

    NEGATIVE_TTL_SECONDS = 86400  # "not a VN" answers are rechecked daily
    MAX_PAGES = 20  # 50 results per page
    BATCH_SIZE = 15  # apps asked about in one scan, so that VNDB does not refuse the queries

    SCHEMA_VERSION = 3

    # How long a save waits for another Furokuya process that writes the cache.
    LOCK_SECONDS = 5.0

    # Seconds to wait for a connection before giving up (the read timeout stays
    # longer), and how long later queries skip the network after one failed.
    CONNECT_TIMEOUT = 3
    OFFLINE_RETRY_SECONDS = 120.0
    _offline_at: Optional[float] = None

    def _mark_offline(self) -> None:
        self._offline_at = time.monotonic()

    def clear_offline(self) -> None:
        """Forget a recent failure so the next query tries to connect (a manual Scan)."""
        self._offline_at = None

    def is_offline(self) -> bool:
        """True while VNDB was unreachable a moment ago (queries are skipped)."""
        if self._offline_at is None:
            return False
        if time.monotonic() - self._offline_at < self.OFFLINE_RETRY_SECONDS:
            return True
        self._offline_at = None
        return False

    # A clock that is a little ahead of the one that made a time stamp is no reason to doubt it.
    CLOCK_TOLERANCE = 300

    @classmethod
    def _age(cls, stamp: Any) -> Optional[float]:
        """Seconds since a stored time, or None when it is none, or in the future: the clock was wrong then."""
        if not _is_number(stamp):
            return None
        age = time.time() - stamp
        return max(age, 0.0) if age >= -cls.CLOCK_TOLERANCE else None

    @classmethod
    def _stamp(cls, entry: Any) -> float:
        """When a record was made, or 0 when that is not known."""
        stamp = entry.get("cached_at") if isinstance(entry, dict) else None
        return 0.0 if stamp is None or cls._age(stamp) is None else stamp

    def _entry_expired(self, entry: VNInfo) -> bool:
        """True when a cached answer is older than its time to live.

        Positive answers last CACHE_TTL_SECONDS, negatives the shorter
        NEGATIVE_TTL_SECONDS. A positive without a timestamp (older cache
        files) is kept; a negative without one is rechecked.
        """
        if entry.get("is_vn") and entry.get("cached_at") is None:
            return False
        age = self._age(entry.get("cached_at"))
        return age is None or age > (self.CACHE_TTL_SECONDS if entry.get("is_vn") else self.NEGATIVE_TTL_SECONDS)

    @classmethod
    def find_database_file(cls, explicit_path: Optional[Path] = None) -> Path:
        return _find_db(explicit_path)

    def __init__(
        self,
        cache_file: Optional[Path] = None,
        bundled_db_path: Optional[Path] = None,
        session: Optional[requests.Session] = None,
    ):
        self.cache_file = cache_file or self.CACHE_FILE
        self.bundled_db_path = bundled_db_path or self.find_database_file()
        self._session = session or requests.Session()
        ensure_private_cache_dir(self.cache_file.parent)
        self.bundled_db = self._load_bundled_db()
        self._bundled_languages: Optional[dict[str, str]] = None
        # Calls that change ``cache`` in place now. It is not replaced under them.
        self._updates = 0
        self._unsaved = False
        # App -> when it was last asked about. One that VNDB does not answer must not keep others waiting.
        self._asked: dict[str, float] = {}
        self._updates_lock = threading.Lock()
        # One question about details at a time: the page of a game may be built again while it waits.
        self._details_lock = threading.Lock()
        # One download of the whole list at a time: a scan and the button in Settings may want it at once.
        self._sync_lock = threading.Lock()
        self._cache_stamp = self._file_stamp()
        self.cache = self._load_cache()

    def _load_bundled_db(self) -> dict[str, Any]:
        db_path = self.find_database_file(self.bundled_db_path)
        if db_path and db_path.exists():
            try:
                with open(db_path, "r", encoding="utf-8") as f:
                    return self._usable_records(json.load(f))
            except Exception as e:
                logger.error(f"Error loading bundled VNDB database: {e}")
        return {}

    @staticmethod
    def _as_record(entry: Any) -> Optional[VNInfo]:
        """``entry`` when it is a record. The files also hold things that are none."""
        return cast(VNInfo, entry) if isinstance(entry, dict) else None

    @classmethod
    def _as_novel(cls, entry: Any) -> Optional[VNInfo]:
        """``entry`` when it is the record of a visual novel."""
        record = cls._as_record(entry)
        return record if record and record.get("is_vn") else None

    @staticmethod
    def _usable_records(data: Any) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise ValueError("not a JSON object")
        checked = {key: value if key.startswith("_") else _usable_record(value) for key, value in data.items()}
        return {key: value for key, value in checked.items() if value is not None or key.startswith("_")}

    def _read_cache_file(self) -> Optional[dict[str, Any]]:
        """The on-disk cache when it is a JSON object of the current schema, else None."""
        if not self.cache_file.exists():
            return None
        try:
            with open(self.cache_file, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (ValueError, OSError) as e:
            logger.warning(f"Failed to load cache: {e}")
            return None
        if not isinstance(data, dict):
            logger.warning("Ignoring VNDB cache %s: not a JSON object", self.cache_file)
            return None
        if data.get("_schema_version") != self.SCHEMA_VERSION:
            return None
        return self._usable_records(data)

    def _file_stamp(self) -> Optional[tuple[int, ...]]:
        """Differs after every write to the cache file, also two within one second."""
        try:
            info = self.cache_file.stat()
        except OSError:
            return None
        return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size

    @contextmanager
    def _updating(self) -> Iterator[None]:
        with self._updates_lock:
            self._updates += 1
        try:
            yield
        finally:
            with self._updates_lock:
                self._updates -= 1

    def reload_if_changed(self) -> bool:
        """Read the cache again when another Furokuya process wrote it. Never uses the network.

        A new dict takes the place of the old one, so a reader that still goes
        through the old one is not disturbed. A file that is damaged, or gone,
        changes nothing.
        """
        with self._updates_lock:
            stamp = self._file_stamp()
            if self._updates or stamp is None or stamp == self._cache_stamp:
                return False
            self._cache_stamp = stamp  # first: a damaged file is reported once
            data = self._read_cache_file()
            if data is None:
                return False
            unsaved, self.cache = self.cache if self._unsaved else {}, data
            self._take_newer(unsaved)
            return True

    def _load_cache(self) -> dict[str, Any]:
        data = self._read_cache_file()
        if data is not None:
            return data
        return {"_schema_version": self.SCHEMA_VERSION}

    def _take_newer(self, other: dict[str, Any]) -> None:
        """Take over from ``other`` what is missing here, or was asked later than here."""
        for key, value in other.items():
            if key in ("_last_snapshot_sync", _SYNC_FAILING_SINCE):
                if self._age(value) is not None and (self._age(self.cache.get(key)) is None or value > self.cache[key]):
                    self.cache[key] = value
            elif key not in self.cache:
                self.cache[key] = value
            elif key == _OTHER_NOVELS and isinstance(value, dict):
                mine_too = self._other_novels()
                self.cache[key] = {
                    **value, **{vn_id: self._with_details(record, value.get(vn_id)) for vn_id, record in mine_too.items()}
                }
            elif key == _NOVELS_BY_NAME and isinstance(value, dict):
                merged = self._novels_by_name()
                for name, answer in value.items():
                    if name not in merged or self._stamp(answer) > self._stamp(merged[name]):
                        merged[name] = answer
                self.cache[key] = merged
            elif not key.startswith("_"):
                mine = self.cache[key]
                newer, older = (value, mine) if self._stamp(value) > self._stamp(mine) else (mine, value)
                self.cache[key] = self._with_details(newer, older)

    @classmethod
    def _with_details(cls, record: Any, other: Any) -> Any:
        """``record`` with the details of ``other``, when those are of the same novel and newer than its own."""
        if not isinstance(record, dict) or not isinstance(other, dict):
            return record
        theirs, mine = cls._age(other.get("details_at")), cls._age(record.get("details_at"))
        if not record.get("vn_id") or record["vn_id"] != other.get("vn_id") or theirs is None:
            return record
        if mine is not None and mine <= theirs:
            return record
        return cls._replace_details(record, other)

    @staticmethod
    def _replace_details(record: Mapping[str, Any], details: Mapping[str, Any]) -> dict[str, Any]:
        kept = {key: value for key, value in record.items() if key not in DETAIL_KEYS}
        return {**kept, **{key: details[key] for key in DETAIL_KEYS if key in details}}

    def _save_cache(self) -> bool:
        """Write the cache through a unique temp file under a cross-process lock.

        Of each entry the newer one is kept, so two processes no longer undo
        each other's results. What could not be saved stays in memory for the next save.
        """
        self._unsaved = True
        try:
            lock = self.cache_file.with_name(self.cache_file.name + ".lock")
            with file_lock(lock, self.LOCK_SECONDS) as locked:
                if not locked:
                    logger.warning("The VNDB cache was not saved: another Furokuya process is using it")
                    return False
                self._take_newer(self._read_cache_file() or {})
                self.cache["_schema_version"] = self.SCHEMA_VERSION
                atomic_write_text(self.cache_file, json.dumps(self.cache), mode=0o600)
                self._cache_stamp = self._file_stamp()
                self._unsaved = False
                return True
        except Exception as e:
            logger.error(f"Failed to save cache: {e}")
            return False

    def get_cached_vns(self) -> dict[str, VNInfo]:
        """Returns all known visual novels currently in bundled database or cache without making network requests."""
        cached_vns: dict[str, VNInfo] = {}
        # 1. Baseline from bundled snapshot
        for aid_str, entry in self.bundled_db.items():
            if novel := self._as_novel(entry):
                cached_vns[aid_str] = novel
        # 2. User cache overrides and updates
        # A copy: the page of a game may store details meanwhile, on another thread.
        for aid_str, entry in list(self.cache.items()):
            if novel := self._as_novel(entry):
                cached_vns[aid_str] = novel
        return cached_vns

    def catalog_state(self) -> tuple:
        """Another value once other visual novels are known, for what is made of all of them."""
        novels = sum(1 for entry in list(self.cache.values()) if self._as_novel(entry))
        return id(self.bundled_db), len(self.bundled_db), id(self.cache), novels, self.cache.get("_last_snapshot_sync")

    def stored_details(self, vn_id: str) -> dict[str, Any]:
        """What is known about one novel (``DETAIL_KEYS``). Empty when VNDB was never asked."""
        for source in (self.cache, self.bundled_db, self._other_novels()):
            for entry in list(source.values()):
                if isinstance(entry, dict) and entry.get("vn_id") == vn_id and self._age(entry.get("details_at")) is not None:
                    return {key: entry[key] for key in DETAIL_KEYS if key in entry}
        return {}

    def details_outdated(self, vn_id: str) -> bool:
        """True when VNDB should be asked about this novel."""
        stored = self.stored_details(vn_id)
        age = self._age(stored.get("details_at"))
        # An older Furokuya did not ask for the engine, or VNDB did not answer that question.
        return age is None or "usual_engine" not in stored or age > self.CACHE_TTL_SECONDS

    def load_details(self, vn_id: str) -> Optional[dict[str, Any]]:
        """Ask VNDB about one novel, unless the answer is stored, and store it. None when there is no answer.

        Uses the network, so not for the Tk thread. VNDB learns nothing but the id.
        """
        if not re.fullmatch(r"v\d+", vn_id):
            return None
        with self._details_lock:
            if not self.details_outdated(vn_id):
                return self.stored_details(vn_id)
            answer = self._post_query(
                {"filters": ["id", "=", vn_id], "fields": QUERY_FIELDS, "results": 1}, url=self.NOVEL_URL
            )
            found = answer.get("results") if isinstance(answer, dict) else None
            if not isinstance(found, list):
                return None
            novel = found[0] if found and isinstance(found[0], dict) else {}
            details = {**read_details(novel), "details_at": time.time()}
            releases = self._post_query_all({
                "filters": ["and", ["vn", "=", ["id", "=", vn_id]], ["platform", "=", "win"], ["patch", "!=", True]],
                "fields": RELEASE_FIELDS, "results": 100,
            }) if novel else {"results": [], "complete": True}
            if releases and releases.get("complete"):
                details["usual_engine"] = usual_engine(cast(list, releases["results"]))
            elif known := self.stored_details(vn_id).get("usual_engine"):
                details["usual_engine"] = known
            self._store_details(vn_id, details)
            return details

    def _store_details(self, vn_id: str, details: dict[str, Any]) -> None:
        with self._updating():
            changed = False
            for app_id, entry in self.get_cached_vns().items():
                known = self.cache.get(app_id, entry)
                # A game VNDB does not list any more is not brought back by this.
                if entry.get("vn_id") == vn_id and isinstance(known, dict) and known.get("is_vn"):
                    self.cache[app_id] = self._replace_details(entry, details)
                    changed = True
            if not changed:  # it has no game on Steam
                self.cache[_OTHER_NOVELS] = {**self._other_novels(), vn_id: {"vn_id": vn_id, **details}}
            self._save_cache()

    def _other_novels(self) -> dict[str, Any]:
        """The details of novels that are not on Steam, by their VNDB id."""
        stored = self.cache.get(_OTHER_NOVELS)
        checked = {key: _usable_record(value) for key, value in stored.items()} if isinstance(stored, dict) else {}
        return {key: value for key, value in checked.items() if value is not None}

    def search_novels(self, text: str) -> Optional[list[novel_search.Novel]]:
        """The visual novels VNDB finds for a name, an id or the address of a page. None when it did not answer.

        Uses the network, so not for the Tk thread. VNDB learns nothing but the text.
        """
        query = novel_search.query_for(text)
        if query is None:
            return []
        return novel_search.read_novels(self._post_query(query, url=self.NOVEL_URL))

    def novels_with(self, ids: list[str]) -> list[novel_search.Novel]:
        """These novels as VNDB has them now, without the ones it did not answer for. Uses the network."""
        found: list[novel_search.Novel] = []
        for start in range(0, len(ids), novel_search.MOST_IDS):
            query = novel_search.query_for_ids(ids[start:start + novel_search.MOST_IDS])
            answer = novel_search.read_novels(self._post_query(query, url=self.NOVEL_URL))
            if answer is None:
                break
            found += answer
        return found

    def _novels_by_name(self) -> dict[str, Any]:
        stored = self.cache.get(_NOVELS_BY_NAME)
        return {name: answer for name, answer in stored.items() if isinstance(answer, dict)} if isinstance(stored, dict) else {}

    def novel_named(self, name: str) -> Optional[VNInfo]:
        """The novel VNDB has under this name, when ``ask_for_names`` found one. Never uses the network."""
        return self.record_of(self._novels_by_name().get(name.casefold()))

    def ask_for_names(self, names: Iterable[str]) -> None:
        """Ask VNDB which novels have these names, and remember the answers. Uses the network.

        For games the downloaded list does not have, because that has only novels with a Steam release. A novel
        counts only when it alone has exactly this name. An answer is asked for again when it is as old as that
        of a Steam game may get, and stays until there is a new one.
        """
        with self._updating():
            known = self._novels_by_name()
            waiting = sorted(
                {name.casefold() for name in names if self._entry_expired(cast(VNInfo, known.get(name.casefold(), {})))},
                key=lambda name: (self._asked.get(name, 0.0), name),
            )
            answers: dict[str, Any] = {}
            for name in waiting[:self.BATCH_SIZE]:
                self._asked[name] = time.monotonic()
                novels = self.search_novels(name)
                if novels is None:
                    break
                novel = novel_search.named(novels, name)
                answers[name] = {**(novel.record if novel else {}), "is_vn": novel is not None, "cached_at": time.time()}
            if answers:
                self.cache[_NOVELS_BY_NAME] = {**self._novels_by_name(), **answers}
                self._save_cache()

    def steam_app_of(self, vn_id: str) -> str:
        """The app id of a novel on Steam, or "" when it is not there. The game itself rather than an addition to it."""
        apps = [(bool(entry.get("is_addon")), app_id) for app_id, entry in self.get_cached_vns().items() if entry.get("vn_id") == vn_id]
        return min(apps, key=lambda app: (app[0], len(app[1]), app[1]))[1] if apps else ""

    def record_of(self, chosen: Any) -> Optional[VNInfo]:
        """The record of a novel the user chose: the one of its Steam game when there is one."""
        novel = novel_search.usable(chosen)
        if novel is None:
            return None
        app_id = self.steam_app_of(novel["vn_id"])
        if app_id:
            return self.get_cached_vns()[app_id]
        return cast(VNInfo, {
            **novel, **self.stored_details(novel["vn_id"]), "is_vn": True, "vndb_url": f"https://vndb.org/{novel['vn_id']}",
        })

    def outdated_ids(self, app_ids: Iterable[str]) -> list[str]:
        """The apps Furokuya does not know as visual novels, or knows from too long ago."""
        known = self.get_cached_vns()
        return [
            aid for aid in map(str, app_ids)
            if aid not in known or known[aid].get("is_vn") and self._entry_expired(known[aid])
        ]

    def check_app_ids(self, app_ids: list[str], on_batch_complete=None) -> dict[str, VNInfo]:
        """
        Takes a list of Steam AppIDs, resolves against bundled DB and local cache instantly (<0.01s).
        Returns a dict of {app_id: vn_info}.
        """
        with self._updating():
            return self._check_app_ids(app_ids, on_batch_complete)

    def _check_app_ids(self, app_ids: list[str], on_batch_complete) -> dict[str, VNInfo]:
        results: dict[str, VNInfo] = {}
        to_query = []

        for aid_str in dict.fromkeys(map(str, app_ids)):
            cached_entry = self._as_record(self.cache.get(aid_str))
            if cached_entry and not self._entry_expired(cached_entry):
                if cached_entry.get("is_vn"):
                    results[aid_str] = cached_entry
                continue
            if cached_entry and cached_entry.get("is_vn"):
                # The answer until there is a newer one. The bundled database is older.
                results[aid_str] = cached_entry
            else:
                bundled_entry = self._as_record(self.bundled_db.get(aid_str))
                if bundled_entry is not None:
                    if bundled_entry.get("is_vn"):
                        results[aid_str] = bundled_entry
                    continue
            # Shortcuts have larger numbers. VNDB knows Steam's own only.
            if aid_str.isdecimal() and 0 < int(aid_str) < 2 ** 31:
                to_query.append(aid_str)

        if on_batch_complete:
            on_batch_complete(results.copy(), len(app_ids) - len(to_query), len(app_ids))

        if not to_query:
            return results

        # For remaining truly uncached AppIDs, do a quick batch query if online (limited to max 15 to prevent 429)
        try:
            # First what was not asked about since Furokuya started, and of that what is not known at all.
            batch = sorted(to_query, key=lambda aid: (
                self._asked.get(aid, 0.0), self.cache.get(aid) is not None, self._stamp(self.cache.get(aid))
            ))[:self.BATCH_SIZE]
            self._asked.update(dict.fromkeys(batch, time.monotonic()))
            data = self._post_query_all({
                "filters": ["or"] + [["extlink", "=", ["steam", int(a)]] for a in batch],
                "fields": "id, title, minage, uncensored, patch, released, engine, extlinks.id, extlinks.name, "
                          "vns.id, vns.title, vns.olang, vns.aliases, vns.titles.title, vns.titles.latin, vns.rating, "
                          "vns.votecount",
                "results": 50
            })
            if data and "results" in data:
                rows = self._release_rows(data["results"], set(batch))
                patches_complete = self._add_patches(rows)
                by_app, damaged = self._rows_by_app(rows)
                now = time.time()
                for aid_k in batch:
                    if aid_k in damaged:
                        continue
                    if aid_k in by_app:
                        results[aid_k] = record = self._record(aid_k, by_app[aid_k], now)
                        # Without the full patch list the entry would say
                        # "no patch" for a week. Use it now, ask again later.
                        if patches_complete:
                            self.cache[aid_k] = record
                    elif data.get("complete", True):
                        # A missing id is only a negative when every page of
                        # the answer was read.
                        self._not_listed(aid_k, results, now)
                self._save_cache()
        except Exception as e:
            logger.warning(f"Batch query failed: {e}")

        return results

    def _not_listed(self, app_id: str, results: dict[str, VNInfo], now: float) -> None:
        """VNDB has no release for this app. A game it had before goes only when it is still missing the next time."""
        known = self._as_novel(self.cache.get(app_id))
        if known and "unlisted_at" not in known:
            unlisted = known.copy()
            unlisted["unlisted_at"] = unlisted["cached_at"] = now
            results[app_id] = self.cache[app_id] = unlisted
            return
        results.pop(app_id, None)
        self.cache[app_id] = {"is_vn": False, "cached_at": now}

    @staticmethod
    def _release_rows(releases: list, app_ids: set[str]) -> list[dict]:
        """The answer of the VNDB API as rows of the snapshot, still without patches."""
        rows = []
        for release in releases:
            links = {str(link.get("id")) for link in release.get("extlinks") or [] if link.get("name") == "steam"}
            for app_id in sorted(links & app_ids):
                for novel in release.get("vns") or []:
                    titles = [title.get(key) for title in novel.get("titles") or [] for key in ("title", "latin")]
                    other_titles = "\n".join(filter(None, [*(novel.get("aliases") or []), *titles]))
                    rating = novel.get("rating")
                    rows.append({
                        "steam_appid": app_id,
                        "steam_rel_title": release.get("title"),
                        "steam_minage": release.get("minage"),
                        "steam_uncensored": release.get("uncensored"),
                        "steam_patch": release.get("patch"),
                        "engine": release.get("engine"),
                        "steam_released": _date_number(release.get("released")),
                        "vn_id": novel.get("id"),
                        "vn_title": novel.get("title"),
                        "olang": novel.get("olang"),
                        "other_titles": other_titles,
                        "c_rating": rating * 10 if _is_number(rating) else rating,
                        "c_votecount": novel.get("votecount"),
                    })
        return rows

    def _add_patches(self, rows: list[dict]) -> bool:
        """Add the English 18+ patches of the novels in ``rows``. False when not all of them are known."""
        vn_ids = sorted({row["vn_id"] for row in rows if isinstance(row["vn_id"], str)})
        if not vn_ids:
            return True
        data = self._post_query_all({
            "filters": ["and", ["patch", "=", True], ["or"] + [["vn", "=", ["id", "=", vid]] for vid in vn_ids]],
            "fields": "id, title, minage, uncensored, released, languages.lang, vns.id, vns.title",
            "results": 50
        })
        if not data or "results" not in data:
            return False
        without = list(rows)
        for patch in data["results"]:
            adult = patch.get("minage") == 18 or patch.get("uncensored") is True
            if not adult or "en" not in [language.get("lang") for language in patch.get("languages") or []]:
                continue
            novels = {novel.get("id") for novel in patch.get("vns") or []}
            rows.extend(
                {
                    **row,
                    "patch_release_id": patch.get("id"),
                    "patch_title": patch.get("title"),
                    "minage": patch.get("minage"),
                    "patch_released": _date_number(patch.get("released")),
                }
                for row in without if row["vn_id"] in novels
            )
        return bool(data.get("complete", True))

    @staticmethod
    def _rows_by_app(rows: list) -> tuple[dict[str, list[dict]], set[str]]:
        """The good rows of each Steam app, and the apps that have a row that cannot be used."""
        by_app: dict[str, list[dict]] = {}
        damaged: set[str] = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            app_id = str(row.get("steam_appid") or "").strip()
            if not app_id.isdecimal():
                continue
            good = all(
                row.get(key) is None or isinstance(row[key], types) and (bool in types or not isinstance(row[key], bool))
                for key, types in _ROW_TYPES.items()
            )
            if good and row.get("vn_id") and row.get("vn_title"):
                by_app.setdefault(app_id, []).append(row)
            else:
                damaged.add(app_id)
        return by_app, damaged

    @staticmethod
    def _steam_title(row: dict) -> str:
        title = (row.get("steam_rel_title") or "").strip()
        return _EDITION_OF_RELEASE.sub("", title).strip() or title

    def original_language(self, record: Mapping[str, Any]) -> Optional[str]:
        """The language a novel was written in, as VNDB's code for it. None when it is not known.

        A record that was stored before Furokuya asked for the language takes it from the bundled database.
        """
        if language := record.get("original_language"):
            return language
        if self._bundled_languages is None:
            self._bundled_languages = {
                entry["vn_id"]: entry["original_language"] for entry in self.bundled_db.values()
                if isinstance(entry, dict) and entry.get("vn_id") and entry.get("original_language")
            }
        return self._bundled_languages.get(record.get("vn_id") or "")

    def _known_record(self, app_id: str) -> VNInfo:
        """What Furokuya knew about a visual novel before."""
        for source in (self.cache, self.bundled_db):
            if known := self._as_novel(source.get(app_id)):
                return known
        return {}

    def _record(self, app_id: str, rows: list[dict], now: float) -> VNInfo:
        """The record of one app, made of all its rows. Their order makes no difference."""
        known = self._known_record(app_id)
        rows = sorted(rows, key=lambda row: (row.get("steam_released") or 20100101, row.get("steam_rel_id") or ""))
        # A bundle has several novels. Stay with the one that was shown before.
        novel = min(rows, key=lambda row: (
            row["vn_id"] != known.get("vn_id"), -(row.get("c_votecount") or 0), row["vn_id"]
        ))
        titles = [title for title in map(self._steam_title, rows) if title]
        steam_title = known.get("steam_title")
        if titles and steam_title not in titles:
            steam_title = titles[0]
        patches: dict[str, PatchRelease] = {}
        for row in rows:
            if row.get("patch_release_id") and not self._natively_18(row) and self._fits(row, steam_title):
                patches[row["patch_release_id"]] = {
                    "id": row["patch_release_id"],
                    "title": row.get("patch_title") or "",
                    "url": f"https://vndb.org/{row['patch_release_id']}",
                    "minage": row.get("minage"),
                }
        rating = novel.get("c_rating")
        record: VNInfo = {
            "vn_id": novel["vn_id"],
            "vn_title": novel["vn_title"],
            "steam_title": steam_title,
            "vndb_url": f"https://vndb.org/{novel['vn_id']}",
            "rating": round(rating / 100.0, 1) if rating else None,
            "votecount": novel.get("c_votecount") or 0,
            "original_language": novel.get("olang"),
            "other_titles": self._other_titles(novel),
            "engine": self._engine_of([row for row in rows if row["vn_id"] == novel["vn_id"]]),
            "is_vn": True,
            "is_natively_18": any(map(self._natively_18, rows)),
            "is_addon": all(row.get("steam_patch") is True for row in rows),
            "has_18plus_en_patch": bool(patches),
            "patch_releases": list(patches.values()),
            "cached_at": now,
        }
        return self._with_details(record, known)

    @staticmethod
    def _engine_of(rows: list[dict]) -> Optional[str]:
        """The engine of the newest release that names one. ``rows`` begin with the oldest."""
        rows = [row for row in rows if row.get("steam_patch") is not True] or rows
        return next((row["engine"] for row in reversed(rows) if row.get("engine")), None)

    @staticmethod
    def _other_titles(row: dict) -> list[str]:
        """The aliases and the titles in other languages, each once."""
        titles = dict.fromkeys(title.strip() for title in (row.get("other_titles") or "").splitlines())
        return [title for title in titles if title and title != row["vn_title"]]

    @staticmethod
    def _natively_18(row: dict) -> bool:
        return row.get("steam_minage") == 18 or row.get("steam_uncensored") is True

    def _fits(self, row: dict, steam_title: Optional[str]) -> bool:
        """True when the patch of a row is one for its Steam release: not for another part, nor older than it."""
        patch_title = row.get("patch_title") or ""
        parts_app = extract_part_numbers(self._steam_title(row) or steam_title or "")
        parts_patch = extract_part_numbers(patch_title)
        if parts_app and parts_patch and not parts_app & parts_patch:
            return False
        if (row.get("patch_released") or 20300101) >= (row.get("steam_released") or 20100101):
            return True
        return any(word in patch_title.lower() for word in _STEAM_PATCH_WORDS)

    def sync_vndb_snapshot(self, timeout_sec=15, force=False) -> bool:
        """
        Fetches the complete Steam VN mapping from query.vndb.org in a single bulk request (~3s)
        and updates the local cache.
        Enforces a 24-hour cooldown unless force=True to respect VNDB server load.
        """
        with self._sync_lock, self._updating():
            return self._sync_vndb_snapshot(timeout_sec, force)

    def list_date(self) -> tuple[Optional[float], bool]:
        """When the list of visual novels was made, and whether this device fetched it itself.

        Otherwise it is the one that came with Furokuya. None when there is no list at all.
        """
        synced = self.cache.get("_last_snapshot_sync")
        if self._age(synced) is not None:
            return synced, True
        return max(map(self._stamp, self.bundled_db.values()), default=0.0) or None, False

    def failing_since(self) -> Optional[float]:
        """Since when fetching the whole list has failed every time. None when it worked the last time, or was never tried."""
        since, (synced, own) = self.cache.get(_SYNC_FAILING_SINCE), self.list_date()
        if since is None or self._age(since) is None or own and synced is not None and synced >= since:
            return None
        return since

    def _note_failed_sync(self) -> None:
        """Remember the first of several failures. The others change nothing, so they do not write the file again."""
        if self.failing_since() is None:
            self.cache[_SYNC_FAILING_SINCE] = time.time()
            self._save_cache()

    def _synced_by_older_version(self) -> bool:
        """Whether the last list is from a Furokuya that did not ask for all that this one needs yet."""
        synced = self.cache.get("_last_snapshot_sync")
        return any(
            isinstance(entry, dict) and entry.get("cached_at") == synced and entry.get("is_vn")
            and not {"original_language", "other_titles", "engine"} <= entry.keys()
            for entry in list(self.cache.values())
        )

    def _sync_vndb_snapshot(self, timeout_sec, force: bool) -> bool:
        now = time.time()
        since_sync = self._age(self.cache.get("_last_snapshot_sync"))
        if not force and since_sync is not None and since_sync < 86400 and not self._synced_by_older_version():
            # Already synced within the last 24 hours; make 0 network requests
            return False

        if self.is_offline():
            return False

        try:
            url = self.SNAPSHOT_URL
            params = {"sql": VNDB_SNAPSHOT_SQL, "export": "json"}
            headers = {"User-Agent": "Furokuya/2.0 (Linux; SteamDeck; github.com/xjmac/Furokuya)"}

            response = self._session.get(
                url, params=params, headers=headers, timeout=(min(self.CONNECT_TIMEOUT, timeout_sec), timeout_sec)
            )
            response.raise_for_status()
            rows = response.json()
            by_app, damaged = self._rows_by_app(rows if isinstance(rows, list) else [])
            if not by_app:
                raise ValueError("the answer holds no visual novels")
            if damaged:
                logger.warning("VNDB sent unusable entries for %d apps", len(damaged))
            # Records of apps that are not in the answer stay as they are.
            for aid, app_rows in by_app.items():
                if aid not in damaged or not self._known_record(aid):
                    self.cache[aid] = self._record(aid, app_rows, now)

            self.cache["_last_snapshot_sync"] = now
            return self._save_cache()
        except Exception as e:
            if isinstance(e, requests.exceptions.ConnectionError):
                self._mark_offline()
            logger.error(f"Error syncing VNDB snapshot: {e}")
            self._note_failed_sync()
            return False

    def _post_query_all(self, payload: dict) -> Optional[dict]:
        """Run a query and follow VNDB's "more" flag through every page.

        Returns {"results": [...all pages...], "complete": bool}, or None when
        the first page failed. "complete" is False when a later page failed or
        the page limit was reached, so callers do not treat the missing rows
        as "not found".
        """
        merged: list = []
        complete = True
        for page in range(1, self.MAX_PAGES + 1):
            query = payload if page == 1 else {**payload, "page": page}
            data = self._post_query(query)
            if not data or "results" not in data:
                if page == 1:
                    return data
                complete = False
                break
            merged.extend(data.get("results") or [])
            if not data.get("more"):
                break
        else:
            complete = False
        return {"results": merged, "complete": complete}

    def _post_query(self, payload: dict, max_retries: int = 3, url: Optional[str] = None) -> Optional[dict]:
        """Sends a JSON POST query to the VNDB Kana API with rate-limiting backoff."""
        if self.is_offline():
            return None
        for attempt in range(max_retries):
            try:
                time.sleep(0.35)
                headers = {
                    "Content-Type": "application/json",
                    "User-Agent": "Furokuya/2.0 (Linux; SteamDeck; github.com/xjmac/Furokuya)"
                }
                response = self._session.post(url or self.API_URL, json=payload, headers=headers, timeout=(self.CONNECT_TIMEOUT, 8))
                if response.status_code == 429:
                    wait_seconds = 2 ** (attempt + 1)
                    time.sleep(wait_seconds)
                    continue
                response.raise_for_status()
                return response.json()
            except requests.exceptions.HTTPError as e:
                logger.error(f"VNDB API HTTP Error: {e}")
                break
            except requests.exceptions.ConnectionError as e:
                self._mark_offline()
                logger.error(f"VNDB API Request failed: {e}")
                break
            except Exception as e:
                logger.error(f"VNDB API Request failed: {e}")
                break
        return None
