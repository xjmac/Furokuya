"""Marks a game that is not from Steam as patched, on the page of that game, and takes the mark away again.

Some shops sell the version that needs no patch, which Furokuya cannot tell. Nothing changes in the game or in Steam.
"""

from typing import Any

from ..types import LibraryGame
from .theme import COLOR_SUCCESS, COLOR_WARNING


def change(app: Any, app_id: str, game_data: LibraryGame, marked: bool) -> None:
    game = app._all_supported_games.get(app_id, game_data)
    if not app.config_manager.note_no_patch_needed(int(game.get("shortcut_app_id") or app_id), marked):
        app.lbl_status.configure(text="The mark could not be saved, so nothing was changed.", text_color=COLOR_WARNING)
        return
    name = game.get("name") or app_id
    message = f"{name} is marked as patched." if marked else f"{name} is not marked as patched any more."
    # Shown at once. The library follows when the status was read again.
    game["no_patch_needed"] = marked
    game["status_info"] = app.library.compute_status(app_id, game)
    if app._selected_app_id == app_id:
        app._selected_game, app._selected_status = game, game["status_info"]
        app._remount_game_page()
    app.lbl_status.configure(text=message, text_color=COLOR_SUCCESS)
    app._pending_success_message = (message, COLOR_SUCCESS)
    app._action_app_id = app_id
    app._refresh_after_action()
