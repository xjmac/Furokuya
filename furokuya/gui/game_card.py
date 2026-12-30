"""
Game card layout, status calculation, and list rows for Furokuya.
"""

import logging
from typing import Any, Dict, cast


from ..backup_manager import BackupManager, BackupStatus
from ..patch_execution import PatchExecutionEngine
from ..types import LibraryGame, LibraryStatusInfo, PatchData, VNInfo
from . import outside_changes
from .mixin_host import MixinHost
from .status import show_backup_mark, status_word
from .views.poster_card import cover_marks

logger = logging.getLogger(__name__)


class GameCardMixin(MixinHost):
    """Provides status calculation and compact list rows."""

    def _compute_status_info(self, app_id: str, game_data: LibraryGame) -> LibraryStatusInfo:
        """Computes installation, patch, backup, and rating status for a game once and caches it."""
        vn_info: VNInfo = game_data.get("vndb") or {}
        patch_info: PatchData | None = self.repo.available_patches.get(app_id)
        install_path = game_data.get("path")
        is_installed = bool(game_data.get("is_installed", True)) and bool(install_path)
        vn_payload = cast(Dict[str, Any], vn_info)
        if is_installed and install_path:
            # Taken first: a change while the status is read is then noticed later.
            self.__dict__.setdefault("_status_stamps", {})[app_id] = outside_changes.game_stamp(install_path)
        no_patch = bool(game_data.get("no_patch_needed"))
        is_patched = no_patch or bool(
            is_installed and install_path and PatchExecutionEngine.get_patch_status(install_path, patch_info, vn_payload)
        )
        backup = BackupStatus(False, False, False)
        if is_installed and install_path:
            backup = BackupManager.backup_status(install_path)
        has_local_patch = app_id in self.repo.available_patches
        has_vndb_18_patch = bool(vn_info.get("has_18plus_en_patch", False))

        cur_name = game_data.get("name", "")
        if not cur_name or cur_name.startswith("Steam App #"):
            steam_title = vn_info.get("steam_title")
            vn_title = vn_info.get("vn_title")
            patch_name = patch_info.get("game_name") if patch_info else None
            if steam_title:
                game_data["name"] = steam_title
            elif vn_title:
                game_data["name"] = vn_title
            elif patch_name:
                game_data["name"] = patch_name

        info: LibraryStatusInfo = {
            "is_installed": is_installed,
            "is_patched": is_patched,
            "no_patch_needed": no_patch,
            "has_backup": backup.exists,
            "has_clean_backup": backup.clean,
            "backup_unreadable": backup.unreadable,
            "has_local_patch": has_local_patch,
            "has_vndb_18_patch": has_vndb_18_patch,
            "is_non_steam": bool(game_data.get("is_non_steam", False)),
            "rating": vn_info.get("rating"),
            "vn_info": vn_info,
            "patch_info": patch_info,
            "search_haystack": self._search_text(app_id, game_data),
        }
        word = status_word(info)
        info["status_word"] = word
        info["status_text"] = word
        info["show_backup_mark"] = show_backup_mark(info)
        return info

    @staticmethod
    def _search_text(app_id: str, game_data: LibraryGame) -> str:
        """Everything the search finds a game by, also the other titles and the aliases of the novel."""
        novel = game_data.get("vndb") or {}
        parts = [
            game_data.get("name"), " ".join(game_data.get("addons") or ()), novel.get("vn_title"), str(app_id), novel.get("vn_id"),
            *(novel.get("other_titles") or ()),
        ]
        return "\n".join(part for part in parts if part).lower()

    def _get_game_status_info(self, app_id: str, game_data: LibraryGame) -> LibraryStatusInfo:
        """Returns pre-computed status info or computes on demand."""
        return game_data.get("status_info") or self._compute_status_info(app_id, game_data)

    def _refresh_banner(self, app_id: str) -> None:
        """Refreshes active banner widgets for a newly downloaded game cover."""
        app_id = str(app_id)
        if app_id in self._banner_widgets:
            for lbl, title, sz in self._banner_widgets[app_id]:
                try:
                    if lbl.winfo_exists():
                        game = self._all_supported_games.get(app_id)
                        info = self._get_game_status_info(app_id, game) if game else LibraryStatusInfo()
                        marks = cover_marks(self._library_layout, info)
                        new_img = self.cover_manager.get_cover_image(app_id, title=title, size=sz, **marks)
                        lbl.configure(image=new_img)
                except Exception:
                    pass
        self._follow_on_stage()  # it may show this game
