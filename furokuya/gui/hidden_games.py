"""Takes a game out of the library, and puts it back.

Only the window leaves hidden games out: nothing changes for the game, its patch, its backup or Steam.
The helpers take the app as an argument, like the ones in ``outcomes``.
"""

from typing import Any, Dict, Optional, Tuple

from ..types import LibraryGame
from . import jobs
from .theme import COLOR_SUCCESS, COLOR_WARNING


def is_hidden(app: Any, app_id: str) -> bool:
    manager = getattr(app, "config_manager", None)
    return manager is not None and str(app_id) in manager.hidden_games()


def hide(app: Any, app_id: str, game_data: LibraryGame) -> None:
    title, games = _on_cover(app, app_id, game_data)
    _change(app, dict(games), f"{title} is hidden. You find it under Hidden.")


def show_again(app: Any, app_id: str, game_data: LibraryGame) -> None:
    title, games = _on_cover(app, app_id, game_data)
    _change(app, dict.fromkeys(games), f"{title} is back in the library.")


def _on_cover(app: Any, app_id: str, game_data: LibraryGame) -> Tuple[str, Dict[str, str]]:
    """The title on the cover of this game, and the names of all games that share it. They go and come back together."""
    novel = app.novel_of(app_id)
    if novel is None:
        name = game_data.get("name") or str(app_id)
        return name, {str(app_id): name}
    games = app._all_supported_games
    return novel.title, {part: games[part].get("name") or part for part, _name in novel.parts}


def _change(app: Any, titles: Dict[str, Optional[str]], message: str) -> None:
    """Hide each game under its title, or show it again without one. The library follows at the place where it was."""
    saved = all([app.config_manager.note_hidden_game(app_id, title) for app_id, title in titles.items()])
    if app._game_page is not None:
        app._close_game_page()
        place = app._library_scroll[0] if app._library_scroll else None
    else:
        place = app.scrollable_games._parent_canvas.yview()[0]
    app._apply_filters_and_render(place=place)
    if not saved:
        message += " That could not be saved and counts until Furokuya closes."
    jobs.library_status(app, message, COLOR_SUCCESS if saved else COLOR_WARNING)
