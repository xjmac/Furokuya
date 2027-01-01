import io
import requests
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import logging
from math import ceil
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping, Optional
from PIL import Image, ImageOps
from . import grid_art, pictures
from .exe_icon import ICON_SIZE, png_of_icon
from .pictures import NotAPicture, PictureTooLarge, open_picture, picture_size
from .patch_titles import find_title, search_names
from .safe_write import atomic_write_bytes
from .steamgriddb_client import Problem, SteamGridDBClient, find_game
from .utils import ensure_private_cache_dir

logger = logging.getLogger(__name__)

# Art downloads (library cover prefetch, artwork browser previews) run on a pool this big.
DOWNLOAD_POOL_SIZE = 3


# The old window is no longer supported and has no tests. What only it uses is left out of the coverage here too.
class _PerSizeLRU:  # pragma: no cover
    """In-memory image cache with one least-recently-used list per image size.

    Keys are tuples whose last item is the size. Posters and list
    thumbnails each get their own ``limit()`` entries, so filling one size never
    pushes out another (one shared list made a big library evict the images a
    rebuild was about to need again).
    """

    def __init__(self, limit):
        self._limit = limit
        # Download threads drop entries while the window thread reads others.
        self._lock = threading.Lock()
        self._buckets: dict[Any, OrderedDict] = {}

    def __contains__(self, key) -> bool:
        with self._lock:
            return key in self._buckets.get(key[-1], ())

    def get(self, key) -> Any:
        with self._lock:
            bucket = self._buckets.get(key[-1])
            if bucket is None or key not in bucket:
                return None
            bucket.move_to_end(key)
            return bucket[key]

    def __getitem__(self, key):
        value = self.get(key)
        if value is None:
            raise KeyError(key)
        return value

    def __setitem__(self, key, value) -> None:
        with self._lock:
            bucket = self._buckets.setdefault(key[-1], OrderedDict())
            bucket[key] = value
            bucket.move_to_end(key)
            while len(bucket) > max(1, int(self._limit())):
                bucket.popitem(last=False)

    def discard(self, key) -> None:
        with self._lock:
            self._buckets.get(key[-1], {}).pop(key, None)

    def __len__(self) -> int:
        with self._lock:
            return sum(len(bucket) for bucket in self._buckets.values())

    def keys(self) -> list:
        with self._lock:
            return [key for bucket in self._buckets.values() for key in bucket]

    def size_count(self, size) -> int:
        with self._lock:
            return len(self._buckets.get(size, ()))

    def clear(self) -> None:
        with self._lock:
            self._buckets.clear()


class _Search:
    """One search for a picture. ``certain`` until a source could not say whether it has one."""

    def __init__(self) -> None:
        self.certain = True


class CoverArtManager:
    """Handles fetching, caching, and generating Steam game cover art banners."""

    CACHE_DIR = Path.home() / ".cache" / "furokuya" / "covers"
    MAX_CACHE_SIZE = 400  # per image size (poster, list thumbnail)

    def __init__(
        self,
        cache_dir: Optional[Path] = None,
        session: Optional[requests.Session] = None,
        steamgriddb_client: Optional[Any] = None,
        art_settings: Optional[Callable[[], Mapping[str, Any]]] = None,
    ):
        """``art_settings`` returns Furokuya's settings as they are now, for the choice of automatic art."""
        self.cache_dir = cache_dir or self.CACHE_DIR
        ensure_private_cache_dir(self.cache_dir.parent)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._image_cache = _PerSizeLRU(lambda: self.MAX_CACHE_SIZE)
        self._fallback_cache = _PerSizeLRU(lambda: self.MAX_CACHE_SIZE)
        # App ids whose Steam library cache search found no hero this session.
        self._hero_steam_misses: set[str] = set()
        self._banner: Optional[tuple[Any, Image.Image]] = None
        self._banner_source: Optional[tuple[Any, Image.Image]] = None  # as in its file, for the next size
        # (app id, asset type) -> why the last picture chosen for it did not reach Steam.
        self._asset_problems: dict[tuple[str, str], str] = {}
        self._session = session or pictures.http_session()
        self.steamgriddb_client = steamgriddb_client
        self.art_settings = art_settings
        self._hosts = pictures.UnreachableHosts()
        # The SteamGridDB key that was refused. It is not tried again for each game of a scan.
        self._refused_key: Optional[str] = None
        # Path -> (state of the file, size of the picture in it or None), for files that were decoded once.
        self._checked: dict[str, tuple[tuple[int, ...], Optional[tuple[int, int]]]] = {}

    def _get(self, url: str, headers: Optional[dict] = None, timeout: int = 5):
        return self._session.get(url, headers=headers, timeout=timeout)

    def _post(self, url: str, json: Optional[dict] = None, headers: Optional[dict] = None, timeout: int = 5):
        return self._session.post(url, json=json, headers=headers, timeout=timeout)

    def _wanted(self, setting: str) -> bool:
        """A choice from Settings as it is now: the user may change it while Furokuya runs."""
        return bool((self.art_settings() if self.art_settings else {}).get(setting, True))

    def begin_scan(self) -> None:
        """A new scan starts: ask servers again that did not answer in the last one."""
        self._hosts.clear()
        self._refused_key = None

    def download_image_bytes(self, url: str, timeout: int = 12, search: Optional[_Search] = None) -> Optional[bytes]:
        """Downloads raw image bytes from URL using connection pool.

        With ``search`` (automatic art), servers that are down are skipped, and
        the search is told when the answer says nothing about the picture.
        """
        if not url:
            return None
        found = pictures.download(self._get, url, timeout, self._hosts if search is not None else None)
        if search is not None and not found.certain:
            search.certain = False
        return found.data

    def download_and_set_specific_asset(
        self,
        app_id: str,
        asset_type: str,
        url: str,
        steamgriddb_client: Optional[Any] = None,
        steam_root: Optional[Path] = None,
        timeout: int = 12
    ) -> bool:
        """Downloads artwork from URL and saves as a specific grid asset."""
        image_bytes = (steamgriddb_client or self).download_image_bytes(url, timeout=timeout)
        if not image_bytes:
            return False

        return self.set_specific_grid_asset(
            app_id=str(app_id),
            asset_type=asset_type,
            image_bytes=image_bytes,
            steam_root=steam_root
        )

    def get_cached_path(self, app_id: str) -> Path:
        return self.cache_dir / f"{app_id}.jpg"

    def get_cached_hero_path(self, app_id: str) -> Path:
        return self.cache_dir / f"{app_id}_hero.jpg"

    def hero_needs_steam_lookup(self, app_id: str) -> bool:
        """True when no hero is cached and Steam's library cache was not searched in vain yet.

        One search per game and session: the game page asks on every open and
        the search walks every Steam profile.
        """
        if str(app_id) in getattr(self, "_hero_steam_misses", set()):
            return False
        path = self.get_cached_hero_path(str(app_id))
        try:
            return not (path.exists() and path.stat().st_size > 0)
        except OSError:
            return True

    def check_steam_grid(
        self, app_id: str, steam_root: Optional[Path] = None, portrait_only: bool = False, settled: bool = False
    ) -> bool:
        """Copy a cover from the active account's Steam grid to the cache. ``settled``: see ``_store_cover``."""
        if not steam_root:
            from .steam_scanner import SteamScanner
            steam_root = SteamScanner.get_steam_root()

        if not steam_root:
            return False

        userdata_dir = steam_root / "userdata"
        if not userdata_dir.exists():
            return False

        patterns = (f"{app_id}p.jpg", f"{app_id}p.png") if portrait_only else (
            f"{app_id}p.jpg", f"{app_id}p.png", f"{app_id}.jpg", f"{app_id}.png", f"{app_id}_hero.jpg"
        )
        # Only the active account's grid is read (same scope as grid writes).
        for udir in self._active_user_dirs(steam_root):
            grid_dir = udir / "config" / "grid"
            if not grid_dir.exists():
                continue

            for pattern in patterns:
                cand = grid_dir / pattern
                try:
                    data = cand.read_bytes()
                except FileNotFoundError:
                    continue
                except OSError as e:
                    logger.warning(f"Error reading grid image {cand}: {e}")
                    continue
                if self._store_cover(app_id, data, settled=settled):
                    return True
        return False

    @staticmethod
    def _active_user_dirs(steam_root: Path) -> list[Path]:
        """``[userdata/<active account>]``, or ``[]`` when no account can be chosen."""
        from .steam_paths import active_userdata_dir

        user_dir = active_userdata_dir(Path(steam_root))
        return [user_dir] if user_dir is not None else []

    def check_steam_library_hero(self, app_id: str, steam_root: Optional[Path] = None) -> bool:
        """Checks if landscape hero/header artwork already exists in Steam librarycache or userdata grid."""
        found = self.find_steam_library_hero(str(app_id), steam_root, self.get_cached_hero_path(str(app_id)))
        self.note_steam_hero_search(str(app_id), found)
        return found

    def note_steam_hero_search(self, app_id: str, found: bool) -> None:
        """Record a Steam library hero search: drop stale images, or remember the miss."""
        if found:
            self.invalidate_memory_cache(str(app_id))
            return
        misses = getattr(self, "_hero_steam_misses", None)
        if misses is None:
            misses = self._hero_steam_misses = set()
        misses.add(str(app_id))

    @staticmethod
    def find_steam_library_hero(app_id: str, steam_root: Optional[Path], hero_cache_path: Path) -> bool:
        """Copy a hero/header from Steam's library cache or grid to ``hero_cache_path``.

        Plain file work with no manager state, so it can run on a worker thread.
        """
        if not steam_root:
            from .steam_scanner import SteamScanner
            steam_root = SteamScanner.get_steam_root()

        if not steam_root:
            return False

        # 1. Search Steam librarycache folders
        app_cache_dirs = [
            steam_root / "appcache" / "librarycache",
        ]
        # Per-account folders: only the active account is read.
        user_dirs = CoverArtManager._active_user_dirs(steam_root)
        for udir in user_dirs:
            app_cache_dirs.append(udir / "config" / "librarycache")

        candidates = []
        for c_dir in app_cache_dirs:
            app_sub = c_dir / str(app_id)
            candidates += [app_sub / name for name in ("library_hero.jpg", "header.jpg", "library_header.jpg")]
            candidates += [c_dir / f"{app_id}_{name}" for name in ("library_hero.jpg", "header.jpg", "library_header.jpg")]
        # 2. Heroes in the Steam grid
        grid_dirs = [udir / "config" / "grid" for udir in user_dirs]
        candidates += [grid / f"{app_id}_hero.{ending}" for grid in grid_dirs for ending in ("jpg", "png")]
        if any(pictures.copy_picture(cand, hero_cache_path) for cand in candidates):
            return True

        # 3. Wide headers in the Steam grid
        headers = [grid / name for grid in grid_dirs for name in (f"{app_id}.jpg", f"{app_id}.png", f"{app_id}_header.jpg")]
        return any(pictures.copy_picture(cand, hero_cache_path, lambda w, h: w >= h) for cand in headers)

    def fetch_vndb_cover(
        self,
        vn_id: Optional[str] = None,
        title: Optional[str] = None,
        search: Optional[_Search] = None,
        nsfw: Optional[bool] = None,
    ) -> Optional[str]:
        """Queries VNDB Kana API for a Visual Novel's cover artwork URL.

        An explicit cover is left out unless ``nsfw``; without it, the setting for adult art counts.
        """
        if not vn_id and not title:
            return None

        if nsfw is None:
            nsfw = self._wanted("steamgriddb_nsfw")
        search = search or _Search()
        if vn_id:
            found = self._ask_vndb({"filters": ["id", "=", vn_id]}, search)
            return self._vndb_picture(found[0], nsfw) if found else None
        for query in search_names(title or ""):
            found = self._ask_vndb({"filters": ["search", "=", query], "sort": "searchrank", "results": 25}, search)
            index = find_title(title or "", [self._vndb_titles(entry) for entry in found])
            if index is not None:
                return self._vndb_picture(found[index], nsfw)
        return None

    def preview_cover(self, vn_id: Optional[str], app_id: Optional[str]) -> Optional[bytes]:
        """The cover of a visual novel that is not in the library yet: from VNDB, else the one of its Steam game.

        Nothing is stored, and the servers learn only the ids.
        """
        found = self.download_image_bytes(self.fetch_vndb_cover(vn_id=vn_id) or "", timeout=6)
        steam = self._portrait_urls(app_id) if app_id else []
        return found or next(filter(None, (self.download_image_bytes(url, timeout=4) for url in steam)), None)

    def small_vndb_cover(self, image: Mapping[str, Any]) -> Optional[bytes]:
        """The small cover of a novel in a list, when the setting for adult art allows it. Nothing is stored."""
        nsfw = self._wanted("steamgriddb_nsfw")
        if not self._vndb_picture({"image": {**image, "url": image.get("thumbnail")}}, nsfw):
            return None
        return self.download_image_bytes(str(image["thumbnail"]), timeout=6)

    def _ask_vndb(self, query: dict[str, Any], search: _Search) -> list[dict]:
        """The visual novels VNDB finds. ``search`` is told when it did not answer."""
        payload = {**query, "fields": "id, title, alttitle, aliases, titles.title, titles.latin, image.url, image.sexual"}
        answer, certain = pictures.ask(
            lambda url, headers, timeout: self._post(url, json=payload, headers=headers, timeout=timeout),
            "https://api.vndb.org/kana/vn", 5, self._hosts,
        )
        if answer is None:
            search.certain = search.certain and certain
            return []
        try:
            return [entry for entry in answer.json()["results"] if isinstance(entry, dict)]
        except Exception as e:
            logger.warning(f"Unexpected answer of VNDB: {e}")
            search.certain = False
            return []

    @staticmethod
    def _vndb_titles(entry: dict) -> list[Any]:
        titles = [title for title in entry.get("titles") or [] if isinstance(title, dict)]
        return [
            entry.get("title"), entry.get("alttitle"), *(entry.get("aliases") or []),
            *(title.get(key) for title in titles for key in ("title", "latin")),
        ]

    # Average of VNDB's votes, from 0 (safe) over 1 (suggestive) to 2 (explicit).
    # VNDB itself calls a picture explicit above this.
    EXPLICIT_ABOVE = 1.3

    @classmethod
    def _vndb_picture(cls, entry: dict, nsfw: bool) -> Optional[str]:
        image = entry.get("image")
        if not isinstance(image, dict):
            return None
        rating = image.get("sexual")
        if not nsfw and isinstance(rating, (int, float)) and rating > cls.EXPLICIT_ABOVE:
            return None
        return image.get("url") or None

    HEADER_ONLY_RETRY_SECONDS = 7 * 24 * 3600

    def _header_only_marker(self, app_id: str) -> Path:
        return self.cache_dir / f"{app_id}.header-only"

    def _header_only_is_fresh(self, app_id: str) -> bool:
        try:
            age = time.time() - self._header_only_marker(str(app_id)).stat().st_mtime
        except OSError:
            return False
        return 0 <= age < self.HEADER_ONLY_RETRY_SECONDS

    def _store_cover(self, app_id: Any, data: bytes, settled: bool) -> bool:
        """Put a picture in the cover cache and keep the header-only marker in step. False when it is none.

        ``settled``: every source of a portrait picture was asked and has none,
        so a wide one is not replaced for a while. Otherwise the next scan asks again.
        """
        size = picture_size(data)
        if size is None:
            logger.warning("Ignored a cover for app %s that is not a usable picture", app_id)
            return False
        path, marker = self.get_cached_path(str(app_id)), self._header_only_marker(str(app_id))
        try:
            atomic_write_bytes(path, data)
        except OSError as exc:
            logger.warning("Could not store the cover of app %s: %s", app_id, exc)
            return False
        try:
            if settled and self._is_wide(size):
                atomic_write_bytes(marker, b"")
            else:
                marker.unlink(missing_ok=True)
        except OSError as exc:
            logger.debug("Could not update header-only marker for %s: %s", app_id, exc)
        self.invalidate_memory_cache(str(app_id))
        return True

    @staticmethod
    def _is_wide(size: tuple[int, int]) -> bool:
        return size[0] > size[1] * 1.15

    def _store_hero(self, app_id: Any, data: bytes) -> bool:
        """Put a picture in the hero cache and drop the "nothing found" marker. False when it is none."""
        if picture_size(data) is None:
            logger.warning("Ignored a hero for app %s that is not a usable picture", app_id)
            return False
        try:
            atomic_write_bytes(self.get_cached_hero_path(str(app_id)), data)
        except OSError as exc:
            logger.warning("Could not store the hero of app %s: %s", app_id, exc)
            return False
        try:
            (self.cache_dir / f"{app_id}.hero-miss").unlink(missing_ok=True)
        except OSError:
            pass
        self.invalidate_memory_cache(str(app_id))
        return True

    def _cached_size(self, path: Path) -> Optional[tuple[int, int]]:
        """Size of the picture in a cache file, or None when there is no usable one.

        Raises OSError when the file cannot be read now: it may be good. Each
        state of a file is decoded once.
        """
        try:
            info = path.stat()
            state = (info.st_ino, info.st_mtime_ns, info.st_size)
            known = self._checked.get(str(path))
            if known is None or known[0] != state:
                known = self._checked[str(path)] = (state, picture_size(path.read_bytes()))
        except FileNotFoundError:
            return None
        except MemoryError as exc:
            raise OSError(f"not enough memory for {path.name}") from exc
        return known[1]

    def adopt_art(self, app_id: str, old_app_id: str) -> None:
        """Give a shortcut the art Furokuya stored under the id it used for it before.

        Copies the cached cover and hero, and the pictures in the active
        account's Steam grid, where ``app_id`` has none of its own yet.
        """
        aid, old = self._valid_app_id(app_id), self._valid_app_id(old_app_id)
        if aid is None or old is None or aid == old:
            return
        try:
            for endings in ((".jpg", ".header-only"), ("_hero.jpg",)):
                if (self.cache_dir / f"{aid}{endings[0]}").exists():
                    continue
                for ending in endings:
                    cached = self.cache_dir / f"{old}{ending}"
                    if cached.is_file():
                        atomic_write_bytes(self.cache_dir / f"{aid}{ending}", cached.read_bytes())
                        self.invalidate_memory_cache(aid)
            grid_dir = self.active_grid_dir()
            if grid_dir is None or not grid_dir.is_dir():
                return
            for slot in self.GRID_SLOT_PATTERNS:
                pictures = self._slot_files(grid_dir, old, slot)
                if pictures and not self._slot_files(grid_dir, aid, slot):
                    target = grid_dir / (aid + pictures[0].name[len(old):])
                    atomic_write_bytes(target, pictures[0].read_bytes(), follow_symlinks=False)
        except OSError as exc:
            logger.warning("Could not take over the art of shortcut %s from its old id %s: %s", aid, old, exc)

    @staticmethod
    def _portrait_urls(app_id: Any) -> list[str]:
        return [
            f"https://cdn.{host}.steamstatic.com/steam/apps/{app_id}/{name}"
            for host in ("akamai", "cloudflare") for name in ("library_600x900_2x.jpg", "library_600x900.jpg")
        ]

    @staticmethod
    def _landscape_urls(app_id: Any) -> list[str]:
        return [
            f"https://cdn.{host}.steamstatic.com/steam/apps/{app_id}/{name}"
            for host in ("akamai", "cloudflare") for name in ("library_hero.jpg", "header.jpg")
        ]

    def _fetch(
        self,
        app_id: str,
        urls: Iterable[str],
        store: Callable[[str, bytes], bool],
        search: _Search,
        timeout: int = 4,
    ) -> bool:
        """Store the first picture that one of ``urls`` has."""
        for url in urls:
            data = self.download_image_bytes(url, timeout=timeout, search=search)
            if data:
                if store(app_id, data):
                    return True
                search.certain = False  # a login page, for example
        return False

    def _steamgriddb_urls(
        self, sgdb: Any, app_id: str, game_data: Optional[dict], asset_types: tuple[str, ...], search: _Search
    ) -> Iterator[str]:
        """The picture SteamGridDB lists first for each of ``asset_types``."""
        if not (sgdb and hasattr(sgdb, "has_api_key") and sgdb.has_api_key()):
            return
        if sgdb.api_key == self._refused_key or self._hosts.skip(SteamGridDBClient.API_BASE):
            search.certain = False
            return
        try:
            gid, _others = find_game(sgdb, app_id, (game_data or {}).get("name") or "")
            if not gid:
                self._steamgriddb_failed(sgdb, search)
                return
            for asset_type in asset_types:
                assets = sgdb.get_assets(
                    gid,
                    asset_type,
                    nsfw=self._wanted("steamgriddb_nsfw"),
                    animated=self._wanted("steamgriddb_animated"),
                )
                if self._steamgriddb_failed(sgdb, search):
                    return
                if assets and assets[0].get("url"):
                    yield assets[0]["url"]
        except Exception as e:
            logger.debug(f"SteamGridDB fetch error for {app_id}: {e}")
            search.certain = False

    def _steamgriddb_failed(self, sgdb: Any, search: _Search) -> bool:
        """True when SteamGridDB did not answer the last question. Later games of this scan do not ask in vain."""
        problem = sgdb.last_problem
        if not isinstance(problem, Problem):
            self._hosts.answered(SteamGridDBClient.API_BASE)
            return False
        search.certain = False
        if problem.kind == "key":
            self._refused_key = sgdb.api_key
        elif problem.kind in ("busy", "network"):
            self._hosts.failed(SteamGridDBClient.API_BASE, at_once=problem.kind == "busy")
        return True

    def _store_header_url(self, app_id: str, search: _Search) -> Optional[str]:
        """The wide picture the Steam store shows for an app."""
        url = f"https://store.steampowered.com/api/appdetails?appids={app_id}&filters=basic"
        answer, certain = pictures.ask(self._get, url, 4, self._hosts)
        if answer is None:
            search.certain = search.certain and certain
            return None
        try:
            details = answer.json()[app_id].get("data")
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            logger.warning(f"Unexpected answer of the Steam store for app {app_id}: {e}")
            search.certain = False
            return None
        if not isinstance(details, dict):
            return None  # the store does not know the app
        return details.get("header_image") or details.get("capsule_image") or details.get("capsule_imagev5")

    def download_cover(
        self,
        app_id: str,
        game_data: Optional[dict] = None,
        steamgriddb_client: Optional[Any] = None,
    ) -> bool:
        """Attempts to download game cover artwork (prioritizing 2:3 portrait capsules) from Steam Grid, Steam CDN, or VNDB Kana API."""
        app_id = str(app_id)
        cache_path = self.get_cached_path(app_id)
        try:
            size = self._cached_size(cache_path)
        except OSError as exc:
            logger.warning("Could not read the cover of app %s: %s", app_id, exc)
            return True
        if size is not None and (not self._is_wide(size) or self._header_only_is_fresh(app_id)):
            # With only a wide header, do not repeat every download each scan.
            return True

        # 1. Check local Steam userdata grid files (prioritizing portrait {app_id}p.jpg)
        if self.check_steam_grid(app_id, portrait_only=True):
            return True

        search = _Search()

        def _store(aid: str, data: bytes) -> bool:
            return self._store_cover(aid, data, settled=search.certain)

        def _store_for_steam(aid: str, data: bytes) -> bool:
            """Steam has no pictures of its own for a shortcut."""
            if not _store(aid, data):
                return False
            if game_data and game_data.get("is_non_steam"):
                self.set_custom_artwork(aid, cache_path)
            return True

        # 2. Try Steam Library Capsule URLs (600x900 / 300x450 portrait)
        if self._fetch(app_id, self._portrait_urls(app_id), _store, search):
            return True

        # 3. Try SteamGridDB for high-res 600x900 capsule artwork
        sgdb = steamgriddb_client or self.steamgriddb_client
        urls = self._steamgriddb_urls(sgdb, app_id, game_data, ("capsule",), search)
        if self._fetch(app_id, urls, _store_for_steam, search, timeout=8):
            return True

        # 4. Try VNDB Kana API for Visual Novel cover art (authentic vertical package artwork)
        if game_data:
            vndb_meta = game_data.get("vndb") or {}
            vndb_url = self.fetch_vndb_cover(vn_id=vndb_meta.get("vn_id"), title=game_data.get("name"), search=search)
            if vndb_url and self._fetch(app_id, [vndb_url], _store_for_steam, search, timeout=6):
                return True
            matched_aid = vndb_meta.get("matched_app_id")
            if matched_aid and str(matched_aid) != app_id:
                if self._fetch(app_id, self._portrait_urls(matched_aid), _store_for_steam, search):
                    return True

        # 5. The wide picture of the Steam store
        store_url = self._store_header_url(app_id, search)
        if store_url and self._fetch(app_id, [store_url], _store, search):
            return True

        # 6. Check local Steam userdata grid for any artwork format before downloading wide headers
        if self.check_steam_grid(app_id, portrait_only=False, settled=search.certain):
            return True

        # 7. Last resort fallback to wide Steam header if no capsule or VNDB artwork found
        return self._fetch(app_id, [url for url in self._landscape_urls(app_id) if "header" in url], _store, search)

    def download_hero(
        self,
        app_id: str,
        game_data: Optional[dict] = None,
        steamgriddb_client: Optional[Any] = None,
    ) -> bool:
        """Attempts to obtain a landscape hero banner for the visual novel detail view."""
        app_id = str(app_id)
        hero_path = self.get_cached_hero_path(app_id)
        try:
            size = self._cached_size(hero_path)
        except OSError as exc:
            logger.warning("Could not read the hero of app %s: %s", app_id, exc)
            return True
        if size is not None and size[0] >= size[1]:
            return True
        try:
            hero_path.unlink(missing_ok=True)  # damaged, or a portrait
        except OSError:
            pass

        miss = self.cache_dir / f"{app_id}.hero-miss"
        try:
            if 0 <= time.time() - miss.stat().st_mtime < self.HEADER_ONLY_RETRY_SECONDS:
                return False
        except OSError:
            pass

        # 1. Check local Steam librarycache and grid
        if self.check_steam_library_hero(app_id):
            miss.unlink(missing_ok=True)
            return True

        # 2. Try Steam CDN landscape URLs (hero and header)
        search = _Search()
        if self._fetch(app_id, self._landscape_urls(app_id), self._store_hero, search):
            return True

        # 3. Try SteamGridDB for hero / wide assets
        sgdb = steamgriddb_client or self.steamgriddb_client
        urls = self._steamgriddb_urls(sgdb, app_id, game_data, ("hero", "wide"), search)
        if self._fetch(app_id, urls, self._store_hero, search, timeout=8):
            return True

        # 4. Fallback for non-Steam or matched app id
        matched_aid = ((game_data or {}).get("vndb") or {}).get("matched_app_id")
        if matched_aid and str(matched_aid) != app_id:
            if self._fetch(app_id, self._landscape_urls(matched_aid), self._store_hero, search):
                return True

        # Nothing found anywhere: remember it so each scan does not repeat every request.
        if search.certain:
            try:
                atomic_write_bytes(miss, b"")
            except OSError as exc:
                logger.debug("Could not record hero miss for %s: %s", app_id, exc)
        return False

    def invalidate_memory_cache(self, app_id: Optional[str] = None):
        """Clears memory cache for a given app_id or all app_ids."""
        if app_id is None:
            self._image_cache.clear()
            self._fallback_cache.clear()
        else:
            for cache in (self._image_cache, self._fallback_cache):
                for k in cache.keys():
                    if k[0] == str(app_id):
                        cache.discard(k)

    # ------------------------------------------------------------ Steam grid files
    #
    # Grid art goes only to the most recently logged-in Steam account
    # (steam_paths.active_userdata_dir); other people's profiles on the same
    # machine are never touched. Automatic art (download_cover) only fills
    # empty slots. A manual pick in the artwork browser replaces the slot in
    # place (atomic write, no backup kept).
    # Grid writes are not gated on a running Steam: Steam does not rewrite
    # grid files when it exits (owner decision).

    GRID_SLOT_PATTERNS = grid_art.GRID_SLOT_PATTERNS

    # Slots Furokuya can make from a cover: (slot, end of the file name, size).
    _FITTED_SLOTS = (
        ("wide", ".jpg", (920, 430)),
        ("capsule", "p.jpg", (600, 900)),
        ("hero", "_hero.jpg", (1920, 620)),
        ("icon", "_icon.png", (ICON_SIZE, ICON_SIZE)),
    )

    @staticmethod
    def _valid_app_id(app_id: Any) -> Optional[str]:
        text = str(app_id)
        return text if text.isdigit() else None

    @staticmethod
    def _resolve_steam_root(steam_root: Optional[Path]) -> Optional[Path]:
        if steam_root:
            return Path(steam_root)
        from .steam_scanner import SteamScanner
        return SteamScanner.get_steam_root()

    def active_grid_dir(self, steam_root: Optional[Path] = None) -> Optional[Path]:
        """``userdata/<active account>/config/grid`` of the resolved Steam root, or None."""
        from .steam_paths import active_userdata_dir

        user_dir = active_userdata_dir(self._resolve_steam_root(steam_root))
        if user_dir is None:
            return None
        return user_dir / "config" / "grid"

    def asset_problem(self, app_id: str, asset_type: str) -> str:
        """Why the last ``set_specific_grid_asset`` for this slot did not reach Steam, when that is known."""
        return self._asset_problems.get((str(app_id), asset_type), "")

    def _slot_files(self, grid_dir: Path, app_id: str, slot: str) -> list[Path]:
        return grid_art.slot_files(grid_dir, app_id, slot)

    def _replace_slot(self, grid_dir: Path, app_id: str, slot: str, target: Path, data: bytes, replace: bool) -> bool:
        """Write ``data`` to ``target`` for one grid slot. Returns False when the slot was kept.

        An occupied slot is kept unless ``replace``; then the new file is
        written atomically over ``target`` (temp file in the grid folder, then
        rename) and other formats of the same slot are deleted so Steam sees
        one. No backup is kept.
        """
        existing = self._slot_files(grid_dir, app_id, slot)
        if existing and not replace:
            logger.info("Kept existing Steam %s art for app %s", slot, app_id)
            return False
        atomic_write_bytes(target, data, follow_symlinks=False)
        for old in existing:
            if old != target:
                try:
                    old.unlink()
                except OSError as exc:
                    logger.warning("Could not remove old Steam %s art %s: %s", slot, old.name, exc)
        return True

    @staticmethod
    def _encode(img: "Image.Image", fmt: str) -> bytes:
        buffer = io.BytesIO()
        if fmt == "PNG":
            img.save(buffer, format="PNG")
        else:
            img.save(buffer, format="JPEG", quality=95)
        return buffer.getvalue()

    def set_custom_artwork(
        self,
        app_id: str,
        image_path: Path,
        steam_root: Optional[Path] = None,
        *,
        replace: bool = False,
    ) -> bool:
        """
        Sets a cover artwork for an app: the local cache plus the active
        account's empty Steam grid slots (landscape, portrait, hero, icon).
        Occupied slots are kept unless ``replace`` (an explicit user choice),
        which overwrites them in place without a backup. Returns False when
        Steam is there but it is not known which account is in use: the
        picture is then only in the local cache.
        """
        if not image_path or not image_path.exists():
            return False
        aid = self._valid_app_id(app_id)
        if aid is None:
            logger.error("Refused artwork for a non-numeric app id: %r", app_id)
            return False

        try:
            pil_img = open_picture(image_path.read_bytes()).convert("RGB")
            # 1. Save to local Furokuya cache
            cache_path = self.get_cached_path(aid)
            atomic_write_bytes(cache_path, self._encode(pil_img, "JPEG"))

            # 2. Fill the active account's grid slots
            grid_dir = self.active_grid_dir(steam_root)
            if grid_dir is not None:
                grid_dir.mkdir(parents=True, exist_ok=True)
                for slot, ending, size in self._FITTED_SLOTS:
                    if self._slot_files(grid_dir, aid, slot) and not replace:
                        continue
                    fitted = ImageOps.fit(pil_img, size, method=Image.Resampling.BICUBIC)
                    data = self._encode(fitted, "PNG" if ending.endswith(".png") else "JPEG")
                    self._replace_slot(grid_dir, aid, slot, grid_dir / f"{aid}{ending}", data, replace)

            self.invalidate_memory_cache(aid)
            return grid_dir is not None or self._resolve_steam_root(steam_root) is None
        except Exception as e:
            logger.error(f"Failed to apply custom artwork for app {app_id}: {e}")
            return False

    def fill_grid_from_cache(self, app_id: str, steam_root: Optional[Path] = None) -> None:
        """Give the active account's empty Steam slots the cover and hero Furokuya has already.

        A shortcut that is added again has them in the cache, so nothing is
        downloaded for it, but its Steam art went when it was removed.
        """
        aid = self._valid_app_id(app_id)
        grid_dir = self.active_grid_dir(steam_root) if aid is not None else None
        if aid is None or grid_dir is None:
            return
        cover, hero = self.get_cached_path(aid), self.get_cached_hero_path(aid)
        for slot, ending, size in self._FITTED_SLOTS:
            if self._slot_files(grid_dir, aid, slot):
                continue
            for source in (hero, cover) if slot in ("hero", "wide") else (cover,):
                try:
                    fitted = self._fitted(source, size)
                except (OSError, ValueError) as exc:
                    logger.debug("No %s art for app %s from %s: %s", slot, aid, source.name, exc)
                    continue
                data = self._encode(fitted, "PNG" if ending.endswith(".png") else "JPEG")
                self._replace_slot(grid_dir, aid, slot, grid_dir / f"{aid}{ending}", data, False)
                break

    def set_specific_grid_asset(
        self,
        app_id: str,
        asset_type: str,
        image_bytes: bytes,
        steam_root: Optional[Path] = None,
        *,
        replace: bool = True,
    ) -> bool:
        """
        Sets a specific Steam grid asset (capsule, wide, hero, logo, or icon) from raw image bytes.

        This is the artwork browser's explicit choice, so by default it
        replaces the slot in the active account's grid (no backup is kept).
        ``replace=False`` only fills an empty slot. Returns False when Steam is
        there but it is not known which account is in use; ``asset_problem``
        then says so, and whether Furokuya kept the picture for itself.
        """
        self._asset_problems.pop((str(app_id), asset_type), None)
        if not image_bytes:
            return False
        aid = self._valid_app_id(app_id)
        if aid is None or asset_type not in self.GRID_SLOT_PATTERNS:
            logger.error("Refused %r artwork for app id %r", asset_type, app_id)
            return False
        app_id = aid

        try:
            pil_img = open_picture(image_bytes)
        except NotAPicture as e:
            if isinstance(e, PictureTooLarge):
                self._asset_problems[(app_id, asset_type)] = str(e)
            logger.error(f"Failed to decode image bytes for {asset_type}: {e}")
            return False

        try:
            # 1. If capsule or hero/wide, update local Furokuya cache
            if asset_type == "capsule":
                cache_path = self.get_cached_path(app_id)
                atomic_write_bytes(cache_path, self._encode(pil_img.convert("RGB"), "JPEG"))
                self.invalidate_memory_cache(app_id)
            elif asset_type in ("hero", "wide"):
                hero_path = self.get_cached_hero_path(app_id)
                atomic_write_bytes(hero_path, self._encode(pil_img.convert("RGB"), "JPEG"))
                self.invalidate_memory_cache(app_id)

            # Check if image is animated (multi-frame)
            is_animated = getattr(pil_img, "is_animated", False) or getattr(pil_img, "n_frames", 1) > 1

            # 2. Save into the active account's Steam grid folder only
            grid_dir = self.active_grid_dir(steam_root)
            if grid_dir is None:
                if self._resolve_steam_root(steam_root) is None:
                    return True  # no Steam here that could show it
                kept = "Not applied" if asset_type in ("logo", "icon") else "Saved only in Furokuya"
                self._asset_problems[(app_id, asset_type)] = (
                    f"{kept}: Steam does not say which account is in use. "
                    "Log in to Steam, then choose the picture again."
                )
                return False
            grid_dir.mkdir(parents=True, exist_ok=True)

            if asset_type == "capsule":
                name_still, size = f"{app_id}p.jpg", (600, 900)
                name_anim = f"{app_id}p.png"
            elif asset_type == "wide":
                name_still, size = f"{app_id}.jpg", (920, 430)
                name_anim = f"{app_id}.png"
            elif asset_type == "hero":
                name_still, size = f"{app_id}_hero.jpg", (1920, 620)
                name_anim = f"{app_id}_hero.png"
            elif asset_type == "logo":
                name_still, size = f"{app_id}_logo.png", None
                name_anim = f"{app_id}_logo.png"
            else:  # icon
                name_still, size = f"{app_id}_icon.png", (ICON_SIZE, ICON_SIZE)
                name_anim = name_still

            if asset_type == "icon":  # one that stands still, with what is clear around it
                fitted = ImageOps.fit(pil_img.convert("RGBA"), (ICON_SIZE, ICON_SIZE), method=Image.Resampling.LANCZOS)
                target, data = grid_dir / name_still, png_of_icon(fitted)
            elif is_animated:
                target, data = grid_dir / name_anim, image_bytes
            elif size is None:
                target, data = grid_dir / name_still, self._encode(pil_img.convert("RGBA"), "PNG")
            else:
                fitted = ImageOps.fit(pil_img.convert("RGB"), size, method=Image.Resampling.BICUBIC)
                target, data = grid_dir / name_still, self._encode(fitted, "JPEG")
            self._replace_slot(grid_dir, app_id, asset_type, target, data, replace)
            return True
        except Exception as e:
            logger.error(f"Failed to set {asset_type} for app {app_id}: {e}")
            return False

    @staticmethod
    def _fitted(path: Path, size: tuple[int, int]) -> "Image.Image":
        with open_picture(path.read_bytes()) as picture:
            scale = max(size[0] / picture.width, size[1] / picture.height)
            # A JPEG can be read at a half or a quarter of its size, which is much quicker.
            picture.draft(None, (ceil(picture.width * scale), ceil(picture.height * scale)))
            # A flat slice of an upright cover shows its upper half, where the faces are.
            flat = picture.height > picture.width and size[0] > size[1]
            centering = (0.5, 0.35 if flat else 0.5)
            return ImageOps.fit(picture.convert("RGB"), size, method=Image.Resampling.BICUBIC, centering=centering)

    # From here to the end only the old window uses it, like _PerSizeLRU above.

    def get_cover_image(  # pragma: no cover
        self, app_id: str, title: str = "", size: tuple[int, int] = (270, 125), badge: str = ""
    ):
        """Retrieves a CTkImage for the given AppID, from disk cache, or one of Furoko's covers.

        ``badge`` is a status word to mark it with.
        """
        import customtkinter as ctk
        from .gui import furoko
        from .gui.look import BADGES, badged

        badge = badge if badge in BADGES else ""
        cache_key = (str(app_id), badge, size) if badge else (str(app_id), size)
        cache_path = self.get_cached_path(str(app_id))

        # If already cached in memory from disk
        known = self._image_cache.get(cache_key)
        if known is not None:
            return known

        if cache_path.exists() and cache_path.stat().st_size > 0:
            try:
                pil_img = badged(self._fitted(cache_path, size), badge)
                ctk_img = ctk.CTkImage(light_image=pil_img, dark_image=pil_img, size=size)
                self._image_cache[cache_key] = ctk_img
                return ctk_img
            except Exception as e:
                logger.warning(f"Failed to process cached image {cache_path}: {e}")

        # Fallback image with memory caching
        fallback_key = (str(app_id), badge, size)
        known = self._fallback_cache.get(fallback_key)
        if known is not None:
            return known

        pil_img = badged(furoko.cover(str(app_id), size), badge)
        ctk_img = ctk.CTkImage(light_image=pil_img, dark_image=pil_img, size=size)
        self._fallback_cache[fallback_key] = ctk_img
        return ctk_img

    def prepare_covers(self, covers: Iterable[tuple[str, str]], size: tuple[int, int]) -> None:  # pragma: no cover
        """Worker thread: have ``get_cover_image`` ready for these app ids and badges, so that the window need not wait."""
        def _prepare(cover: tuple[str, str]) -> None:
            try:
                self.get_cover_image(cover[0], size=size, badge=cover[1])
            except Exception as exc:  # the window tries it again
                logger.debug("Could not prepare the cover of app %s: %s", cover[0], exc)

        with ThreadPoolExecutor(DOWNLOAD_POOL_SIZE) as pool:
            list(pool.map(_prepare, covers))

    def banner_picture(  # pragma: no cover
        self, app_id: str, title: str = "", size: tuple[int, int] = (1280, 382), with_furoko: bool = True
    ) -> "Image.Image":
        """The picture across the top of a game's page or beside the list, in this size.

        A picture that is upright or small is shown whole in front of a blurred one of itself.
        A game without any gets one of Furoko's, without her when she is to stand in front of it.
        Only what is in the cache is used, so the Tk thread never walks Steam's folders. The
        manager keeps the last one: a page is built again after each scan.
        """
        for path in (self.get_cached_hero_path(str(app_id)), self.get_cached_path(str(app_id))):
            try:
                key = (path, size, path.stat().st_mtime_ns)
                if self._banner is None or self._banner[0] != key:
                    self._banner = (key, self._across(self._whole(path, key[2]), size))
                return self._banner[1]
            except FileNotFoundError:
                continue
            except Exception as e:
                logger.warning(f"Failed to process cached banner {path}: {e}")
        from .gui import furoko

        return furoko.backdrop(str(app_id), size, with_her=with_furoko)

    def banner_state(self, app_id: str) -> tuple[int, ...]:  # pragma: no cover
        """Another value once ``banner_picture`` would show another picture."""
        found = []
        for path in (self.get_cached_hero_path(str(app_id)), self.get_cached_path(str(app_id))):
            try:
                found.append(path.stat().st_mtime_ns)
            except OSError:
                found.append(0)
        return tuple(found)

    def _whole(self, path: Path, changed: int) -> "Image.Image":  # pragma: no cover
        """The picture in this file. The last one is kept: while the window is resized it is needed for every size."""
        key = (path, changed)
        if self._banner_source is None or self._banner_source[0] != key:
            with open_picture(path.read_bytes()) as picture:
                self._banner_source = (key, picture.convert("RGB"))
        return self._banner_source[1]

    @staticmethod
    def _across(picture: "Image.Image", size: tuple[int, int]) -> "Image.Image":  # pragma: no cover
        from .gui.look import fullest_part, in_front_of_itself, soft_below

        upright, shape = picture.width < picture.height, size[0] / size[1]
        if shape < 1.3 and upright:  # beside the list it fills its place
            return soft_below(ImageOps.fit(picture, size, method=Image.Resampling.BICUBIC, centering=(0.5, 0.3)))
        if upright or picture.width < size[0] * 0.55:
            return in_front_of_itself(picture, size)
        if shape < 2:
            centering = (fullest_part(picture, size), 0.4)
            return ImageOps.fit(picture, size, method=Image.Resampling.BICUBIC, centering=centering)
        # The upper part of a wide picture shows more than its middle.
        return ImageOps.fit(picture, size, method=Image.Resampling.BICUBIC, centering=(0.5, 0.4))
