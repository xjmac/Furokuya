"""Takes a game out of the library, and puts it back.

Only the window leaves hidden games out: nothing changes for the game, its patch, its backup or Steam.
The helpers take the app as an argument, like the ones in ``outcomes``.
"""

from typing import Any, Optional

from ..types import LibraryGame
from . import jobs
from .theme import COLOR_SUCCESS, COLOR_WARNING


def is_hidden(app: Any, app_id: str) -> bool:
    manager = getattr(app, "config_manager", None)
    return manager is not None and str(app_id) in manager.hidden_games()


def hide(app: Any, app_id: str, game_data: LibraryGame) -> None:
    name = game_data.get("name") or str(app_id)
    _change(app, app_id, name, f"{name} is hidden. You find it under Hidden.")


def show_again(app: Any, app_id: str, game_data: LibraryGame) -> None:
    name = game_data.get("name") or str(app_id)
    _change(app, app_id, None, f"{name} is back in the library.")


def _change(app: Any, app_id: str, title: Optional[str], message: str) -> None:
    """Hide the game under ``title``, or show it again without one. The library follows at the place where it was."""
    saved = app.config_manager.note_hidden_game(str(app_id), title)
    if app._game_page is not None:
        app._close_game_page()
        place = app._library_scroll[0] if app._library_scroll else None
    else:
        place = app.scrollable_games._parent_canvas.yview()[0]
    app._apply_filters_and_render(place=place)
    if not saved:
        message += " That could not be saved and counts until Furokuya closes."
    jobs.library_status(app, message, COLOR_SUCCESS if saved else COLOR_WARNING)
