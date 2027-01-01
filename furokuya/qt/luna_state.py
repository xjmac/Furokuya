"""Whether LunaTranslator can start with a game, and whether Steam starts it so. Read on a worker only."""

from __future__ import annotations

import logging
from typing import Any, NamedTuple, Tuple

from ..types import LibraryGame

logger = logging.getLogger(__name__)

CHECKING = "Checking…"
UNREADABLE = "Steam's options can't be read"


class LunaState(NamedTuple):
    can_launch: bool = False
    option_on: bool = False
    can_switch: bool = False  # without Luna the switch can only turn a leftover option off
    says: str = CHECKING  # the small line below the switch


def read(app: Any, app_id: str, game_data: LibraryGame) -> LunaState:
    try:
        from ..luna import remember_protontricks_command

        # Stored for the luna-launch wrapper Steam starts with its own PATH.
        remember_protontricks_command()
    except Exception:
        logger.debug("Could not store the protontricks-launch command", exc_info=True)
    option_on, unreadable = _option(app, app_id, game_data)
    return LunaState(
        _can_launch(app_id, game_data), option_on, app_id.isdigit() and (option_on or _installed()),
        _says(app_id, game_data, unreadable),
    )


def _can_launch(app_id: str, game_data: LibraryGame) -> bool:
    try:
        from ..luna import can_launch_with_luna

        return bool(can_launch_with_luna(app_id, game_data))
    except Exception:
        return False


def _installed() -> bool:
    try:
        from ..luna import luna_is_installed

        return bool(luna_is_installed())
    except Exception:
        return False


def _option(app: Any, app_id: str, game_data: LibraryGame) -> Tuple[bool, bool]:
    """(the wrapper is in the launch options, they could not be read)."""
    if not app_id.isdigit():
        return False, False
    try:
        from ..luna import luna_wrapper_path
        from ..steam_launch_options import read_luna_launch_option

        # Read the real option even without Luna installed, so a leftover wrapper shows as On.
        enabled = read_luna_launch_option(
            app_id, wrapper_path=luna_wrapper_path(), is_non_steam=bool(game_data.get("is_non_steam")),
            steam_root=app.steam_scanner.get_steam_root(),
        )
        return bool(enabled), False
    except Exception as exc:
        logger.warning("Could not read the Steam launch options for %s: %s", app_id, exc, exc_info=True)
        return False, True


def _says(app_id: str, game_data: LibraryGame, unreadable: bool) -> str:
    text = UNREADABLE if unreadable else ""
    try:
        from .. import steam_guard

        pending = steam_guard.pending_for_app(app_id, old_app_id=str(game_data.get("old_app_id") or ""))
    except Exception:
        return text
    if not pending:
        return text
    return f"{'On' if pending[-1].get('enabled') else 'Off'} once Steam is closed"
