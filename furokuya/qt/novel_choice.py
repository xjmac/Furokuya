"""Says which visual novel a game is that is not from Steam, on the page of that game. Steam is not touched."""

from typing import Any

from ..novel_search import Novel
from ..types import LibraryGame
from .novel_page import NovelPage
from .theme import COLOR_SUCCESS, COLOR_WARNING


def change(app: Any, app_id: str, game_data: LibraryGame) -> None:
    """Search VNDB for it. The choice counts before anything Furokuya finds out by the title of the game."""
    NovelPage(app, str(game_data.get("name") or ""), lambda novel: _chosen(app, app_id, game_data, novel))


def _chosen(app: Any, app_id: str, game_data: LibraryGame, novel: Novel) -> None:
    shortcut_id = int(game_data.get("shortcut_app_id") or app_id)
    message = f"{game_data.get('name') or app_id} is {novel.record['vn_title']} now. Pictures it already has stay."
    if not app.config_manager.note_chosen_novel(shortcut_id, novel.record):
        app.lbl_status.configure(text="The choice could not be saved, so nothing was changed.", text_color=COLOR_WARNING)
        return
    # Shown at once. The scan after it looks for a cover and sorts the library again.
    game = app._all_supported_games.get(app_id, game_data)
    game["vndb"] = app.vndb_scanner.record_of(novel.record)
    game["status_info"] = app.library.compute_status(app_id, game)
    if app._selected_app_id == app_id:
        app._selected_game, app._selected_status = game, game["status_info"]
        app._remount_game_page()
    app.lbl_status.configure(text=message, text_color=COLOR_SUCCESS)
    app._pending_success_message = (message, COLOR_SUCCESS)  # the scan shows it again when it is done
    app.refresh_data()
