"""
Settings sheet: patch folder, network share, and artwork.
"""

import logging
from pathlib import Path
from typing import Any, Callable, Mapping, Optional
import customtkinter as ctk

from ..patch_repository import share_settings
from ..steamgriddb_client import api_key_problem
from ..utils import user_folder
from ..version import APP_NAME, get_version
from . import dialogs
from .action_state import game_action_blocked
from .constants import MODE_LOCAL_DISPLAY, MODE_SMB_DISPLAY
from .links import open_link
from .mixin_host import MixinHost
from .scroll_focus import scroll_into_view
from .theme import (
    COLOR_BORDER_2,
    COLOR_ELEVATION_1,
    COLOR_ELEVATION_2,
    COLOR_ERROR,
    COLOR_PRIMARY,
    COLOR_TEXT_MUTED,
    COLOR_TEXT_PRIMARY,
    COLOR_TEXT_SECONDARY,
    MIN_TOUCH_TARGET,
    PLAIN_BUTTON,
    PRIMARY_BUTTON,
    SELECTED_BUTTON,
)
from .touch import open_keyboard_on_tap

logger = logging.getLogger(__name__)

SGDB_KEY_URL = "https://www.steamgriddb.com/profile/preferences/api"
LUNA_PROJECT_URL = "https://github.com/HIllya51/LunaTranslator"


def show_folder_error(app: Any, text: str) -> None:
    """What is wrong with the patch folder, right below its field."""
    _show_error(getattr(app, "lbl_folder_error", None), text)


def show_share_error(app: Any, text: str) -> None:
    """What is missing for the network share, right above its fields."""
    _show_error(getattr(app, "lbl_share_error", None), text)


def share_error(config: Mapping[str, Any]) -> str:
    """The fields a network share still needs, read the way the scan reads them. "" when none is missing."""
    share = share_settings(config)
    missing = [name for key, name in (("smb_server", "Server"), ("smb_share", "Share")) if not share[key]]
    text = f"Fill in {' and '.join(missing)}. " if missing else ""
    if not share["smb_username"] and not share.get("smb_guest"):
        text += "Fill in Username, or turn on Guest login."
    return text.strip()


def _fill(entry: Any, text: str) -> None:
    """Replace the text of a field. An empty one that stays empty keeps its placeholder."""
    if entry.get() != text:
        entry.delete(0, "end")
        if text:
            entry.insert(0, text)


def _trim(app: Any) -> None:
    """Take the spaces around every field away, except the password: there they may belong to it."""
    entries = [app.entry_local_path, app.entry_sgdb_key]
    entries.extend(entry for key, entry in app.smb_entries.items() if key != "smb_password")
    for entry in entries:
        text = entry.get()
        if text != text.strip():
            _fill(entry, text.strip())


def _show_error(label: Any, text: str) -> None:
    if label is None:
        return
    label.configure(text=text)
    if text:
        label.grid()
    else:
        label.grid_remove()


class SettingsTabMixin(MixinHost):
    """Settings form, storage configuration, and persistence."""

    def _browse_local_path(self, on_done: Optional[Callable[[Optional[Path]], None]] = None):
        """Opens the pad folder picker for the local patch directory.

        It starts in the folder already typed (if it exists). ``on_done`` gets
        the chosen folder, or None when the picker was cancelled.
        """
        initial = user_folder(self.entry_local_path.get())

        def _picked(selected: Optional[Path]) -> None:
            if selected:
                self.entry_local_path.delete(0, "end")
                self.entry_local_path.insert(0, str(selected))
            if on_done is not None:
                on_done(selected)

        dialogs.pick_path(
            self,
            _picked,
            title="Choose the patch folder",
            mode=dialogs.PICK_FOLDER,
            initial=initial,
        )

    def _choose_patch_folder(self):
        """Empty-library action: pick a folder, then save it and scan."""

        def _done(selected: Optional[Path]) -> None:
            if selected and self.entry_local_path.get().strip():
                self.save_settings()

        self._browse_local_path(on_done=_done)

    def _set_up_share(self) -> None:
        """First-run page: the patches are on a network share, so ask for that one."""
        self._open_settings()
        self._set_connection("smb")
        self._apply_focus_visuals()

    def _setup_settings_tab(self):
        """Builds the settings form inside settings_host."""
        host = self.settings_host
        host.configure(fg_color=COLOR_ELEVATION_1)
        host.grid_columnconfigure(0, weight=1)
        host.grid_rowconfigure(1, weight=1)

        bar = ctk.CTkFrame(host, fg_color=COLOR_ELEVATION_1, height=56, corner_radius=0)
        bar.grid(row=0, column=0, sticky="ew")
        bar.grid_columnconfigure(1, weight=1)
        ctk.CTkButton(
            bar,
            text="Back",
            width=72,
            height=MIN_TOUCH_TARGET,
            fg_color="transparent",
            hover_color=COLOR_ELEVATION_2,
            text_color=COLOR_TEXT_PRIMARY,
            command=self._request_close_settings,
        ).grid(row=0, column=0, padx=8, pady=6)
        ctk.CTkLabel(
            bar,
            text="Settings",
            font=ctk.CTkFont(size=20, weight="bold"),
            text_color=COLOR_TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=1, sticky="w")

        body = ctk.CTkScrollableFrame(host, fg_color="transparent")
        body.grid(row=1, column=0, sticky="nsew")
        body.grid_columnconfigure(0, weight=1)
        # Pad focus and the scroll actions move this frame (navigation.py).
        self._settings_body = body

        ctk.CTkLabel(body, text="Connection", text_color=COLOR_TEXT_SECONDARY, font=ctk.CTkFont(size=13), anchor="w").grid(
            row=0, column=0, sticky="w", padx=16, pady=(12, 4)
        )
        chips = ctk.CTkFrame(body, fg_color="transparent")
        chips.grid(row=1, column=0, sticky="w", padx=16)
        curr_mode = self.config_manager.config.get("mode", "local")
        self.var_mode = ctk.StringVar(value="smb" if curr_mode == "smb" else "local")
        self._chip_local = ctk.CTkButton(
            chips,
            text=MODE_LOCAL_DISPLAY,
            height=MIN_TOUCH_TARGET,
            width=100,
            command=lambda: self._set_connection("local"),
        )
        self._chip_local.pack(side="left", padx=(0, 8))
        self._chip_network = ctk.CTkButton(
            chips,
            text=MODE_SMB_DISPLAY,
            height=MIN_TOUCH_TARGET,
            width=120,
            command=lambda: self._set_connection("smb"),
        )
        self._chip_network.pack(side="left")

        self.frame_local = ctk.CTkFrame(body, fg_color="transparent")
        self.frame_local.grid(row=2, column=0, sticky="ew", padx=16, pady=(16, 0))
        self.frame_local.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(self.frame_local, text="Patch folder", font=ctk.CTkFont(size=15, weight="bold"), text_color=COLOR_TEXT_PRIMARY, anchor="w").grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            self.frame_local,
            text="Games are matched against the patches in this folder.",
            font=ctk.CTkFont(size=12),
            text_color=COLOR_TEXT_MUTED,
            anchor="w",
        ).grid(row=1, column=0, sticky="w", pady=(2, 8))
        ctk.CTkLabel(self.frame_local, text="Folder", font=ctk.CTkFont(size=13), text_color=COLOR_TEXT_SECONDARY, anchor="w").grid(row=2, column=0, sticky="w")
        path_row = ctk.CTkFrame(self.frame_local, fg_color="transparent")
        path_row.grid(row=3, column=0, sticky="ew", pady=(4, 0))
        path_row.grid_columnconfigure(0, weight=1)
        self.entry_local_path = ctk.CTkEntry(
            path_row,
            height=MIN_TOUCH_TARGET,
            placeholder_text="/home/deck/Games/Patches",
            fg_color=COLOR_ELEVATION_2,
            border_color=COLOR_BORDER_2,
            text_color=COLOR_TEXT_PRIMARY,
        )
        self.entry_local_path.insert(0, self.config_manager.config.get("local_path", ""))
        self.entry_local_path.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self._btn_browse = ctk.CTkButton(
            path_row,
            text="Browse",
            height=MIN_TOUCH_TARGET,
            width=100,
            fg_color=COLOR_ELEVATION_2,
            hover_color=COLOR_ELEVATION_1,
            border_width=1,
            border_color=COLOR_BORDER_2,
            command=self._browse_local_path,
        )
        self._btn_browse.grid(row=0, column=1)
        self.lbl_folder_error = ctk.CTkLabel(
            self.frame_local, text="", font=ctk.CTkFont(size=13), text_color=COLOR_ERROR,
            anchor="w", justify="left", wraplength=420,
        )
        self.lbl_folder_error.grid(row=4, column=0, sticky="ew", pady=(4, 0))
        self.lbl_folder_error.grid_remove()
        dialogs.wrap_to_parent(self.lbl_folder_error)

        self.frame_smb = ctk.CTkFrame(body, fg_color="transparent")
        self.frame_smb.grid(row=2, column=0, sticky="ew", padx=16, pady=(16, 0))
        self.frame_smb.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(self.frame_smb, text="Network share", font=ctk.CTkFont(size=15, weight="bold"), text_color=COLOR_TEXT_PRIMARY, anchor="w").grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            self.frame_smb,
            text="Read patches from a share on the local network.",
            font=ctk.CTkFont(size=12),
            text_color=COLOR_TEXT_MUTED,
            anchor="w",
        ).grid(row=1, column=0, sticky="w", pady=(2, 8))
        self.lbl_share_error = ctk.CTkLabel(
            self.frame_smb, text="", font=ctk.CTkFont(size=13), text_color=COLOR_ERROR,
            anchor="w", justify="left", wraplength=420,
        )
        self.lbl_share_error.grid(row=2, column=0, sticky="ew")
        self.lbl_share_error.grid_remove()
        dialogs.wrap_to_parent(self.lbl_share_error)
        smb_fields = [
            ("Server", "smb_server", "192.168.1.20"),
            ("Share", "smb_share", "Patches"),
            ("Subfolder", "smb_path", "Optional"),
            ("Username", "smb_username", "Required"),
            ("Password", "smb_password", ""),
        ]
        self.smb_entries = {}
        for idx, (label, key, placeholder) in enumerate(smb_fields):
            ctk.CTkLabel(self.frame_smb, text=label, font=ctk.CTkFont(size=13), text_color=COLOR_TEXT_SECONDARY, anchor="w").grid(
                row=3 + idx * 2, column=0, sticky="w", pady=(6, 0)
            )
            entry = ctk.CTkEntry(
                self.frame_smb,
                height=MIN_TOUCH_TARGET,
                placeholder_text=placeholder,
                show="*" if key == "smb_password" else "",
                fg_color=COLOR_ELEVATION_2,
                border_color=COLOR_BORDER_2,
                text_color=COLOR_TEXT_PRIMARY,
            )
            stored = self.config_manager.config.get(key, "")
            if stored:  # inserting nothing would take the placeholder away
                entry.insert(0, stored)
            entry.grid(row=4 + idx * 2, column=0, sticky="ew", pady=(4, 0))
            self.smb_entries[key] = entry
        self.switch_smb_guest = ctk.CTkSwitch(
            self.frame_smb,
            text="Guest login",
            font=ctk.CTkFont(size=15),
            text_color=COLOR_TEXT_PRIMARY,
        )
        if self.config_manager.config.get("smb_guest"):
            self.switch_smb_guest.select()
        self.switch_smb_guest.grid(row=13, column=0, sticky="w", pady=(12, 0))
        guest_note = ctk.CTkLabel(
            self.frame_smb,
            text=(
                "For a share that needs no account; the username and password are not used. "
                "A guest login is not protected: another device on the network could change the files on their way."
            ),
            font=ctk.CTkFont(size=12),
            text_color=COLOR_TEXT_MUTED,
            anchor="w",
            wraplength=420,
            justify="left",
        )
        guest_note.grid(row=14, column=0, sticky="ew")
        dialogs.wrap_to_parent(guest_note)

        art = ctk.CTkFrame(body, fg_color="transparent")
        art.grid(row=3, column=0, sticky="ew", padx=16, pady=(16, 8))
        art.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(art, text="Artwork", font=ctk.CTkFont(size=15, weight="bold"), text_color=COLOR_TEXT_PRIMARY, anchor="w").grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            art,
            text="Optional covers from SteamGridDB. The library works without a key.",
            font=ctk.CTkFont(size=12),
            text_color=COLOR_TEXT_MUTED,
            anchor="w",
            wraplength=420,
            justify="left",
        ).grid(row=1, column=0, sticky="w", pady=(2, 8))
        ctk.CTkLabel(art, text="API key", font=ctk.CTkFont(size=13), text_color=COLOR_TEXT_SECONDARY, anchor="w").grid(row=2, column=0, sticky="w")
        key_row = ctk.CTkFrame(art, fg_color="transparent")
        key_row.grid(row=3, column=0, sticky="ew", pady=(4, 8))
        key_row.grid_columnconfigure(0, weight=1)
        self.entry_sgdb_key = ctk.CTkEntry(
            key_row,
            height=MIN_TOUCH_TARGET,
            placeholder_text="Paste a key",
            fg_color=COLOR_ELEVATION_2,
            border_color=COLOR_BORDER_2,
            text_color=COLOR_TEXT_PRIMARY,
        )
        self.entry_sgdb_key.insert(0, self.config_manager.config.get("steamgriddb_api_key", ""))
        self.entry_sgdb_key.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self._btn_get_key = ctk.CTkButton(
            key_row,
            text="Get key",
            height=MIN_TOUCH_TARGET,
            width=90,
            fg_color="transparent",
            text_color=COLOR_PRIMARY,
            hover_color=COLOR_ELEVATION_2,
            command=lambda: open_link(self, SGDB_KEY_URL),
        )
        self._btn_get_key.grid(row=0, column=1)

        self.switch_sgdb_nsfw = ctk.CTkSwitch(
            art,
            text="Include adult artwork",
            font=ctk.CTkFont(size=15),
            text_color=COLOR_TEXT_PRIMARY,
        )
        if self.config_manager.config.get("steamgriddb_nsfw", True):
            self.switch_sgdb_nsfw.select()
        else:
            self.switch_sgdb_nsfw.deselect()
        self.switch_sgdb_nsfw.grid(row=4, column=0, sticky="w", pady=(4, 0))
        ctk.CTkLabel(art, text="Community artwork marked as adult.", font=ctk.CTkFont(size=12), text_color=COLOR_TEXT_MUTED, anchor="w").grid(
            row=5, column=0, sticky="w"
        )
        self.switch_sgdb_animated = ctk.CTkSwitch(
            art,
            text="Include animated artwork",
            font=ctk.CTkFont(size=15),
            text_color=COLOR_TEXT_PRIMARY,
        )
        if self.config_manager.config.get("steamgriddb_animated", True):
            self.switch_sgdb_animated.select()
        else:
            self.switch_sgdb_animated.deselect()
        self.switch_sgdb_animated.grid(row=6, column=0, sticky="w", pady=(8, 0))
        ctk.CTkLabel(art, text="Animated banners and icons.", font=ctk.CTkFont(size=12), text_color=COLOR_TEXT_MUTED, anchor="w").grid(
            row=7, column=0, sticky="w", pady=(0, 8)
        )

        luna = ctk.CTkFrame(body, fg_color="transparent")
        luna.grid(row=4, column=0, sticky="ew", padx=16, pady=(8, 16))
        luna.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            luna,
            text="LunaTranslator",
            font=ctk.CTkFont(size=15, weight="bold"),
            text_color=COLOR_TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            luna,
            text=(
                "Optional. VNPM does not bundle LunaTranslator. On request it downloads the official "
                "x64 release from GitHub, checks the size and sha256 digest, and stores it under "
                "~/.local/share/vnpm/lunatranslator/. LunaTranslator is GPLv3 and separate from VNPM."
            ),
            font=ctk.CTkFont(size=12),
            text_color=COLOR_TEXT_MUTED,
            anchor="w",
            wraplength=420,
            justify="left",
        ).grid(row=1, column=0, sticky="w", pady=(2, 8))
        self.lbl_luna_status = ctk.CTkLabel(
            luna,
            text="Not installed.",
            font=ctk.CTkFont(size=13),
            text_color=COLOR_TEXT_SECONDARY,
            anchor="w",
            wraplength=420,
            justify="left",
        )
        self.lbl_luna_status.grid(row=2, column=0, sticky="w", pady=(0, 8))
        luna_btns = ctk.CTkFrame(luna, fg_color="transparent")
        luna_btns.grid(row=3, column=0, sticky="ew")
        self._btn_luna_install = ctk.CTkButton(
            luna_btns,
            text="Install",
            height=MIN_TOUCH_TARGET,
            width=100,
            **PRIMARY_BUTTON,
            command=self._luna_install_clicked,
        )
        self._btn_luna_install.pack(side="left", padx=(0, 8))
        self._btn_luna_update = ctk.CTkButton(
            luna_btns,
            text="Update",
            height=MIN_TOUCH_TARGET,
            width=100,
            fg_color=COLOR_ELEVATION_2,
            hover_color=COLOR_ELEVATION_1,
            border_width=1,
            border_color=COLOR_BORDER_2,
            command=self._luna_update_clicked,
        )
        self._btn_luna_update.pack(side="left", padx=(0, 8))
        self._btn_luna_remove = ctk.CTkButton(
            luna_btns,
            text="Remove",
            height=MIN_TOUCH_TARGET,
            width=100,
            fg_color=COLOR_ELEVATION_2,
            hover_color=COLOR_ELEVATION_1,
            border_width=1,
            border_color=COLOR_BORDER_2,
            command=self._luna_remove_clicked,
        )
        self._btn_luna_remove.pack(side="left")
        self._btn_luna_project = ctk.CTkButton(
            luna,
            text="Official project (GPLv3)",
            height=MIN_TOUCH_TARGET,
            fg_color="transparent",
            text_color=COLOR_PRIMARY,
            hover_color=COLOR_ELEVATION_2,
            command=lambda: open_link(self, LUNA_PROJECT_URL),
        )
        self._btn_luna_project.grid(row=4, column=0, sticky="w", pady=(8, 0))
        ctk.CTkLabel(
            luna,
            text="Launching it in a Proton prefix needs protontricks-launch. VNPM will not install protontricks.",
            font=ctk.CTkFont(size=12),
            text_color=COLOR_TEXT_MUTED,
            anchor="w",
            wraplength=420,
            justify="left",
        ).grid(row=5, column=0, sticky="w", pady=(4, 0))
        self._refresh_luna_settings()
        for entry in (self.entry_local_path, *self.smb_entries.values(), self.entry_sgdb_key):
            open_keyboard_on_tap(entry)

        foot = ctk.CTkFrame(host, fg_color=COLOR_ELEVATION_1, corner_radius=0)
        foot.grid(row=2, column=0, sticky="ew")
        foot.grid_columnconfigure(0, weight=1)
        self.lbl_version = ctk.CTkLabel(
            foot,
            text=f"{APP_NAME} v{get_version()}",
            font=ctk.CTkFont(size=12),
            text_color=COLOR_TEXT_MUTED,
            anchor="w",
        )
        self.lbl_version.grid(row=0, column=0, sticky="w", padx=16, pady=(8, 4))
        self.btn_save = ctk.CTkButton(
            foot,
            text="Save",
            height=48,
            font=ctk.CTkFont(size=15, weight="bold"),
            **PRIMARY_BUTTON,
            command=self.save_settings,
        )
        self.btn_save.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 12))
        self._toggle_settings_fields(self.var_mode.get())
        self._paint_connection_chips()

    def _set_connection(self, mode: str):
        self.var_mode.set("smb" if mode == "smb" else "local")
        self._toggle_settings_fields(self.var_mode.get())
        self._paint_connection_chips()

    def _paint_connection_chips(self):
        smb = self.var_mode.get() in ("smb", MODE_SMB_DISPLAY, "Network")
        self._chip_local.configure(**(PLAIN_BUTTON if smb else SELECTED_BUTTON))
        self._chip_network.configure(**(SELECTED_BUTTON if smb else PLAIN_BUTTON))

    def _toggle_settings_fields(self, mode):
        """Show the folder fields or the share fields."""
        if mode in ("local", MODE_LOCAL_DISPLAY, "Local"):
            self.frame_local.grid()
            self.frame_smb.grid_remove()
        else:
            self.frame_local.grid_remove()
            self.frame_smb.grid()
        if hasattr(self, "_chip_local"):
            self._paint_connection_chips()

    def _settings_targets(self):
        items: list[Any] = [self._chip_local, self._chip_network]
        if self.var_mode.get() in ("local", MODE_LOCAL_DISPLAY, "Local"):
            items.extend([self.entry_local_path, self._btn_browse])
        else:
            items.extend(self.smb_entries[key] for key in ("smb_server", "smb_share", "smb_path", "smb_username", "smb_password"))
            items.append(self.switch_smb_guest)
        items.extend([
            self.entry_sgdb_key,
            self._btn_get_key,
            self.switch_sgdb_nsfw,
            self.switch_sgdb_animated,
            self._btn_luna_install,
            self._btn_luna_update,
            self._btn_luna_remove,
            self._btn_luna_project,
            self.btn_save,
        ])
        return items

    def _settings_rows(self):
        """The rows the pad moves through. Local and Network count as two, though they stand side by side."""
        return [[widget] for widget in self._settings_targets()]

    def _refresh_luna_settings(self):
        """Update the optional LunaTranslator status and button states."""
        from ..luna import has_kept_settings, luna_is_installed, remember_protontricks_command

        installed = luna_is_installed()
        record = self.config_manager.config.get("luna") if hasattr(self, "config_manager") else None
        version = ""
        if isinstance(record, dict):
            version = str(record.get("version") or record.get("tag") or "")
        if installed:
            label = f"Installed{f' ({version})' if version else ''}."
            # Stored for the luna-launch wrapper Steam starts with its own PATH.
            found = remember_protontricks_command()
            if found is None:
                label += (
                    " protontricks-launch was not found (PATH, ~/.local/bin or the Flatpak);"
                    " game launch stays disabled."
                )
            else:
                label += f" Using protontricks-launch from {found[0]}."
            self.lbl_luna_status.configure(text=label)
            self._btn_luna_install.configure(state="disabled")
            self._btn_luna_update.configure(state="normal")
            self._btn_luna_remove.configure(text="Remove", state="normal")
        else:
            extra = " Game launch stays disabled until you install it."
            kept = has_kept_settings()
            if kept:
                extra += " Its settings and the translation history from before are still kept."
            self.lbl_luna_status.configure(text="Not installed." + extra)
            self._btn_luna_install.configure(state="normal")
            self._btn_luna_update.configure(state="disabled")
            self._btn_luna_remove.configure(
                text="Delete settings" if kept else "Remove", state="normal" if kept else "disabled"
            )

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
            "Delete the VNPM-managed LunaTranslator install? This does not uninstall VNPM.\n\n"
            "VNPM also removes its LunaTranslator wrapper from your Steam launch options "
            "(other launch-option text stays, and each Steam file is copied first). "
            "A small stub stays behind so games keep launching even if Steam restores an old option.\n\n"
            "Steam must be closed to change launch options. If it is running, VNPM asks to exit it "
            "first (in Game Mode the change waits until Steam is closed).",
            _remove_answer,
            yes_text="Remove",
            danger=True,
        )

    # -- unsaved edits

    def _settings_form_state(self) -> dict:
        """The form as it would be saved, to compare with the stored config."""
        mode_val = self.var_mode.get()
        state: dict = {
            "mode": "smb" if mode_val in ("smb", MODE_SMB_DISPLAY, "Network") else "local",
            "local_path": self.entry_local_path.get(),
            "smb_guest": bool(self.switch_smb_guest.get()),
            "steamgriddb_api_key": self.entry_sgdb_key.get(),
            "steamgriddb_nsfw": bool(self.switch_sgdb_nsfw.get()),
            "steamgriddb_animated": bool(self.switch_sgdb_animated.get()),
        }
        for key, entry in self.smb_entries.items():
            state[key] = entry.get()
        return state

    def _settings_stored_state(self) -> dict:
        config = self.config_manager.config
        state: dict = {
            "mode": "smb" if config.get("mode", "local") == "smb" else "local",
            "local_path": config.get("local_path", ""),
            "smb_guest": bool(config.get("smb_guest", False)),
            "steamgriddb_api_key": config.get("steamgriddb_api_key", ""),
            "steamgriddb_nsfw": bool(config.get("steamgriddb_nsfw", True)),
            "steamgriddb_animated": bool(config.get("steamgriddb_animated", True)),
        }
        for key in self.smb_entries:
            state[key] = config.get(key, "")
        return state

    def _settings_has_unsaved_edits(self) -> bool:
        """Also after a save that failed: the values are in use, but not on the disk."""
        try:
            return getattr(self, "_settings_not_on_disk", False) or self._settings_form_state() != self._settings_stored_state()
        except Exception:
            logger.debug("Could not compare the settings form with the config", exc_info=True)
            return False

    def _reset_settings_form(self) -> None:
        """Put the stored values back in every field (Discard)."""
        self._settings_not_on_disk = False
        stored = self._settings_stored_state()
        self._set_connection(stored["mode"])
        fields = [(self.entry_local_path, "local_path"), (self.entry_sgdb_key, "steamgriddb_api_key")]
        fields.extend((entry, key) for key, entry in self.smb_entries.items())
        for entry, key in fields:
            _fill(entry, stored[key])
        for switch, key in (
            (self.switch_smb_guest, "smb_guest"),
            (self.switch_sgdb_nsfw, "steamgriddb_nsfw"),
            (self.switch_sgdb_animated, "steamgriddb_animated"),
        ):
            if stored[key]:
                switch.select()
            else:
                switch.deselect()

    def _request_close_settings(self) -> None:
        """Back / B in Settings: close at once, or ask first when there are unsaved edits."""
        existing = getattr(self, "_settings_close_dialog", None)
        if existing is not None and existing.alive():
            return
        if self._settings_has_unsaved_edits():
            self._ask_about_unsaved_settings()
        else:
            self._close_settings()

    def _ask_about_unsaved_settings(
        self, then: Optional[Callable[[], Any]] = None, on_stay: Optional[Callable[[], None]] = None
    ) -> None:
        """Save, discard or keep editing. ``then`` runs when Settings was closed, ``on_stay`` when it stays open."""
        existing = getattr(self, "_settings_close_dialog", None)
        if existing is not None:
            existing.close()  # the same question, asked for another reason

        def _answer(choice: Any) -> None:
            self._settings_close_dialog = None
            if choice == "discard":
                self._reset_settings_form()
            # "keep" (or B): stay in Settings with the edits. The same after a save that did not save everything.
            if choice == "discard" or choice == "save" and self.save_settings():
                self._close_settings()
                if then is not None:
                    then()
            elif on_stay is not None:
                on_stay()

        self._settings_close_dialog = dialogs.choose(
            self,
            "Unsaved settings",
            "You changed settings that are not saved yet.",
            [("Save", "save"), ("Discard", "discard"), ("Keep editing", "keep")],
            _answer,
            cancel_value="keep",
            focus_index=2,
        )

    def save_settings(self) -> bool:
        """Commits GUI inputs to the config manager and refreshes the library.

        False when something in the form was not saved. A dialog says what then.
        """
        _trim(self)
        mode_val = self.var_mode.get()
        mode = "smb" if mode_val in ("smb", MODE_SMB_DISPLAY, "Network") else "local"
        local_path = self.entry_local_path.get()
        folder = user_folder(local_path)
        folder_problem = mode == "local" and folder is not None and not folder.is_dir()
        sgdb_key = self.entry_sgdb_key.get()
        changes: dict = {
            "mode": mode,
            "local_path": local_path,
            "smb_guest": bool(self.switch_smb_guest.get()),
            "steamgriddb_api_key": sgdb_key,
            "steamgriddb_nsfw": bool(self.switch_sgdb_nsfw.get()),
            "steamgriddb_animated": bool(self.switch_sgdb_animated.get()),
        }
        for key, entry in self.smb_entries.items():
            changes[key] = entry.get()
        share_problem = share_error(changes) if mode == "smb" else ""
        key_problem = api_key_problem(sgdb_key)
        if key_problem:
            del changes["steamgriddb_api_key"]  # the one that is stored stays
        else:
            self.steamgriddb_client.set_api_key(sgdb_key)
        # Only what the user changed: another VNPM process may have saved the rest since.
        stored = self.config_manager.config
        changes = {key: value for key, value in changes.items() if key not in stored or stored[key] != value}
        # All keys change together under the config lock, so a scan on a worker
        # never sees half of them. An explicit Settings save may also replace a
        # settings file that failed to load.
        if self.config_manager.update_and_save(changes, user_confirmed=True):
            self._settings_not_on_disk = False
            self._settings_save_error = None
            if key_problem:
                # Kept so the rescan below does not overwrite it.
                self._settings_save_error = f"The API key was not saved. {key_problem}"
                self.lbl_status.configure(text=self._settings_save_error, text_color=COLOR_ERROR)
                dialogs.notify(self, "Settings", self._settings_save_error, level="error")
        else:
            self._settings_not_on_disk = True
            message = (
                "Settings could not be saved. They are used until VNPM closes. "
                "See ~/.local/share/vnpm/vnpm.log for the reason."
            )
            # Kept so the rescan below does not overwrite it.
            self._settings_save_error = message
            self.lbl_status.configure(text=message, text_color=COLOR_ERROR)
            dialogs.notify(self, "Settings", message, level="error")
        self.refresh_data()
        problem = f"The patch folder does not exist: {local_path}" if folder_problem else ""
        show_folder_error(self, problem)
        show_share_error(self, share_problem)
        if share_problem:
            scroll_into_view(self._settings_body, self.lbl_share_error)
            problem = f"The network share is not complete. {share_problem}"
        if problem and not self._settings_save_error:
            # Saved as typed, but say why the scan will find nothing.
            self.lbl_status.configure(text=problem, text_color=COLOR_ERROR)
        return not self._settings_not_on_disk and not key_problem
