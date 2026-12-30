"""The page with the settings. It fills the window, and every change on it is saved at once."""

import functools
from pathlib import Path
from typing import Any, Callable, List, Optional, Sequence, Tuple

import customtkinter as ctk

from .. import backup_choice, origin, places, steam_connection, titles
from ..patch_repository import share_settings
from ..scan_status import COMPLETE, PARTIAL, ScanStatus
from ..steamgriddb_client import api_key_problem
from ..types import BACKUP_FULL, BACKUP_LIGHT, BACKUP_NONE
from ..utils import user_folder
from ..version import get_version
from . import connection_question
from .column_page import ITEMS, ColumnPage, Item
from .look import text_width
from .links import open_link
from .page_parts import OUTLINE, StripButton
from .parts import Hint
from .picker_parts import RING_SPACE, Field, PageButton, Row, ToggleRow, share_error
from .scroll_focus import FittedScrollFrame
from .theme import COLOR_CANVAS, COLOR_ERROR, COLOR_TEXT_PRIMARY, COLOR_TEXT_SECONDARY, STRIP_PATCHED
from .touch import open_keyboard_on_tap

SGDB_KEY_URL = "https://www.steamgriddb.com/profile/preferences/api"
LUNA_PROJECT_URL = "https://github.com/HIllya51/LunaTranslator"

PATCHES, GAMES, LIBRARY, BACKUPS, ARTWORK, STEAM, LUNA, UPDATES, ADVANCED = (
    "patches", "games", "library", "backups", "artwork", "steam", "luna", "updates", "advanced"
)
_SECTIONS = (
    (PATCHES, "archive", "Patches"), (GAMES, "folder", "Game folders"), (LIBRARY, "grid", "Library"), (BACKUPS, "copy", "Backups"),
    (ARTWORK, "picture", "Artwork"), (STEAM, "play", "Steam"), (LUNA, "chat", "LunaTranslator"),
    (UPDATES, "download", "Updates"), (ADVANCED, "sliders", "Advanced"),
)
_LINE = 660  # wider lines are hard to read


class SettingsPage(ColumnPage):
    """Stands in ``settings_host`` of the main window, so the notices and the bar at the bottom stay in sight."""

    changes = "Change section"

    def __init__(self, app: Any, section: str = PATCHES):
        self.frame = ctk.CTkFrame(app.settings_host, fg_color=COLOR_CANVAS, corner_radius=0)
        self.frame.pack(fill="both", expand=True)
        self.section = section
        self.entry_key: Any = None
        self.lbl_problem: Any = None
        self.key_problem = ""
        self._typed_key: Optional[str] = None  # that could not be saved, or not yet
        self._start_page(app, self.frame)
        self._build()
        self.open_section(section)

    def alive(self) -> bool:
        return bool(self.frame.winfo_exists())

    def destroy(self) -> None:
        self._forget_all()
        self.frame.destroy()

    # -- the parts of the page

    def _build(self) -> None:
        self._keep_key()
        self.entry_key = None
        self._lay_out()
        self._show_strip(
            STRIP_PATCHED, "Settings", ("Every change is saved at once.", f"Furokuya {get_version()}"),
            StripButton("done", "Done", self.go_back, OUTLINE),
        )
        self._list_sections()

    def _list_sections(self) -> None:
        self._fill_column(
            [(symbol, name, functools.partial(self.open_section, section)) for section, symbol, name in _SECTIONS],
            self._chosen(),
        )

    def _chosen(self) -> int:
        return [section for section, _symbol, _name in _SECTIONS].index(self.section)

    def open_section(self, section: str) -> None:
        if self.section == ARTWORK != section:
            self.save_key()
        self.section = section
        if section == UPDATES:
            self.app.updates.seen()
        if section == STEAM:
            self.app.steam_connection.check()
        if section == ADVANCED:
            self.app.vndb_list.seen()
        self._list_sections()
        self._draw()
        self._focus(ITEMS)

    def refresh(self, section: str) -> None:
        """Something in this section has changed. The focus stays where it is."""
        if self.section != section:
            return
        zone, before = self.zone, self.focused()
        self._draw()
        index = next((at for at, item in enumerate(self.items) if before and item.name == before.name), None)
        self._focus(zone, index if zone == ITEMS else self.focus_index)

    def _draw(self) -> None:
        self._keep_key()
        self.entry_key = None
        for child in self._side.winfo_children():
            child.destroy()
        self.items, self._item_rows = [], []
        self.list = FittedScrollFrame(self._side)
        self.list.grid(row=0, column=0, rowspan=2, sticky="nsew")
        {
            PATCHES: self._draw_patches, GAMES: self._draw_games, LIBRARY: self._draw_library, BACKUPS: self._draw_backups,
            ARTWORK: self._draw_artwork, STEAM: self._draw_steam, LUNA: self._draw_luna, UPDATES: self._draw_updates,
            ADVANCED: self._draw_advanced,
        }[self.section]()
        self._stretch()

    def _rows(self) -> List[Sequence[Any]]:
        return self._item_rows

    def _heading(self, text: str) -> None:
        sized = self.layout.sized
        ctk.CTkLabel(self.list, text=text, font=ctk.CTkFont(size=sized(24, 20), weight="bold"), height=sized(50, 46)).pack(
            anchor="w", padx=RING_SPACE, pady=(RING_SPACE, sized(8, 0))
        )

    def _text(self, text: str, color: str = COLOR_TEXT_SECONDARY, above: int = 0) -> Any:
        label = ctk.CTkLabel(
            self.list, text=text, font=ctk.CTkFont(size=self.layout.sized(16, 15)), text_color=color, justify="left",
            wraplength=min(self.width, _LINE),
        )
        label.pack(anchor="w", padx=RING_SPACE, pady=(above or self.layout.sized(14, 8), 0))
        return label

    def _card(self, symbol: str, name: str, below: str, note: str = "") -> None:
        sized = self.layout.sized
        self.card = Row(
            self.list, symbol, name, width=self.width, height=sized(86, 74), size=sized(21, 19), below=below, note=note
        )
        self.card.pack(anchor="w")

    def _buttons(self, *buttons: Any, main: bool = True) -> None:
        """A row of ``(text, press)``. The first one is the main one, unless the page has another."""
        sized = self.layout.sized
        row = ctk.CTkFrame(self.list, fg_color="transparent")
        row.pack(anchor="w", pady=(sized(8, 4), 0))
        items = []
        for text, press in buttons:
            button = PageButton(row, text, press, height=sized(56, 50), size=sized(17, 16), main=main and not items)
            button.pack(side="left", padx=(0, 4))
            items.append(Item(text, press, text, widget=button))
        self._add_row(*items)

    def _choices(
        self, now: str, choices: Sequence[Tuple[str, str]], choose: Callable[[str], None], what: str = ""
    ) -> None:
        """``(value, text)`` of which one is chosen, in as many rows as they need. ``what`` tells its names from others."""
        sized = self.layout.sized
        row: Any = None
        items: List[Item] = []
        room = 0
        for choice, text in choices:
            press = functools.partial(choose, choice)
            look = {"height": sized(56, 50), "size": sized(17, 16), "main": choice == now}
            wide = text_width(ctk.CTkFont(size=look["size"], weight="bold"), text) + 56 + 2 * RING_SPACE + 4
            if row is None or wide > room:
                self._add_row(*items)
                row, items, room = ctk.CTkFrame(self.list, fg_color="transparent"), [], self.width + 2 * RING_SPACE + 4
                row.pack(anchor="w", pady=(sized(6, 2), 0))
            room -= wide
            button = PageButton(row, text, press, **look)
            button.pack(side="left", padx=(0, 4))
            items.append(Item(f"{what}{text}", press, text, widget=button))
        self._add_row(*items)

    def _add_row(self, *items: Item) -> None:
        if items:
            self.items.extend(items)
            self._item_rows.append(items)

    # -- patches

    def _draw_patches(self) -> None:
        config = self.app.config_manager.config
        on_share = config.get("mode", "local") == "smb"
        typed = str(config.get("local_path") or "").strip()
        choose = self.app._choose_patch_folder
        if not on_share and not typed:
            self._heading("Where are your patches?")
            self._text(
                "Choose the folder with your zip, 7z and rar files. It can be on this device, a memory card or a network share."
            ).pack(pady=(0, 8))
            self._buttons(("Choose a folder", choose), ("Use a network share", self.app._set_up_share))
            return
        self._heading("Your patches are here")
        if on_share:
            share = share_settings(config)
            way = [part for part in (share["smb_server"], share["smb_share"], *share["smb_path"].split("/")) if part]
        else:
            folder = user_folder(typed) or Path(typed)
            way = places.way_to(folder, places.device_places())
        *above, name = way or ["Network share"]
        problem = self._patch_problem(on_share)
        self._card("share" if on_share else "folder", name, " / ".join(above), "" if problem else self._patch_note())
        self.lbl_problem = self._text(problem, COLOR_ERROR) if problem else None
        again = ("Scan again", self.app.manual_scan)
        if not on_share:
            self._buttons(("Choose another folder", choose), again)
            self._text(
                "A folder on this device, a memory card or a network share. Furokuya compares your games with the patches in it "
                "and never changes the patches."
            )
            return
        self._buttons(("Choose another folder", choose), ("Change login", functools.partial(choose, login=True)), again)
        who = "a guest" if share.get("smb_guest") else share["smb_username"]
        signed_in = f"Signed in as {who}. " if who else ""
        self._text(f"{signed_in}Furokuya compares your games with the patches on the share and never changes the patches.")

    def _patch_note(self) -> str:
        if self.app._scan_running:
            return "Looking for patches…"
        status = self.app.repo.scan_status
        if not isinstance(status, ScanStatus) or status.state not in (COMPLETE, PARTIAL):
            return ""
        count = len(self.app.repo.available_patches)
        return "1 patch found" if count == 1 else f"{count or 'No'} patches found"

    def _patch_problem(self, on_share: bool) -> str:
        config = self.app.config_manager.config
        missing = share_error(config) if on_share else ""
        if missing:
            return f"The network share is not complete. {missing}"
        status = self.app.repo.scan_status
        return status.message if isinstance(status, ScanStatus) and status.failed and not self.app._scan_running else ""

    # -- the folders with games

    def _draw_games(self) -> None:
        app, sized = self.app, self.layout.sized
        folders = app.config_manager.game_folders()
        self._heading("Where are your games?" if not folders else "Your games are here")
        self._text(
            "Folders with games that are not from Steam: on this device, a memory card or a network drive. Furokuya looks "
            "in them for visual novels that are not in Steam yet, and you choose which ones to add. It never changes the games.",
            above=1,
        ).pack(pady=(0, sized(8, 2)))
        # Before the folders, so that the first press on this page does not remove one.
        add = ("Add a folder", app._add_game_folder)
        self._buttons(*((("Look for games", app.open_add_game), add) if folders else (add,)))
        ctk.CTkFrame(self.list, fg_color="transparent", height=sized(14, 6), width=1).pack()
        for folder in folders:
            *above, name = places.way_to(Path(folder), places.device_places()) or [folder]
            press = functools.partial(app._remove_game_folder, folder)
            row = Row(
                self.list, "folder", name, below=" / ".join(above), does="Remove", width=self.width, height=sized(76, 66),
                size=sized(18, 17), press=press, canvas=self.list._parent_canvas,
            )
            row.pack(anchor="w")
            self._add_row(Item(folder, press, "Remove from the list", widget=row))
        count = sum(bool(answer.get("no_game")) for answer in app.config_manager.game_answers().values())
        if count:
            what = "1 folder is" if count == 1 else f"{count} folders are"
            self._text(f"{what} marked as “not a game” and left out.", above=sized(24, 12))
            self._buttons(("Show them again", app._forget_no_games), main=False)

    # -- the library

    def _draw_library(self) -> None:
        self._heading("Japanese and Western visual novels")
        self._text(
            "Furokuya goes by the language a visual novel was written in, as VNDB knows it. An English one drawn like an "
            "anime counts as Western.",
            above=1,
        )
        now = origin.chosen(self.app.config_manager.config)
        self._choices(now, (
            (origin.TOGETHER, "All together"), (origin.ONLY_JAPANESE, "Only Japanese"),
            (origin.ONLY_WESTERN, "Only Western"), (origin.SEPARATE, "Separate libraries"),
        ), self._choose_libraries)
        only = (
            "All others are left out of the library, also Chinese and Korean ones. Games whose language is not known stay. "
            "Nothing changes in Steam or in the games."
        )
        self._text({
            origin.TOGETHER: "The library shows all your visual novels.",
            origin.ONLY_JAPANESE: only,
            origin.ONLY_WESTERN: f"Western means English and the other languages of Europe. {only}",
            origin.SEPARATE: (
                "You switch between them above the library. Western means English and the other languages of Europe. "
                "Chinese and Korean ones, and games whose language is not known, are under \"Other\"."
            ),
        }[now], above=self.layout.sized(20, 10))
        if left_out := self.app.library_tabs.left_out(self.app._all_supported_games):
            self._text(left_out, COLOR_TEXT_PRIMARY)
        self._draw_titles()

    def _draw_titles(self) -> None:
        gap = self.layout.sized(28, 14)
        self._text("Titles for games you add", COLOR_TEXT_PRIMARY, above=gap)
        now = titles.chosen(self.app.config_manager.config)
        self._choices(now, (
            (titles.ENGLISH, "English"), (titles.ROMANIZED, "Japanese, in Latin letters"), (titles.ORIGINAL, "Japanese"),
        ), self._choose_titles, "Titles: ")
        self._text(
            "The title a game that is not from Steam gets when you pick none yourself. VNDB's main title stands in when "
            "there is none of this kind. Games you have keep theirs; you can change it on the page of a game.",
        )

    def _choose_titles(self, choice: str) -> None:
        self.app._save_settings({titles.TITLES_KEY: choice})
        self.refresh(LIBRARY)

    def _choose_libraries(self, choice: str) -> None:
        self.app._save_settings({origin.LIBRARIES_KEY: choice})
        self.app._start_library_anew()
        self.refresh(LIBRARY)

    # -- backups

    def _draw_backups(self) -> None:
        self._heading("Save a backup before the first patch?")
        self._text(
            "A light backup keeps only the original files a patch replaces, so that Furokuya can undo it. A full backup is a "
            "copy of the whole game and takes as much space. Both stay in the game's folder.",
            above=1,
        )
        for non_steam, name, below in (
            (False, "Games from Steam", "Without a backup, Restore via Steam downloads the original files again."),
            (True, "Other games", "Without a backup, a patch cannot be undone. You would have to install the game again."),
        ):
            self._text(name, COLOR_TEXT_PRIMARY, above=self.layout.sized(24, 12))
            self._text(below, above=1)
            self._backup_choices(non_steam, name)
        self._text("Backups you already have stay, and further patches use them.", above=self.layout.sized(24, 12))

    def _backup_choices(self, non_steam: bool, name: str) -> None:
        self._choices(backup_choice.chosen(self.app.config_manager.config, non_steam), (
            (backup_choice.ASK, "Ask every time"), (BACKUP_NONE, "No backup"), (BACKUP_LIGHT, "Light backup"),
            (BACKUP_FULL, "Full backup"),
        ), functools.partial(self._choose_backups, non_steam), f"{name}: ")

    def _choose_backups(self, non_steam: bool, choice: str) -> None:
        self.app._save_settings({backup_choice.setting_key(non_steam): choice})
        self.refresh(BACKUPS)

    # -- artwork

    def _draw_artwork(self) -> None:
        sized, config = self.layout.sized, self.app.config_manager.config
        self._heading("Pictures for your games")
        self._text(
            "With a free key from SteamGridDB you can choose from many more covers and banners. Without one, Furokuya uses the "
            "pictures of Steam and VNDB.",
            above=1,
        )
        self._text("SteamGridDB key", above=sized(20, 10))
        row = ctk.CTkFrame(self.list, fg_color="transparent")
        row.pack(anchor="w")
        get = PageButton(
            row, "Get a free key", self._get_key, height=sized(56, 50), size=sized(17, 16)
        )
        get.pack(side="right")
        stored = str(config.get("steamgriddb_api_key") or "")
        text = stored if self._typed_key is None else self._typed_key
        self.entry_key = Field(
            row, text, width=self.width - int(get.button.cget("width")) - RING_SPACE - 8, height=sized(56, 50),
            size=sized(18, 17), hint="Paste a key",
        )
        self.entry_key.pack(side="left", padx=(RING_SPACE, 8))
        open_keyboard_on_tap(self.entry_key, lambda: self._focus(ITEMS, 0))
        self.entry_key.bind("<FocusOut>", lambda _event: self.save_key(), add="+")
        self._add_row(
            Item("key", lambda: self._type_into(self.entry_key), "Type", widget=self.entry_key),
            Item("Get a free key", self._get_key, "Get a free key", widget=get),
        )
        self.lbl_problem = ctk.CTkLabel(
            self.list, text="", font=ctk.CTkFont(size=sized(16, 15)), text_color=COLOR_ERROR, justify="left",
            wraplength=min(self.width, _LINE),
        )
        self._key_row = row
        self._show_key_problem()
        for name, below, key in (
            ("Adult pictures", "Show pictures that SteamGridDB marks as adult", "steamgriddb_nsfw"),
            ("Animated pictures", "Show moving covers and banners too", "steamgriddb_animated"),
        ):
            toggle = ToggleRow(
                self.list, name, bool(config.get(key, True)), functools.partial(self._switched, key), below=below,
                width=self.width, height=sized(76, 66), size=sized(18, 17), canvas=self.list._parent_canvas,
            )
            toggle.pack(anchor="w", pady=(sized(4, 0), 0))
            self._add_row(Item(name, toggle.toggle, "Turn on or off", widget=toggle))

    def _get_key(self) -> None:
        open_link(self.app, SGDB_KEY_URL)

    def _switched(self, key: str, on: bool) -> None:
        self.app._save_settings({key: on})
        self.app._art_settings_changed = True

    def _fields(self) -> Sequence[Any]:
        return (self.entry_key,) if self.entry_key is not None else ()

    def _keep_key(self) -> None:
        """The field goes; what was typed in it does not."""
        if self.entry_key is not None:
            typed = self.entry_key.get()
            stored = str(self.app.config_manager.config.get("steamgriddb_api_key") or "")
            self._typed_key = typed if typed.strip() != stored else None

    def save_key(self) -> bool:
        """The key is saved when its field is left. False when it was not saved, which is then told."""
        if self.entry_key is None or not self.entry_key.winfo_exists():
            return not self.key_problem
        key = self.entry_key.get().strip()
        self.key_problem = api_key_problem(key)
        self._show_key_problem()
        if self.key_problem:
            return False
        if key != str(self.app.config_manager.config.get("steamgriddb_api_key") or ""):
            self.app.steamgriddb_client.set_api_key(key)
            self.app._art_settings_changed = True
            return self.app._save_settings({"steamgriddb_api_key": key})
        return True

    def _show_key_problem(self) -> None:
        self.lbl_problem.configure(text=f"This key was not saved. {self.key_problem}" if self.key_problem else "")
        if self.key_problem:
            self.lbl_problem.pack(anchor="w", padx=RING_SPACE, after=self._key_row)
        else:
            self.lbl_problem.pack_forget()

    # -- Steam

    def _draw_steam(self) -> None:
        connection, sized = self.app.steam_connection, self.layout.sized
        self._heading("Update Steam without restarting it")
        if connection.root is None:
            self._text("Furokuya couldn't find Steam on this device.", above=1)
            return
        self._text(
            f"{connection_question.what_it_does()} Without it, you'll have to {connection_question.without_it()}",
            above=1,
        )
        name = "Update Steam right away"
        if connection.is_others:
            self._card("play", name, connection.words())
            self._text("Decky or another program uses this too, so you can't turn it off here.")
        else:
            toggle = ToggleRow(
                self.list, name, connection.on, connection.chosen, below=connection.words(), width=self.width,
                height=sized(76, 66), size=sized(18, 17), canvas=self.list._parent_canvas,
            )
            toggle.pack(anchor="w", pady=(sized(12, 6), 0))
            self._add_row(Item(name, toggle.toggle, "Turn on or off", widget=toggle))
        if connection.problem:
            self._text(connection.problem, COLOR_ERROR)
        if connection.state == steam_connection.TAKEN:
            self._text(
                "Steam may still be starting. If this doesn't go away, another program, such as Syncthing, is probably using "
                "port 8080, which Steam needs for this. Until then, your changes wait until Steam is closed.",
                COLOR_ERROR,
            )
        self._buttons(("Open the guide", functools.partial(open_link, self.app, connection_question.GUIDE)), main=False)

    # -- LunaTranslator

    def _draw_luna(self) -> None:
        from ..luna import has_kept_settings, luna_is_installed, remember_protontricks_command

        app = self.app
        self._heading("Translate a game while you play")
        installed = luna_is_installed()
        # Stored for the luna-launch wrapper, which Steam starts with its own PATH.
        found = remember_protontricks_command() if installed else None
        project = ("Official project", functools.partial(open_link, app, LUNA_PROJECT_URL))
        if installed:
            record = app.config_manager.config.get("luna")
            version = str(record.get("version") or record.get("tag") or "") if isinstance(record, dict) else ""
            self._card("chat", "Installed", "The official release, from GitHub", f"Version {version}" if version else "")
            self._buttons(("Update", app._luna_update_clicked), ("Remove", app._luna_remove_clicked), project)
        else:
            kept = has_kept_settings()
            self._card("chat", "Not installed", "The official release, from GitHub")
            more = [("Delete settings", app._luna_remove_clicked)] if kept else []
            self._buttons(("Install", app._luna_install_clicked), *more, project)
            if kept:
                self._text("Its settings and the translation history from before are still kept.", COLOR_TEXT_PRIMARY)
        self._text(
            "LunaTranslator reads the text of a running game and shows a translation. It is free software (GPLv3) by other "
            "people and not a part of Furokuya. Furokuya checks the download and keeps it apart from your games."
        )
        if not installed:
            self._text(
                "Starting a game with it also needs protontricks, which you install from Discover in Desktop Mode."
            )
        elif found is None:
            self._text(
                "Furokuya did not find protontricks-launch, so it cannot start a game with LunaTranslator yet. "
                "Install protontricks from Discover in Desktop Mode.",
                COLOR_ERROR,
            )
        else:
            self._text(f"Games start with it through protontricks-launch ({found[0]}).")

    # -- updates

    def _draw_updates(self) -> None:
        updates, sized = self.app.updates, self.layout.sized
        release = updates.release
        version = f"Version {get_version()}"
        if not updates.possible:
            self._heading("Updates")
            self._card("download", "Furokuya", version)
            self._text(
                "This copy was not made by the installer, so Furokuya cannot update it from here. "
                "Update it the way you got it."
            )
            return
        if updates.installing:
            self._heading(f"Getting Furokuya {release.version} ready")
            self._card("download", updates.step, "Furokuya closes and opens again when it is ready")
            self._buttons(("Cancel", updates.cancel))
            self._text("Your settings, patches and backups stay as they are. Until it is done, no game can be patched or restored.")
            return
        if release is not None:
            self._heading(f"Furokuya {release.version} is here")
            self._card("download", f"Furokuya {release.version}", f"You have {version[0].lower()}{version[1:]}")
            self._buttons(
                ("Update and restart", updates.install), ("Open on GitHub", functools.partial(open_link, self.app, release.url))
            )
        else:
            self._heading("Updates")
            self._card("download", "Furokuya", version, updates.note)
            self._buttons(("Look for an update", updates.look))
        if updates.problem:
            self._text(updates.problem, COLOR_ERROR)
        name = "Look for updates at the start"
        toggle = ToggleRow(
            self.list, name, bool(self.app.config_manager.config.get("check_for_updates", True)),
            lambda on: self.app._save_settings({"check_for_updates": on}),
            below="Furokuya asks GitHub for the newest release", width=self.width, height=sized(76, 66),
            size=sized(18, 17), canvas=self.list._parent_canvas,
        )
        toggle.pack(anchor="w", pady=(sized(12, 6), 0))
        self._add_row(Item(name, toggle.toggle, "Turn on or off", widget=toggle))
        if release is not None and release.notes:
            self._text("What is new", COLOR_TEXT_PRIMARY, above=sized(24, 12))
            self._text(release.notes, above=1)

    # -- advanced

    def _draw_advanced(self) -> None:
        novels = self.app.vndb_list
        self._heading("The list of visual novels")
        self._card("list", "VNDB's list", novels.age(), novels.note)
        update = ("Update now", novels.update)
        if novels.stuck:
            # An old Furokuya may no longer know how to ask.
            self._buttons(update, ("Look for a newer Furokuya", functools.partial(self.open_section, UPDATES)))
            self._text(novels.warning(), COLOR_ERROR)
        else:
            self._buttons(update)
        if novels.problem:
            self._text(novels.problem, COLOR_ERROR)
        self._text(
            "Furokuya uses it to recognize your visual novels and to know which patches there are. It fetches the whole list "
            "by itself, at most once a day while you use it. Without internet, the last one stays in use."
        )
        self._text(
            "The list, and what the pages of your games say about them, comes from VNDB, the visual novel database at vndb.org. "
            "VNDB's data is available under the Open Database License. Furokuya is not part of VNDB."
        )

    # -- leaving, and what shows the buttons of the pad

    def go_back(self) -> None:
        self.app._request_close_settings()

    def hints(self) -> List[Hint]:
        return self._common_hints("Back to the game" if self.app._game_page is not None else "Back to the library")

    def sync_hints(self) -> None:
        self.app.update_controller_prompts("SETTINGS")
