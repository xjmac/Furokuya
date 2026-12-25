import io
import requests
from collections import OrderedDict
import logging
import time
from pathlib import Path
from typing import Optional, Any
from PIL import Image, ImageDraw, ImageOps
from . import grid_art
from .safe_write import atomic_write_bytes
from .utils import ensure_private_cache_dir

logger = logging.getLogger(__name__)

# Art downloads (library cover prefetch, artwork browser previews) run on a pool this big.
DOWNLOAD_POOL_SIZE = 3


class _PerSizeLRU:
    """In-memory image cache with one least-recently-used list per image size.

    Keys are tuples whose last item is the size. Poster, list thumbnail and hero
    images each get their own ``limit()`` entries, so filling one size never
    pushes out another (one shared list made a big library evict the images a
    rebuild was about to need again).
    """

    def __init__(self, limit):
        self._limit = limit
        self._buckets: dict[Any, OrderedDict] = {}

    def _bucket(self, key):
        return self._buckets.get(key[-1])

    def __contains__(self, key) -> bool:
        bucket = self._bucket(key)
        return bucket is not None and key in bucket

    def __getitem__(self, key):
        bucket = self._bucket(key)
        if bucket is None or key not in bucket:
            raise KeyError(key)
        bucket.move_to_end(key)
        return bucket[key]

    def __setitem__(self, key, value) -> None:
        bucket = self._buckets.setdefault(key[-1], OrderedDict())
        bucket[key] = value
        bucket.move_to_end(key)
        while len(bucket) > max(1, int(self._limit())):
            bucket.popitem(last=False)

    def __delitem__(self, key) -> None:
        bucket = self._bucket(key)
        if bucket is None or key not in bucket:
            raise KeyError(key)
        del bucket[key]

    def __len__(self) -> int:
        return sum(len(bucket) for bucket in self._buckets.values())

    def keys(self) -> list:
        return [key for bucket in self._buckets.values() for key in bucket]

    def size_count(self, size) -> int:
        bucket = self._buckets.get(size)
        return len(bucket) if bucket else 0

    def clear(self) -> None:
        self._buckets.clear()


class CoverArtManager:
    """Handles fetching, caching, and generating Steam game cover art banners."""

    CACHE_DIR = Path.home() / ".cache" / "vnpatchmanager" / "covers"
    STEAM_CAPSULE_URL = "https://cdn.akamai.steamstatic.com/steam/apps/{appid}/library_600x900_2x.jpg"
    STEAM_HEADER_URL = "https://cdn.akamai.steamstatic.com/steam/apps/{appid}/header.jpg"
    MAX_CACHE_SIZE = 400  # per image size (poster, list thumbnail, hero)

    def __init__(
        self,
        cache_dir: Optional[Path] = None,
        session: Optional[requests.Session] = None,
        steamgriddb_client: Optional[Any] = None,
    ):
        self.cache_dir = cache_dir or self.CACHE_DIR
        ensure_private_cache_dir(self.cache_dir.parent)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._image_cache = _PerSizeLRU(lambda: self.MAX_CACHE_SIZE)
        self._fallback_cache = _PerSizeLRU(lambda: self.MAX_CACHE_SIZE)
        # App ids whose Steam library cache search found no hero this session.
        self._hero_steam_misses: set[str] = set()
        # (app id, asset type) -> why the last picture chosen for it did not reach Steam.
        self._asset_problems: dict[tuple[str, str], str] = {}
        self._session = session or requests.Session()
        self.steamgriddb_client = steamgriddb_client

    def _get(self, url: str, headers: Optional[dict] = None, timeout: int = 5):
        return self._session.get(url, headers=headers, timeout=timeout)

    def _post(self, url: str, json: Optional[dict] = None, headers: Optional[dict] = None, timeout: int = 5):
        return self._session.post(url, json=json, headers=headers, timeout=timeout)

    def download_image_bytes(self, url: str, timeout: int = 12) -> Optional[bytes]:
        """Downloads raw image bytes from URL using connection pool."""
        if not url:
            return None
        try:
            headers = {"User-Agent": "VNPM/2.0 (Linux; SteamDeck; github.com/user/VNPM)"}
            resp = self._get(url, headers=headers, timeout=timeout)
            if resp.status_code == 200 and len(resp.content) > 0:
                return resp.content
        except Exception as e:
            logger.warning(f"Failed to download image from {url}: {e}")
        return None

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
        image_bytes = None
        if steamgriddb_client and hasattr(steamgriddb_client, "download_image_bytes"):
            image_bytes = steamgriddb_client.download_image_bytes(url, timeout=timeout)
        if not image_bytes:
            image_bytes = self.download_image_bytes(url, timeout=timeout)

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

    def check_steam_grid(self, app_id: str, steam_root: Optional[Path] = None, portrait_only: bool = False) -> bool:
        """Checks if cover artwork already exists in Steam userdata grid directories."""
        if not steam_root:
            from .steam_scanner import SteamScanner
            steam_root = SteamScanner.get_steam_root()

        if not steam_root:
            return False

        userdata_dir = steam_root / "userdata"
        if not userdata_dir.exists():
            return False

        cache_path = self.get_cached_path(str(app_id))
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
                if cand.exists() and cand.stat().st_size > 0:
                    try:
                        import shutil
                        shutil.copy2(cand, cache_path)
                        self.invalidate_memory_cache(str(app_id))
                        return True
                    except Exception as e:
                        logger.warning(f"Error copying grid image {cand}: {e}")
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

        for c_dir in app_cache_dirs:
            if not c_dir.exists():
                continue
            # Subdirectory check: {app_id}/library_hero.jpg, {app_id}/header.jpg, etc.
            app_sub = c_dir / str(app_id)
            if app_sub.is_dir():
                for name in ("library_hero.jpg", "header.jpg", "library_header.jpg"):
                    cand = app_sub / name
                    if cand.exists() and cand.stat().st_size > 0:
                        try:
                            import shutil
                            shutil.copy2(cand, hero_cache_path)
                            return True
                        except Exception as e:
                            logger.warning(f"Error copying librarycache hero {cand}: {e}")

            # Flat file check: {app_id}_library_hero.jpg, {app_id}_header.jpg, etc.
            for pat in (f"{app_id}_library_hero.jpg", f"{app_id}_header.jpg", f"{app_id}_library_header.jpg"):
                cand = c_dir / pat
                if cand.exists() and cand.stat().st_size > 0:
                    try:
                        import shutil
                        shutil.copy2(cand, hero_cache_path)
                        return True
                    except Exception as e:
                        logger.warning(f"Error copying librarycache flat hero {cand}: {e}")

        # 2. Search Steam userdata grid directories: {app_id}_hero.jpg, {app_id}.jpg (if landscape)
        for udir in user_dirs:
            grid_dir = udir / "config" / "grid"
            if not grid_dir.exists():
                continue
            # Prefer explicit hero files first
            for pat in (f"{app_id}_hero.jpg", f"{app_id}_hero.png"):
                cand = grid_dir / pat
                if cand.exists() and cand.stat().st_size > 0:
                    try:
                        import shutil
                        shutil.copy2(cand, hero_cache_path)
                        return True
                    except Exception as e:
                        logger.warning(f"Error copying grid hero {cand}: {e}")

            # Wide header files in grid: {app_id}.jpg, {app_id}.png
            for pat in (f"{app_id}.jpg", f"{app_id}.png", f"{app_id}_header.jpg"):
                cand = grid_dir / pat
                if cand.exists() and cand.stat().st_size > 0:
                    try:
                        with Image.open(cand) as im:
                            w, h = im.size
                            if w >= h:
                                import shutil
                                shutil.copy2(cand, hero_cache_path)
                                return True
                    except Exception:
                        pass

        return False

    def fetch_vndb_cover(self, vn_id: Optional[str] = None, title: Optional[str] = None) -> Optional[str]:
        """Queries VNDB Kana API for a Visual Novel's cover artwork URL."""
        if not vn_id and not title:
            return None

        url = "https://api.vndb.org/kana/vn"
        headers = {"User-Agent": "VNPM/2.0 (Linux; SteamDeck; github.com/user/VNPM)"}
        payload: dict[str, Any] = {"fields": "id, title, image.url"}

        if vn_id:
            payload["filters"] = ["id", "=", vn_id]
        else:
            payload["filters"] = ["search", "=", title]

        try:
            resp = self._post(url, json=payload, headers=headers, timeout=5)
            if resp.status_code == 200:
                data = resp.json()
                results = data.get("results", [])
                if results:
                    img_info = results[0].get("image")
                    if img_info and isinstance(img_info, dict) and img_info.get("url"):
                        return img_info["url"]
        except Exception as e:
            logger.warning(f"Failed fetching VNDB cover for {vn_id or title}: {e}")
        return None

    HEADER_ONLY_RETRY_SECONDS = 7 * 24 * 3600

    def _header_only_marker(self, app_id: str) -> Path:
        return self.cache_dir / f"{app_id}.header-only"

    def _header_only_is_fresh(self, app_id: str) -> bool:
        try:
            age = time.time() - self._header_only_marker(str(app_id)).stat().st_mtime
        except OSError:
            return False
        return 0 <= age < self.HEADER_ONLY_RETRY_SECONDS

    def _store_cover(self, app_id: Any, data: bytes, header_only: bool = False) -> None:
        """Write the cover cache file atomically and keep the header-only marker in step."""
        atomic_write_bytes(self.get_cached_path(str(app_id)), data)
        marker = self._header_only_marker(str(app_id))
        try:
            if header_only:
                atomic_write_bytes(marker, b"")
            else:
                marker.unlink(missing_ok=True)
        except OSError as exc:
            logger.debug("Could not update header-only marker for %s: %s", app_id, exc)
        self.invalidate_memory_cache(str(app_id))

    def _store_hero(self, app_id: Any, data: bytes) -> None:
        """Write the hero cache file atomically and drop the "nothing found" marker."""
        atomic_write_bytes(self.get_cached_hero_path(str(app_id)), data)
        try:
            (self.cache_dir / f"{app_id}.hero-miss").unlink(missing_ok=True)
        except OSError:
            pass
        self.invalidate_memory_cache(str(app_id))

    def adopt_art(self, app_id: str, old_app_id: str) -> None:
        """Give a shortcut the art VNPM stored under the id it used for it before.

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

    def download_cover(
        self,
        app_id: str,
        game_data: Optional[dict] = None,
        steamgriddb_client: Optional[Any] = None,
    ) -> bool:
        """Attempts to download game cover artwork (prioritizing 2:3 portrait capsules) from Steam Grid, Steam CDN, or VNDB Kana API."""
        cache_path = self.get_cached_path(str(app_id))
        if cache_path.exists() and cache_path.stat().st_size > 0:
            is_legacy_wide = False
            try:
                with Image.open(cache_path) as im:
                    w, h = im.size
                    if w > h * 1.15:
                        is_legacy_wide = True
            except Exception:
                pass
            if not is_legacy_wide:
                return True
            if self._header_only_is_fresh(app_id):
                # Only the wide header exists; do not repeat every download each scan.
                return True

        # 1. Check local Steam userdata grid files (prioritizing portrait {app_id}p.jpg)
        if self.check_steam_grid(str(app_id), portrait_only=True):
            return True

        headers = {"User-Agent": "Mozilla/5.0 (Linux; SteamDeck; VNPM)"}

        # 2. Try Steam Library Capsule URLs (600x900 / 300x450 portrait)
        cdn_urls = [
            self.STEAM_CAPSULE_URL.format(appid=app_id),
            f"https://cdn.akamai.steamstatic.com/steam/apps/{app_id}/library_600x900.jpg",
            f"https://cdn.cloudflare.steamstatic.com/steam/apps/{app_id}/library_600x900_2x.jpg",
            f"https://cdn.cloudflare.steamstatic.com/steam/apps/{app_id}/library_600x900.jpg",
        ]
        for url in cdn_urls:
            try:
                resp = self._get(url, headers=headers, timeout=4)
                if resp.status_code == 200 and len(resp.content) > 0:
                    self._store_cover(app_id, resp.content)
                    return True
            except Exception as e:
                logger.warning(f"Failed downloading {url} for app {app_id}: {e}")

        # 3. Try SteamGridDB for high-res 600x900 capsule artwork
        sgdb = steamgriddb_client or self.steamgriddb_client
        if sgdb and hasattr(sgdb, "has_api_key") and sgdb.has_api_key():
            try:
                gid = sgdb.get_game_by_steam_appid(str(app_id))
                if not gid and game_data and game_data.get("name"):
                    results = sgdb.search_games(game_data["name"])
                    if results:
                        gid = results[0].get("id")
                if gid:
                    assets = sgdb.get_assets(gid, "capsule")
                    if assets and assets[0].get("url"):
                        sgdb_bytes = self.download_image_bytes(assets[0]["url"], timeout=8)
                        if sgdb_bytes and len(sgdb_bytes) > 0:
                            self._store_cover(app_id, sgdb_bytes)
                            if game_data and game_data.get("is_non_steam"):
                                self.set_custom_artwork(str(app_id), cache_path)
                            return True
            except Exception as e:
                logger.debug(f"SteamGridDB capsule fetch error for {app_id}: {e}")

        # 4. Try VNDB Kana API for Visual Novel cover art (authentic vertical package artwork)
        if game_data:
            vndb_meta = game_data.get("vndb", {})
            vn_id = vndb_meta.get("vn_id")
            game_name = game_data.get("name")
            vndb_cover_url = self.fetch_vndb_cover(vn_id=vn_id, title=game_name)
            if vndb_cover_url:
                try:
                    resp = self._get(vndb_cover_url, headers=headers, timeout=6)
                    if resp.status_code == 200 and len(resp.content) > 0:
                        self._store_cover(app_id, resp.content)
                        if game_data.get("is_non_steam"):
                            self.set_custom_artwork(str(app_id), cache_path)
                        return True
                except Exception as e:
                    logger.warning(f"Failed downloading VNDB cover {vndb_cover_url}: {e}")

            matched_aid = vndb_meta.get("matched_app_id")
            if matched_aid and str(matched_aid) != str(app_id):
                matched_urls = [
                    self.STEAM_CAPSULE_URL.format(appid=matched_aid),
                    f"https://cdn.akamai.steamstatic.com/steam/apps/{matched_aid}/library_600x900.jpg",
                    f"https://cdn.cloudflare.steamstatic.com/steam/apps/{matched_aid}/library_600x900_2x.jpg",
                    f"https://cdn.cloudflare.steamstatic.com/steam/apps/{matched_aid}/library_600x900.jpg",
                ]
                for m_url in matched_urls:
                    try:
                        resp = self._get(m_url, headers=headers, timeout=4)
                        if resp.status_code == 200 and len(resp.content) > 0:
                            self._store_cover(app_id, resp.content)
                            if game_data.get("is_non_steam"):
                                self.set_custom_artwork(str(app_id), cache_path)
                            return True
                    except Exception:
                        pass

        # 4. Try Steam Store API for capsule or fallback
        try:
            api_url = f"https://store.steampowered.com/api/appdetails?appids={app_id}&filters=basic"
            resp = self._get(api_url, headers=headers, timeout=4)
            if resp.status_code == 200:
                data = resp.json()
                app_data = data.get(str(app_id), {}).get("data", {})
                img_url = app_data.get("capsule_imagev5") or app_data.get("capsule_image") or app_data.get("header_image")
                if img_url:
                    img_resp = self._get(img_url, headers=headers, timeout=4)
                    if img_resp.status_code == 200 and len(img_resp.content) > 0:
                        self._store_cover(app_id, img_resp.content)
                        return True
        except Exception as e:
            logger.warning(f"Failed fallback download for app {app_id}: {e}")

        # 5. Check local Steam userdata grid for any artwork format before downloading wide headers
        if self.check_steam_grid(str(app_id), portrait_only=False):
            return True

        # 6. Last resort fallback to wide Steam header if no capsule or VNDB artwork found
        fallback_headers = [
            self.STEAM_HEADER_URL.format(appid=app_id),
            f"https://cdn.cloudflare.steamstatic.com/steam/apps/{app_id}/header.jpg",
        ]
        for h_url in fallback_headers:
            try:
                resp = self._get(h_url, headers=headers, timeout=4)
                if resp.status_code == 200 and len(resp.content) > 0:
                    # Only a wide header exists: remember it so scans stop retrying.
                    self._store_cover(app_id, resp.content, header_only=True)
                    return True
            except Exception:
                pass

        return False

    def download_hero(
        self,
        app_id: str,
        game_data: Optional[dict] = None,
        steamgriddb_client: Optional[Any] = None,
    ) -> bool:
        """Attempts to obtain a landscape hero banner for the visual novel detail view."""
        hero_path = self.get_cached_hero_path(str(app_id))
        if hero_path.exists() and hero_path.stat().st_size > 0:
            is_valid = True
            try:
                with Image.open(hero_path) as im:
                    w, h = im.size
                    if w < h:
                        is_valid = False
            except Exception:
                is_valid = False
            if is_valid:
                return True
            else:
                try:
                    hero_path.unlink(missing_ok=True)
                except Exception:
                    pass

        miss = self.cache_dir / f"{app_id}.hero-miss"
        try:
            if 0 <= time.time() - miss.stat().st_mtime < self.HEADER_ONLY_RETRY_SECONDS:
                return False
        except OSError:
            pass

        # 1. Check local Steam librarycache and grid
        if self.check_steam_library_hero(str(app_id)):
            miss.unlink(missing_ok=True)
            return True

        headers = {"User-Agent": "Mozilla/5.0 (Linux; SteamDeck; VNPM)"}

        # 2. Try Steam CDN landscape URLs (hero and header)
        cdn_urls = [
            f"https://cdn.akamai.steamstatic.com/steam/apps/{app_id}/library_hero.jpg",
            f"https://cdn.akamai.steamstatic.com/steam/apps/{app_id}/header.jpg",
            f"https://cdn.cloudflare.steamstatic.com/steam/apps/{app_id}/library_hero.jpg",
            f"https://cdn.cloudflare.steamstatic.com/steam/apps/{app_id}/header.jpg",
        ]
        for url in cdn_urls:
            try:
                resp = self._get(url, headers=headers, timeout=4)
                if resp.status_code == 200 and len(resp.content) > 0:
                    self._store_hero(app_id, resp.content)
                    return True
            except Exception as e:
                logger.debug(f"Failed downloading hero {url} for app {app_id}: {e}")

        # 3. Try SteamGridDB for hero / wide assets
        sgdb = steamgriddb_client or self.steamgriddb_client
        if sgdb and hasattr(sgdb, "has_api_key") and sgdb.has_api_key():
            try:
                gid = sgdb.get_game_by_steam_appid(str(app_id))
                if not gid and game_data and game_data.get("name"):
                    results = sgdb.search_games(game_data["name"])
                    if results:
                        gid = results[0].get("id")
                if gid:
                    for asset_type in ("hero", "wide"):
                        assets = sgdb.get_assets(gid, asset_type)
                        if assets and assets[0].get("url"):
                            sgdb_bytes = self.download_image_bytes(assets[0]["url"], timeout=8)
                            if sgdb_bytes and len(sgdb_bytes) > 0:
                                self._store_hero(app_id, sgdb_bytes)
                                return True
            except Exception as e:
                logger.debug(f"SteamGridDB hero fetch error for {app_id}: {e}")

        # 4. Fallback for non-Steam or matched app id
        if game_data:
            vndb_meta = game_data.get("vndb", {})
            matched_aid = vndb_meta.get("matched_app_id")
            if matched_aid and str(matched_aid) != str(app_id):
                matched_urls = [
                    f"https://cdn.akamai.steamstatic.com/steam/apps/{matched_aid}/library_hero.jpg",
                    f"https://cdn.akamai.steamstatic.com/steam/apps/{matched_aid}/header.jpg",
                    f"https://cdn.cloudflare.steamstatic.com/steam/apps/{matched_aid}/library_hero.jpg",
                    f"https://cdn.cloudflare.steamstatic.com/steam/apps/{matched_aid}/header.jpg",
                ]
                for m_url in matched_urls:
                    try:
                        resp = self._get(m_url, headers=headers, timeout=4)
                        if resp.status_code == 200 and len(resp.content) > 0:
                            self._store_hero(app_id, resp.content)
                            return True
                    except Exception:
                        pass

        # Nothing found anywhere: remember it so each scan does not repeat every request.
        try:
            atomic_write_bytes(self.cache_dir / f"{app_id}.hero-miss", b"")
        except OSError as exc:
            logger.debug("Could not record hero miss for %s: %s", app_id, exc)
        return False

    def invalidate_memory_cache(self, app_id: Optional[str] = None):
        """Clears memory cache for a given app_id or all app_ids."""
        if app_id is None:
            self._image_cache.clear()
            self._fallback_cache.clear()
        else:
            aid_str = str(app_id)
            hero_aid_str = f"{aid_str}_hero"
            for k in list(self._image_cache.keys()):
                if k[0] in (aid_str, hero_aid_str):
                    del self._image_cache[k]
            for k in list(self._fallback_cache.keys()):
                if k[0] in (aid_str, hero_aid_str):
                    del self._fallback_cache[k]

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

    # Slots VNPM can make from a cover: (slot, end of the file name, size).
    _FITTED_SLOTS = (
        ("wide", ".jpg", (920, 430)),
        ("capsule", "p.jpg", (600, 900)),
        ("hero", "_hero.jpg", (1920, 620)),
        ("icon", "_icon.jpg", (32, 32)),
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
            pil_img = Image.open(image_path).convert("RGB")
            # 1. Save to local VNPM cache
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
                    self._replace_slot(
                        grid_dir, aid, slot, grid_dir / f"{aid}{ending}", self._encode(fitted, "JPEG"), replace
                    )

            self.invalidate_memory_cache(aid)
            return grid_dir is not None or self._resolve_steam_root(steam_root) is None
        except Exception as e:
            logger.error(f"Failed to apply custom artwork for app {app_id}: {e}")
            return False

    def fill_grid_from_cache(self, app_id: str, steam_root: Optional[Path] = None) -> None:
        """Give the active account's empty Steam slots the cover and hero VNPM has already.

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
                    with Image.open(source) as picture:
                        fitted = ImageOps.fit(picture.convert("RGB"), size, method=Image.Resampling.BICUBIC)
                except (OSError, ValueError) as exc:
                    logger.debug("No %s art for app %s from %s: %s", slot, aid, source.name, exc)
                    continue
                self._replace_slot(grid_dir, aid, slot, grid_dir / f"{aid}{ending}", self._encode(fitted, "JPEG"), False)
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
        then says so, and whether VNPM kept the picture for itself.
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
            pil_img = Image.open(io.BytesIO(image_bytes))
        except Exception as e:
            logger.error(f"Failed to decode image bytes for {asset_type}: {e}")
            return False

        try:
            # 1. If capsule or hero/wide, update local VNPM cache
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
                kept = "Not applied" if asset_type in ("logo", "icon") else "Saved only in VNPM"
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
                name_still, size = f"{app_id}_icon.jpg", (32, 32)
                name_anim = f"{app_id}_icon.png"

            if is_animated:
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

    def generate_fallback_image(self, title: str, size: tuple[int, int]) -> 'Image.Image':
        """Generates an aesthetic dark-gradient banner for games without cover art."""
        w, h = size
        w = max(w, 10)
        h = max(h, 10)
        img = Image.new("RGB", (w, h), color=(24, 28, 38))
        draw = ImageDraw.Draw(img)

        # Subtle diagonal gradient
        for y in range(h):
            ratio = y / max(h, 1)
            r = int(22 + ratio * 16)
            g = int(27 + ratio * 20)
            b = int(37 + ratio * 30)
            draw.line([(0, y), (w, y)], fill=(r, g, b))

        # Clean border outline
        draw.rectangle([0, 0, w - 1, h - 1], outline=(51, 65, 85), width=1)

        # Decorative central badge with initials
        initials = "".join([part[0] for part in title.split() if part][:4]).upper() or "VN"
        pill_w = min(w - 16, 120)
        pill_h = min(h - 16, 36)
        px1 = (w - pill_w) // 2
        py1 = (h - pill_h) // 2
        px2 = px1 + pill_w
        py2 = py1 + pill_h

        if pill_w > 10 and pill_h > 10:
            draw.rounded_rectangle([px1, py1, px2, py2], radius=6, fill=(15, 23, 42), outline=(71, 85, 105), width=1)
            draw.text((w // 2 - (len(initials) * 4), py1 + max(2, (pill_h - 14) // 2)), initials, fill=(226, 232, 240))
        return img

    def get_cover_image(self, app_id: str, title: str = "", size: tuple[int, int] = (270, 125)):
        """Retrieves a CTkImage for the given AppID, from disk cache or procedural fallback."""
        import customtkinter as ctk  # type: ignore[import-untyped]

        cache_key = (str(app_id), size)
        cache_path = self.get_cached_path(str(app_id))

        # If already cached in memory from disk
        if cache_key in self._image_cache:
            return self._image_cache[cache_key]

        if cache_path.exists() and cache_path.stat().st_size > 0:
            try:
                pil_img = Image.open(cache_path).convert("RGB")
                pil_img = ImageOps.fit(pil_img, size, method=Image.Resampling.BICUBIC)
                ctk_img = ctk.CTkImage(light_image=pil_img, dark_image=pil_img, size=size)
                self._image_cache[cache_key] = ctk_img
                return ctk_img
            except Exception as e:
                logger.warning(f"Failed to process cached image {cache_path}: {e}")

        # Fallback image with memory caching
        fallback_key = (str(app_id), title or "", size)
        if fallback_key in self._fallback_cache:
            return self._fallback_cache[fallback_key]

        pil_img = self.generate_fallback_image(title or str(app_id), size)
        ctk_img = ctk.CTkImage(light_image=pil_img, dark_image=pil_img, size=size)
        self._fallback_cache[fallback_key] = ctk_img
        return ctk_img

    def get_hero_image(
        self,
        app_id: str,
        title: str = "",
        size: tuple[int, int] = (640, 220),
        game_data: Optional[dict] = None,
        search_steam: bool = True,
    ):
        """Retrieves a CTkImage hero banner for the visual novel detail view.

        ``search_steam=False`` skips the Steam library cache search, so the Tk
        thread never walks Steam folders; the game page runs
        ``check_steam_library_hero`` on a worker instead.
        """
        import customtkinter as ctk

        cache_key = (f"{app_id}_hero", size)
        hero_path = self.get_cached_hero_path(str(app_id))

        if cache_key in self._image_cache:
            return self._image_cache[cache_key]

        # 1. Check disk cache
        if hero_path.exists() and hero_path.stat().st_size > 0:
            try:
                pil_img = Image.open(hero_path).convert("RGB")
                pil_img = ImageOps.fit(pil_img, size, method=Image.Resampling.BICUBIC)
                ctk_img = ctk.CTkImage(light_image=pil_img, dark_image=pil_img, size=size)
                self._image_cache[cache_key] = ctk_img
                return ctk_img
            except Exception as e:
                logger.warning(f"Failed to process cached hero image {hero_path}: {e}")

        # 2. Synchronous local Steam library discovery
        if search_steam and self.check_steam_library_hero(str(app_id)):
            if hero_path.exists() and hero_path.stat().st_size > 0:
                try:
                    pil_img = Image.open(hero_path).convert("RGB")
                    pil_img = ImageOps.fit(pil_img, size, method=Image.Resampling.BICUBIC)
                    ctk_img = ctk.CTkImage(light_image=pil_img, dark_image=pil_img, size=size)
                    self._image_cache[cache_key] = ctk_img
                    return ctk_img
                except Exception as e:
                    logger.warning(f"Failed to process local hero image {hero_path}: {e}")

        # 3. Fallback procedural banner
        fallback_key = (f"{app_id}_hero", title or "", size)
        if fallback_key in self._fallback_cache:
            return self._fallback_cache[fallback_key]

        pil_img = self.generate_fallback_image(title or str(app_id), size)
        ctk_img = ctk.CTkImage(light_image=pil_img, dark_image=pil_img, size=size)
        self._fallback_cache[fallback_key] = ctk_img
        return ctk_img

