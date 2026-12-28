"""
What the settings page does: choosing the patch folder, saving each change, and LunaTranslator.
"""

import logging
from typing import Any, Dict, Optional

from ..config_manager import GAME_ANSWERS_KEY, GAME_FOLDERS_KEY
from ..utils import user_folder
from . import dialogs
from .action_state import game_action_blocked
from .file_picker import GAMES, PATCHES, Answer, ShareFolder, pick_path
from .mixin_host import MixinHost
from .picker_parts import SHARE_KEYS
from .settings_page import GAMES as GAMES_SECTION
from .settings_page import LUNA, SettingsPage
from .settings_page import PATCHES as PATCHES_SECTION
from .theme import COLOR_ERROR, COLOR_SUCCESS

logger = logging.getLogger(__name__)


class SettingsTabMixin(MixinHost):
    """Opens and closes the settings page, and saves what is changed on it."""

    # -- the patch folder

    def _choose_patch_folder(self, *, at_share: Optional[bool] = None, login: bool = False) -> None:
        """Ask for the folder with the patches, save it and scan.

        It starts in the folder Furokuya uses now. ``login`` begins with the questions for the network share.
        """
        config = self.config_manager.config
        on_share = config.get("mode", "local") == "smb"

        def _picked(answer: Answer) -> None:
            if answer is None:
                return
            if isinstance(answer, ShareFolder):
                changes: Dict[str, Any] = {"mode": "smb", **answer.settings}
            else:
                changes = {"mode": "local", "local_path": str(answer)}
            self._save_settings(changes)
            self.refresh_data()
            self._refresh_settings(PATCHES_SECTION)

        pick_path(
            self,
            PATCHES,
            _picked,
            initial=user_folder(config.get("local_path")),
            share={key: config.get(key, "") for key in SHARE_KEYS},
            at_share=on_share if at_share is None else at_share,
            login=login,
        )

    def _set_up_share(self) -> None:
        """The patches are on a network share, so ask for that one."""
        self._choose_patch_folder(at_share=True)

    def _add_game_folder(self) -> None:
        """Ask for one more folder with games that are not from Steam."""
        def _picked(answer: Answer) -> None:
            folders = self.config_manager.game_folders()
            if answer is not None and str(answer) not in folders:
                self._save_settings({GAME_FOLDERS_KEY: [*folders, str(answer)]})
                self._refresh_settings(GAMES_SECTION)

        pick_path(self, GAMES, _picked)

    def _remove_game_folder(self, folder: str) -> None:
        """Furokuya no longer looks there. The folder itself and its games stay."""
        self._save_settings({GAME_FOLDERS_KEY: [each for each in self.config_manager.game_folders() if each != folder]})
        self._refresh_settings(GAMES_SECTION)

    def _forget_no_games(self) -> None:
        """The folders that were marked as no game show up in the next search."""
        answers = self.config_manager.game_answers()
        kept = {folder: answer for folder, answer in answers.items() if not answer.get("no_game")}
        self._save_settings({GAME_ANSWERS_KEY: kept})
        self._refresh_settings(GAMES_SECTION)

    # -- the page

    def _open_settings(self, section: str = PATCHES_SECTION) -> None:
        if self._settings_page is None:
            self._art_settings_changed = False
            self._settings_page = SettingsPage(self, section)
        else:
            self._settings_page.open_section(section)
        self._focused_zone = "SETTINGS"
        self._sync_layout()
        self._apply_focus_visuals()

    def _refresh_settings(self, section: str) -> None:
        """What this section shows has changed."""
        page = self._settings_page
        if page is not None:
            page.refresh(section)

    def _refresh_luna_settings(self) -> None:
        self._refresh_settings(LUNA)

    def _request_close_settings(self) -> None:
        """Done, or B. A key that cannot be saved is told first; the next press leaves without it."""
        page = self._settings_page
        if page is None:
            return
        told = page.key_problem
        if page.save_key() or (told and page.key_problem):
            self._close_settings()

    def _leave_settings_page(self) -> None:
        """Take the page away. What was changed about the pictures counts for the library now."""
        page, self._settings_page = self._settings_page, None
        if page is None:
            return
        page.destroy()
        if self._art_settings_changed:
            self._art_settings_changed = False
            self.refresh_data()

    def _close_settings(self) -> None:
        self._leave_settings_page()
        self._focused_zone = "DETAIL" if self._game_page is not None else "LIBRARY"
        self._sync_layout()
        self._apply_focus_visuals()

    # -- saving

    def _save_settings(self, changes: Dict[str, Any]) -> bool:
        """Save what was just changed. When that fails it is told, and the new values count until Furokuya closes.

        Only the changes: another Furokuya process may have saved the rest since. All keys change together under
        the config lock, so a scan on a worker never sees half of them. The user's own change may also replace
        a settings file that failed to load.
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
        dialogs.notify(self, "Settings", self._settings_save_error, level="error")
        return False

    # -- LunaTranslator

    def _remember_protontricks(self) -> None:
        """At the start: the luna-launch wrapper, which Steam starts with its own PATH, uses what is found now."""
        from ..luna import luna_is_installed, remember_protontricks_command

        if luna_is_installed():
            remember_protontricks_command()

    def _luna_busy(self) -> bool:
        return game_action_blocked(self)

    def _luna_install_clicked(self):
        if self._luna_busy():
            return
        self.run_luna_install()

    def _luna_update_clicked(self):
        if self._luna_busy():
            return
        self.run_luna_update()

    def _luna_remove_clicked(self):
        """Ask (in-window, pad-driven) before removing LunaTranslator.

        Two questions: remove at all, then keep or delete its settings. B or
        Cancel on either one stops the removal. When only its settings are left,
        there is one question, about those.
        """
        from ..luna import has_kept_settings

        if self._luna_busy():
            return
        if has_kept_settings():
            dialogs.confirm(
                self,
                "Delete LunaTranslator settings?",
                "LunaTranslator was removed, but its settings were kept: its userconfig and cache folders, with "
                "the translation history, downloaded models and dictionaries, and logins.\n\n"
                "Delete all of that, the translation history too? This cannot be undone.",
                lambda confirmed: self.run_luna_delete_settings() if confirmed else None,
                yes_text="Delete settings",
                danger=True,
            )
            return

        def _settings_answer(choice: Any) -> None:
            if choice is None:
                return
            self.run_luna_remove(wipe_userconfig=choice == "delete")

        def _remove_answer(confirmed: bool) -> None:
            if not confirmed:
                return
            dialogs.choose(
                self,
                "Delete LunaTranslator settings?",
                "Keep LunaTranslator's settings and history for a later reinstall, or delete them too. "
                "They are its userconfig and cache folders: its settings, the translation history, downloaded "
                "models and dictionaries, and logins.\n\n"
                "\"Delete settings\" also deletes the translation history. Deleting cannot be undone.",
                [("Keep settings", "keep"), ("Delete settings", "delete"), ("Cancel", None)],
                _settings_answer,
                danger_values=("delete",),
            )

        dialogs.confirm(
            self,
            "Remove LunaTranslator?",
            "Delete the Furokuya-managed LunaTranslator install? This does not uninstall Furokuya.\n\n"
            "Furokuya also removes its LunaTranslator wrapper from your Steam launch options "
            "(other launch-option text stays, and each Steam file is copied first). "
            "A small stub stays behind so games keep launching even if Steam restores an old option.\n\n"
            "Steam must be closed to change launch options. If it is running, Furokuya asks to exit it "
            "first (in Game Mode the change waits until Steam is closed).",
            _remove_answer,
            yes_text="Remove",
            danger=True,
        )
