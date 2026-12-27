import logging
import threading
import requests
from urllib.parse import quote, urlsplit
from typing import Optional, List, Dict, Any, NamedTuple, Set, Tuple

from . import pictures
from .patch_titles import find_title, search_names
from .utils import redact_secret

logger = logging.getLogger(__name__)


class Problem(NamedTuple):
    """Why SteamGridDB did not answer a question."""

    kind: str
    text: str


KEY_REFUSED = Problem("key", "SteamGridDB refused the API key. Check it in Settings.")
TOO_MANY_REQUESTS = Problem("busy", "SteamGridDB got too many requests. Try again in a few minutes.")
BROKEN = Problem("server", "SteamGridDB has a problem right now. Try again later.")
UNREACHABLE = Problem("network", "SteamGridDB could not be reached. Check the network connection.")


def api_key_problem(api_key: str) -> str:
    """Why this text cannot be a SteamGridDB key, or "". It would only fail later, and end up in the log."""
    if all("!" <= char <= "~" for char in api_key.strip()):
        return ""
    return "A SteamGridDB key has no spaces, line breaks or special letters in it. Copy the key again."


def is_video(url: Any) -> bool:
    """SteamGridDB shows animated art in its lists as a short video, which Furokuya cannot open."""
    return urlsplit(str(url or "")).path.lower().endswith((".webm", ".mp4"))


def _says_animated(item: Dict[str, Any]) -> bool:
    """True when SteamGridDB says so. PNG and WebP hold both kinds, so the format says nothing."""
    return (
        item.get("types") == "animated"
        or item.get("animated") is True
        or item.get("mime") == "image/gif"
        or is_video(item.get("thumb"))
    )


def find_game(client: Any, app_id: str, name: str) -> Tuple[Optional[int], List[Dict[str, Any]]]:
    """The SteamGridDB id of a game, and else the games whose names are like ``name``. See ``client.last_problem``."""
    others: List[Dict[str, Any]] = []
    if app_id.isdigit() and int(app_id) < 2 ** 31:  # larger ones are shortcuts, which SteamGridDB does not know
        game_id = client.get_game_by_steam_appid(app_id)
        if game_id or isinstance(client.last_problem, Problem):
            return game_id, others
    for query in search_names(name):
        found = client.search_games(query)
        index = find_title(name, [(game.get("name"),) for game in found])
        if index is not None:
            return found[index].get("id"), others
        others = others or found
        if isinstance(client.last_problem, Problem):
            break
    return None, others


class SteamGridDBClient:
    """
    Client for querying SteamGridDB API v2 and resolving artwork across
    SteamGridDB, VNDB, and Steam CDN.
    """

    API_BASE = "https://www.steamgriddb.com/api/v2"

    def __init__(self, api_key: str = "", session: Optional[requests.Session] = None):
        self._session = session or pictures.http_session()
        self._calls = threading.local()
        self._logged: Set[str] = set()
        self.api_key = ""
        self.set_api_key(api_key)

    def set_api_key(self, api_key: str) -> bool:
        """Use ``api_key`` from now on. A key that cannot be one is refused (see ``api_key_problem``): there is none then."""
        refused = api_key_problem(api_key)
        if refused:
            logger.warning("The SteamGridDB key was not used: %s", refused)
        self.api_key = "" if refused else api_key.strip()
        self._logged.clear()
        return not refused

    @property
    def last_problem(self) -> Optional[Problem]:
        """Why the last question this thread asked got no answer. None when SteamGridDB answered."""
        return getattr(self._calls, "problem", None)

    def has_api_key(self) -> bool:
        return bool(self.api_key)

    def _get_headers(self) -> Dict[str, str]:
        headers = {"User-Agent": "Furokuya/2.0 (Linux; SteamDeck; github.com/xjmac/Furokuya)"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _get(self, url: str, headers: Optional[Dict[str, str]] = None, timeout: int = 5):
        return self._session.get(url, headers=headers, timeout=timeout)

    def download_image_bytes(self, url: str, timeout: int = 12) -> Optional[bytes]:
        """Downloads raw image bytes from a URL using connection pool."""
        if not url:
            return None
        return pictures.download(self._get, url, timeout).data

    def _note(self, problem: Problem, detail: str) -> None:
        self._calls.problem = problem
        if problem.kind not in self._logged:  # not again for each game of a scan
            self._logged.add(problem.kind)
            logger.warning("%s (%s)", problem.text, redact_secret(detail, self.api_key))

    def _ask(self, path: str) -> Any:
        """The ``data`` SteamGridDB has at ``path``. None when it has none, or did not answer: see ``last_problem``."""
        self._calls.problem = None
        try:
            resp = self._get(f"{self.API_BASE}{path}", headers=self._get_headers(), timeout=6)
        except Exception as e:
            self._note(UNREACHABLE, f"{type(e).__name__}: {e}")
            return None
        status = resp.status_code
        if status == 404:
            return None
        if status != 200:
            self._note({401: KEY_REFUSED, 403: KEY_REFUSED, 429: TOO_MANY_REQUESTS}.get(status, BROKEN), f"HTTP {status}")
            return None
        try:
            answer = resp.json()
            data = answer.get("data") if answer.get("success") else None
        except Exception as e:
            self._note(BROKEN, f"{type(e).__name__}: {e}")
            return None
        if data is None:
            self._note(BROKEN, "no data in the answer")
            return None
        self._logged.clear()
        return data

    def search_games(self, query: str) -> List[Dict[str, Any]]:
        """Searches SteamGridDB for games matching query string."""
        if not self.has_api_key() or not query.strip():
            return []
        # safe="" so a "/" in a title stays inside the one path segment.
        found = self._ask(f"/search/autocomplete/{quote(query, safe='')}")
        return [game for game in found if isinstance(game, dict)] if isinstance(found, list) else []

    def get_game_by_steam_appid(self, app_id: str) -> Optional[int]:
        """Resolves SteamGridDB game ID from a Steam AppID."""
        if not self.has_api_key() or not app_id:
            return None
        found = self._ask(f"/games/steam/{app_id}")
        return found.get("id") if isinstance(found, dict) else None

    def get_assets(
        self,
        game_id: int,
        asset_type: str,
        nsfw: bool = True,
        animated: bool = True
    ) -> List[Dict[str, Any]]:
        """
        Fetches artwork entries from SteamGridDB for a given game ID and asset type.
        asset_type: 'capsule' (600x900), 'wide' (920x430,460x215), 'hero', 'logo', 'icon'
        nsfw: If True, fetches both safe and NSFW artwork (nsfw=any); otherwise safe only (nsfw=false).
        animated: If True, allows animated artwork (types=static,animated); otherwise static only (types=static).
        """
        if not self.has_api_key() or not game_id:
            return []

        nsfw_param = "any" if nsfw else "false"
        types_param = "static,animated" if animated else "static"

        endpoints = {
            "capsule": f"/grids/game/{game_id}?dimensions=600x900&types={types_param}&nsfw={nsfw_param}&humor=any&epilepsy=any",
            "wide": f"/grids/game/{game_id}?dimensions=920x430,460x215&types={types_param}&nsfw={nsfw_param}&humor=any&epilepsy=any",
            "hero": f"/heroes/game/{game_id}?types={types_param}&nsfw={nsfw_param}&humor=any&epilepsy=any",
            "logo": f"/logos/game/{game_id}?types={types_param}&nsfw={nsfw_param}&humor=any&epilepsy=any",
            "icon": f"/icons/game/{game_id}?types={types_param}&nsfw={nsfw_param}&humor=any&epilepsy=any"
        }

        url = endpoints.get(asset_type)
        if not url:
            return []

        found = self._ask(url)
        results = []
        for item in found if isinstance(found, list) else []:
            if not isinstance(item, dict):
                continue
            author = item.get("author")
            results.append({
                "id": item.get("id"),
                "url": item.get("url"),
                "thumb": item.get("thumb") or item.get("url"),
                "width": item.get("width"),
                "height": item.get("height"),
                "author": (author.get("name") if isinstance(author, dict) else None) or "Community",
                "mime": item.get("mime", "image/jpeg"),
                "types": item.get("types", ""),
                "is_animated": _says_animated(item),
                "source": "SteamGridDB"
            })
        return results

    def get_fallback_assets(
        self,
        app_id: str,
        game_name: str,
        asset_type: str,
        vndb_meta: Optional[Dict[str, Any]] = None,
        cover_manager: Optional[Any] = None,
        nsfw: Optional[bool] = None,
    ) -> List[Dict[str, Any]]:
        """
        Provides fallback visual assets directly from VNDB and Steam CDN
        when SteamGridDB API key is missing or yields no results.

        The VNDB cover lookup uses `cover_manager` when given; otherwise a
        CoverArtManager that shares this client's HTTP session. ``nsfw`` says
        whether it may be explicit; without it, the cover manager decides.
        """
        assets = []
        vndb_meta = vndb_meta or {}
        matched_aid = vndb_meta.get("matched_app_id") or app_id

        # 1. Steam CDN official assets if Steam AppID available
        if matched_aid and str(matched_aid).isdigit() and int(matched_aid) < 2147483647:
            if asset_type in ("wide", "capsule"):
                assets.append({
                    "id": f"steam_header_{matched_aid}",
                    "url": f"https://cdn.akamai.steamstatic.com/steam/apps/{matched_aid}/header.jpg",
                    "thumb": f"https://cdn.akamai.steamstatic.com/steam/apps/{matched_aid}/header.jpg",
                    "width": 460,
                    "height": 215,
                    "author": "Official Steam Store Header",
                    "source": "Steam CDN"
                })
                assets.append({
                    "id": f"steam_library_capsule_{matched_aid}",
                    "url": f"https://cdn.akamai.steamstatic.com/steam/apps/{matched_aid}/library_600x900_2x.jpg",
                    "thumb": f"https://cdn.akamai.steamstatic.com/steam/apps/{matched_aid}/library_600x900_2x.jpg",
                    "width": 600,
                    "height": 900,
                    "author": "Official Steam Library Capsule",
                    "source": "Steam CDN"
                })
            elif asset_type == "hero":
                assets.append({
                    "id": f"steam_hero_{matched_aid}",
                    "url": f"https://cdn.akamai.steamstatic.com/steam/apps/{matched_aid}/library_hero.jpg",
                    "thumb": f"https://cdn.akamai.steamstatic.com/steam/apps/{matched_aid}/library_hero.jpg",
                    "width": 1920,
                    "height": 620,
                    "author": "Official Steam Hero Banner",
                    "source": "Steam CDN"
                })
            elif asset_type == "logo":
                assets.append({
                    "id": f"steam_logo_{matched_aid}",
                    "url": f"https://cdn.akamai.steamstatic.com/steam/apps/{matched_aid}/logo.png",
                    "thumb": f"https://cdn.akamai.steamstatic.com/steam/apps/{matched_aid}/logo.png",
                    "width": 640,
                    "height": 360,
                    "author": "Official Steam Logo Overlay",
                    "source": "Steam CDN"
                })

        # 2. VNDB official cover
        vn_id = vndb_meta.get("vn_id")
        if (asset_type in ("capsule", "wide")) and (vn_id or game_name):
            try:
                cam = cover_manager
                if cam is None:
                    from .cover_art_manager import CoverArtManager
                    cam = CoverArtManager(session=self._session)
                if nsfw is None:  # the setting counts
                    vndb_url = cam.fetch_vndb_cover(vn_id=vn_id, title=game_name)
                else:
                    vndb_url = cam.fetch_vndb_cover(vn_id=vn_id, title=game_name, nsfw=nsfw)
                if vndb_url:
                    assets.append({
                        "id": f"vndb_cover_{vn_id or 'title'}",
                        "url": vndb_url,
                        "thumb": vndb_url,
                        "width": 600,
                        "height": 800,
                        "author": "Official VNDB Cover Art",
                        "source": "VNDB"
                    })
            except Exception as e:
                logger.warning(f"Error fetching VNDB fallback: {e}")

        return assets
