"""The pictures Steam shows for a game: looking for them, and putting one in place. All of this runs beside the window."""

from __future__ import annotations

import functools
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, NamedTuple, Optional, Tuple

from PIL import Image, ImageSequence

from .. import steam_guard, steam_live
from ..cover_art_manager import DOWNLOAD_POOL_SIZE
from ..pictures import open_picture
from ..steamgriddb_client import Problem, find_game, is_video
from .column_page import Work
from .look import letter_cover
from .provider import as_qimage

logger = logging.getLogger(__name__)

IMAGE_PATTERNS = ("*.png", "*.jpg", "*.jpeg", "*.webp", "*.bmp")
MAX_PICTURES = 60
MAX_ANIMATION_FRAMES = 120  # decoded for the picture that has the focus
BIGGER = 1.4  # a window between two numbers of columns shows the pictures up to this much larger
_SOURCES = {"Steam CDN": "Steam"}


class Kind(NamedTuple):
    """One of the pictures Steam has for a game."""

    key: str
    icon: str
    name: str
    what: str
    shape: Tuple[int, int]
    width: int  # of its small pictures, about

    @property
    def size(self) -> Tuple[int, int]:
        return self.width, round(self.width * self.shape[1] / self.shape[0])


KINDS = (
    Kind("capsule", "cover", "Cover", "cover", (2, 3), 145),
    Kind("wide", "wide", "Wide cover", "wide cover", (92, 43), 250),
    Kind("hero", "banner", "Banner", "banner", (96, 31), 380),
    Kind("logo", "logo", "Logo", "logo", (16, 9), 200),
    Kind("icon", "square", "Icon", "icon", (1, 1), 100),
)


def source_of(asset: Mapping[str, Any]) -> str:
    source = str(asset.get("source") or "SteamGridDB")
    return _SOURCES.get(source, source)


# ------------------------------------------------------------ the search


@dataclass(frozen=True)
class Search:
    """What a search needs to know."""

    client: Any
    covers: Any
    app_id: str
    name: str
    vndb: Optional[Mapping[str, Any]]
    kind: Kind
    nsfw: bool
    animated: bool
    size: Tuple[int, int]  # of the small pictures, in pixels

    def run(self, work: Work) -> None:
        """Puts ``("picture", (asset, picture))`` for each into the results, and then ``("end", problem or None)``."""
        problem = None
        try:
            assets, problem = self._assets(work)
            with ThreadPoolExecutor(max_workers=DOWNLOAD_POOL_SIZE) as pool:
                # In the order of the list, each as soon as it and the ones before it are there.
                for asset, picture in zip(assets, pool.map(functools.partial(self._small, work), assets)):
                    if picture is not None and not work.stop.is_set():
                        work.results.put(("picture", (asset, picture)))
        except Exception:
            logger.warning("The search for pictures failed", exc_info=True)
        work.results.put(("end", problem))

    def _assets(self, work: Work) -> Tuple[List[Dict[str, Any]], Optional[Problem]]:
        client, problem, more = self.client, None, []
        if client.has_api_key():
            game, others = find_game(client, self.app_id, self.name)
            if not game and others:
                game = others[0].get("id")  # the user sees what it is before choosing it
            if game and not work.stop.is_set():
                more = client.get_assets(game, self.kind.key, nsfw=self.nsfw, animated=self.animated)
            problem = client.last_problem
        if work.stop.is_set():
            return [], problem
        official = client.get_fallback_assets(
            app_id=self.app_id, game_name=self.name, asset_type=self.kind.key, vndb_meta=self.vndb,
            cover_manager=self.covers, nsfw=self.nsfw,
        )
        return [*official, *more][:MAX_PICTURES], problem if isinstance(problem, Problem) else None

    def _small(self, work: Work, asset: Dict[str, Any]) -> Optional[Image.Image]:
        """From the small picture only, never from all of a moving one."""
        if work.stop.is_set():
            return None
        url = asset.get("thumb") or asset.get("url")
        try:
            if is_video(url):
                # The picture itself may be large. It is loaded when the card gets the focus.
                return letter_cover(self.name, self.size)
            data = self.client.download_image_bytes(url, timeout=7)
            if not data:
                return None
            picture = open_picture(data)
            asset["is_animated"] = bool(asset.get("is_animated") or getattr(picture, "is_animated", False))
            return _fitted(picture, self.size)
        except Exception as exc:
            logger.warning("Could not load the small picture %s: %s", url, exc)
            return None


def _fitted(picture: Image.Image, size: Tuple[int, int]) -> Image.Image:
    small = picture.convert("RGBA" if picture.mode in ("RGBA", "LA", "PA", "P") else "RGB")
    small.thumbnail(size, Image.Resampling.BICUBIC)
    return small


def load_frames(client: Any, url: str, size: Tuple[int, int], work: Work) -> None:
    """All of a moving picture: one result with ``(frame, milliseconds)`` for each, as Qt draws them."""
    frames: List[Tuple[Any, int]] = []
    try:
        data = client.download_image_bytes(url, timeout=7)
        for frame in ImageSequence.Iterator(open_picture(data)) if data else ():
            if len(frames) >= MAX_ANIMATION_FRAMES or work.stop.is_set():
                break
            frames.append((as_qimage(_fitted(frame, size)), max(int(frame.info.get("duration", 100)), 30)))
    except Exception as exc:
        logger.warning("Could not load the moving picture %s: %s", url, exc)
    work.results.put(frames if len(frames) > 1 else [])


# ------------------------------------------------------------ one picture after the other


class Picks:
    """Pictures the user chose, applied one after the other.

    A new choice for a slot (one game's cover, banner, …) replaces the one that still
    waits for the same slot, so the last choice is the one that stays. The queue
    belongs to the main window: a pick made in a browser that was closed since counts too.
    """

    def __init__(self) -> None:
        self._running = False
        self._waiting: Dict[Tuple[str, str], Tuple[Callable[[], None], Callable[[], None]]] = {}

    @staticmethod
    def of(app: Any) -> "Picks":
        picks = getattr(app, "_picture_picks", None)
        if picks is None:
            picks = app._picture_picks = Picks()
        return picks

    def add(self, slot: Tuple[str, str], start: Callable[[], None], replaced: Callable[[], None]) -> bool:
        """Run ``start`` now, or when the others are done. Returns whether it runs now. Main thread, like all of this.

        ``start`` ends in a call of ``finished``. ``replaced`` is called instead when a later pick took its place.
        """
        if self._running:
            older = self._waiting.pop(slot, None)
            self._waiting[slot] = (start, replaced)
            if older is not None:
                older[1]()
            return False
        self._running = True
        start()
        return True

    def finished(self) -> None:
        if not self._waiting:
            self._running = False
            return
        start, _replaced = self._waiting.pop(next(iter(self._waiting)))
        start()


# ------------------------------------------------------------ putting one in place


def _where(app: Any, app_id: str, kind: Kind) -> str:
    """For a thread: show the new picture in the Steam that runs, and say where it is now."""
    try:
        grid_dir = app.cover_manager.active_grid_dir()
        if grid_dir is not None and kind.key == "icon":
            return _where_icon(app, app_id)
        if grid_dir is not None and steam_guard.is_steam_running(steam_root=app.non_steam_manager.steam_root):
            if steam_live.show_new_picture(int(app_id), kind.key, grid_dir):
                return "in Steam now."
            return "in place. Steam shows it once it has been restarted."
    except Exception as exc:  # the picture itself is in place
        logger.warning("Could not show the new picture in the running Steam: %s", exc)
    return "in place."


def _where_icon(app: Any, app_id: str) -> str:
    """Steam finds the icon by its path, which stands in its list of games."""
    manager = app.non_steam_manager
    name = str((app._all_supported_games.get(app_id) or {}).get("name") or app_id)
    when = manager.show_icon(int(app_id), name)
    if when == manager.ICON_NOW:
        return "in Steam now."
    if when == manager.ICON_WAITS:
        return "saved. Close Steam once, and the icon is there when you start it again."
    return "in place. Steam shows it the next time it starts."


def from_file(app: Any, app_id: str, kind: Kind, path: Path, finished: Callable[[bool, str, bool, str], None]) -> None:
    """For a thread."""
    reason = f"{path.name} could not be used as the {kind.what}. Choose a PNG, JPEG, WebP or BMP picture."
    worked = error = False
    try:
        worked = app.cover_manager.set_specific_grid_asset(app_id, kind.key, path.read_bytes())
    except Exception as exc:
        logger.error("Could not use a picture from a file: %s", exc, exc_info=True)
        reason, error = f"{path.name} could not be used: {exc}", True
    finished(bool(worked), reason, error, _where(app, app_id, kind) if worked else "")


def download(app: Any, app_id: str, kind: Kind, url: str, finished: Callable[[bool, str, bool, str], None]) -> None:
    """For a thread."""
    reason, error = f"Furokuya could not load or save this {kind.what}.", False
    try:
        worked = app.cover_manager.download_and_set_specific_asset(
            app_id=app_id, asset_type=kind.key, url=url, steamgriddb_client=app.steamgriddb_client
        )
    except Exception as exc:
        logger.error("Could not apply a picture: %s", exc, exc_info=True)
        worked, reason, error = False, str(exc), True
    finished(bool(worked), reason, error, _where(app, app_id, kind) if worked else "")
