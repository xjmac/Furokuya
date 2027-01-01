"""What Furokuya knows about how a game runs. It only reads, and never on the window's thread."""

from __future__ import annotations

from pathlib import Path
from typing import Any, NamedTuple, Optional, cast

from .. import game_starter, steam_compat, steam_guard, video_files
from ..exceptions import ProtonExecutionError
from ..game_engine import engine_in
from ..game_fixes import Try, on_trial, tries
from ..patch_execution import PatchExecutionEngine
from ..proton_builds import ProtonUse, shown_name, used_by
from ..steam_compat import Place
from ..types import GameData, LibraryGame

class Running(NamedTuple):
    """How the game runs, as far as that is known."""

    engine: str = ""  # the one its files show
    proton: Optional[ProtonUse] = None
    waiting: Optional[str] = None  # the Proton it gets once Steam is closed
    ours: bool = False  # Furokuya chose the Proton version
    fixes: int = 0  # how many changes of Furokuya are on
    trial: Optional[Try] = None  # a fix the user has not judged yet


def place_of(app: Any, app_id: str, game_data: LibraryGame) -> Optional[Place]:
    """Where Steam keeps what belongs to the Proton of this game. None when that is not known."""
    scanner = getattr(app, "steam_scanner", None)
    steam_root = scanner.get_steam_root() if scanner is not None else None
    if steam_root is None:
        return None
    try:
        library, steam_id = PatchExecutionEngine._proton_location(cast(GameData, game_data), app_id, steam_root)
    except ProtonExecutionError:
        return None
    return Place(Path(steam_root), steam_id, library, library / "steamapps" / "compatdata" / steam_id)


def _waiting(place: Place) -> Optional[str]:
    try:
        return steam_guard.pending_proton(place.app_id)
    except OSError:
        return None


def read(app: Any, app_id: str, game_data: LibraryGame, engine_known: bool) -> Running:
    """``engine_known``: VNDB names the engine of this release, so the files are not looked at."""
    engine = "" if engine_known else engine_in(game_data.get("path"))
    place = place_of(app, app_id, game_data)
    if place is None:
        return Running(engine)
    waiting = _waiting(place)
    setting = steam_compat.setting(place.steam_root, place.app_id)
    on = game_starter.turned_on(place.app_id)
    fixes = (
        (setting.undo is not None or waiting is not None)
        + sum(name in on for name in game_starter.SETS)
        + bool(video_files.status(place.compatdata).ours)
    )
    return Running(
        engine, used_by(setting.tool, place.compatdata), None if waiting is None else shown_name(waiting),
        setting.undo is not None, fixes, on_trial(tries(place.app_id)),
    )
