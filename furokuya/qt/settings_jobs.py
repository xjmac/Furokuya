"""What the page with the settings does: choosing folders, and saving each change."""

from __future__ import annotations

from typing import Any, Dict, Optional

from ..config_manager import GAME_ANSWERS_KEY, GAME_FOLDERS_KEY
from ..utils import user_folder
from .dialogs import notify
from .file_picker import GAMES, PATCHES, Answer, ShareFolder, pick_path
from .mixin_host import MixinHost
from .settings_page import GAMES as GAMES_SECTION
from .settings_page import PATCHES as PATCHES_SECTION
from .share_form import SHARE_KEYS
from .theme import COLOR_ERROR, COLOR_SUCCESS


class SettingsJobs(MixinHost):
    """The part of the window that opens and closes the page, and saves what is changed on it."""

    _settings_save_error: Optional[str]

    # -- the page

    def _open_settings(self, section: str = PATCHES_SECTION) -> None:
        self._pages.open_settings(section)

    def refresh_settings(self, section: str) -> None:
        """What this section shows has changed."""
        page = self._settings_page
        if page is not None:
            page.refresh(section)

    def request_close_settings(self) -> bool:
        """Done, or B. A key that cannot be saved is told first; the next press leaves without it."""
        page = self._settings_page
        if page is None:
            return True
        told = bool(page.key_problem)
        if page.save_key() or (told and page.key_problem):
            self._pages.close_settings()
            return True
        return False

    # -- the folders

    def choose_patch_folder(self, *, at_share: Optional[bool] = None, login: bool = False) -> None:
        """Ask for the folder with the patches, save it and scan.

        It starts in the folder Furokuya uses now. ``login`` begins with the questions for the network share.
        """
        config = self.config_manager.config
        on_share = config.get("mode", "local") == "smb"

        def picked(answer: Answer) -> None:
            if answer is None:
                return
            if isinstance(answer, ShareFolder):
                changes: Dict[str, Any] = {"mode": "smb", **answer.settings}
            else:
                changes = {"mode": "local", "local_path": str(answer)}
            self._save_settings(changes)
            self.refresh_data()
            self.refresh_settings(PATCHES_SECTION)

        pick_path(
            self, PATCHES, picked,
            initial=user_folder(config.get("local_path")),
            share={key: config.get(key, "") for key in SHARE_KEYS},
            at_share=on_share if at_share is None else at_share,
            login=login,
        )

    def set_up_share(self) -> None:
        """The patches are on a network share, so ask for that one."""
        self.choose_patch_folder(at_share=True)

    def add_game_folder(self) -> None:
        """Ask for one more folder with games that are not from Steam."""
        def picked(answer: Answer) -> None:
            folders = self.config_manager.game_folders()
            if answer is not None and str(answer) not in folders:
                self._save_settings({GAME_FOLDERS_KEY: [*folders, str(answer)]})
                self.refresh_settings(GAMES_SECTION)

        pick_path(self, GAMES, picked)

    def remove_game_folder(self, folder: str) -> None:
        """Furokuya no longer looks there. The folder itself and its games stay."""
        self._save_settings({GAME_FOLDERS_KEY: [each for each in self.config_manager.game_folders() if each != folder]})
        self.refresh_settings(GAMES_SECTION)

    def forget_no_games(self) -> None:
        """The folders that were marked as no game show up in the next search."""
        answers = self.config_manager.game_answers()
        kept = {folder: answer for folder, answer in answers.items() if not answer.get("no_game")}
        self._save_settings({GAME_ANSWERS_KEY: kept})
        self.refresh_settings(GAMES_SECTION)

    # -- saving

    def _save_settings(self, changes: Dict[str, Any]) -> bool:
        """Save what was just changed. When that fails it is told, and the new values count until Furokuya closes.

        Only the changes: another Furokuya process may have saved the rest since.
        """
        failed_before, self._settings_save_error = self._settings_save_error, None
        if self.config_manager.update_and_save(changes, user_confirmed=True):
            if failed_before:
                self.lbl_status.configure(text="Settings saved.", text_color=COLOR_SUCCESS)
            return True
        # Kept so that a scan does not overwrite it.
        self._settings_save_error = (
            "Settings could not be saved. They are used until Furokuya closes. "
            "See ~/.local/share/furokuya/furokuya.log for the reason."
        )
        self.lbl_status.configure(text=self._settings_save_error, text_color=COLOR_ERROR)
        notify(self, "Settings", self._settings_save_error, level="error")
        return False
