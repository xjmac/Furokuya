"""The page with the settings. Every change on it is saved at once.

It covers the library or a game, but not the notices and the bar at the bottom.
"""

from __future__ import annotations

import functools
from pathlib import Path
from typing import Any, Callable, List, Optional, Sequence, Tuple

from .. import backup_choice, origin, places, steam_connection, titles
from ..patch_repository import share_settings
from ..scan_status import COMPLETE, PARTIAL, ScanStatus
from ..steamgriddb_client import api_key_problem
from ..types import BACKUP_FULL, BACKUP_LIGHT, BACKUP_NONE
from ..utils import user_folder
from ..version import get_version
from . import connection_question
from .column_page import ITEMS, OUTLINE, ColumnPage, Hint, Item, StripButton, Work
from .links import open_link
from .look import Font, line_height, wrapped
from .page_look import CARD, RING_SPACE, button_width, row, toggle
from .share_form import share_error
from .theme import COLOR_ERROR, COLOR_TEXT_PRIMARY, COLOR_TEXT_SECONDARY, STRIP_PATCHED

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
_LEAST = 28  # the height of a text of one line
_BETWEEN = 4  # buttons in a row
_KEY = "key"  # the field for the one of SteamGridDB


class SettingsPage(ColumnPage):
    """Belongs to ``Pages``, not to the dialogs: nothing waits for an answer here."""

    fills = False
    changes = "Change section"
    head = 0

    def __init__(self, app: Any, section: str = PATCHES, room: int = 0) -> None:
        """``room`` is the height that the lines at the bottom leave."""
        self.section, self.key_problem = section, ""
        self._room = room
        self._typed_key: Optional[str] = None  # not saved yet, or not possible to save
        self._item_rows: List[Sequence[Any]] = []
        self._drives: List[places.Place] = []
        super().__init__(app, "Settings")

    # -- opening, and the room there is

    def open(self) -> None:
        self._build()
        self.open_section(self.section)

    def _height(self) -> int:
        return self._room or super()._height()

    def note_room(self, room: int) -> None:
        """A line at the bottom came or went."""
        if room == self._room:
            return
        self._room = room
        seen = self._in_view()
        self._fit_height()
        self.view.refresh()
        if seen:
            self._show_focus()

    # -- the parts of the page

    def _build(self) -> None:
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
        if self.typing:
            self._stop_typing()
        self.save_key()
        self.section = section
        if section == UPDATES:
            self.app.updates.seen()
        if section == STEAM:
            self.app.steam_connection.check()
        if section == ADVANCED:
            self.app.vndb_list.seen()
        self._list_sections()
        self._draw_section(0.0)
        self._focus(ITEMS, glide=False)
        if section in (PATCHES, GAMES):
            self._look_for_places()

    def refresh(self, section: str) -> None:
        """Something in this section has changed. The focus and the list stay where they are."""
        if self.section != section or self.closed:
            return
        zone, index, before = self.zone, self.focus_index, self.focused()
        self._draw_section(moving=True)
        if zone == ITEMS and before is not None:
            index = next((at for at, item in enumerate(self.items) if item.name == before.name), index)
        self._focus(zone, index, show=False)

    def _look_for_places(self) -> None:
        """The drives and what they are called. One that does not answer must not stop the window."""
        def work(mine: Work) -> None:
            try:
                mine.results.put(places.device_places())
            except OSError:
                mine.results.put([])

        def show(found: List[places.Place]) -> bool:
            if found != self._drives:
                self._drives = found
                self.refresh(self.section)
            return False

        self._start(work, show, "places")

    def _draw(self) -> None:
        self._draw_section()

    def _draw_section(self, y: Optional[float] = None, moving: bool = False) -> None:
        self._begin()
        self._item_rows = []
        {
            PATCHES: self._draw_patches, GAMES: self._draw_games, LIBRARY: self._draw_library, BACKUPS: self._draw_backups,
            ARTWORK: self._draw_artwork, STEAM: self._draw_steam, LUNA: self._draw_luna, UPDATES: self._draw_updates,
            ADVANCED: self._draw_advanced,
        }[self.section]()
        self._end(y, moving=moving)

    def _rows(self) -> List[Sequence[Any]]:
        return self._item_rows

    def _heading(self, text: str) -> None:
        sized = self.layout.sized
        size, high = sized(24, 20), sized(50, 46)
        line = line_height(Font(size, bold=True))
        self._put_text(text, size=size, bold=True, above=RING_SPACE + (high - line) // 2)
        self._next = RING_SPACE + high + sized(8, 0)

    def _text(self, text: str, color: str = COLOR_TEXT_SECONDARY, above: int = 0, below: int = 0) -> None:
        size, room = self.layout.sized(16, 15), min(self.width, _LINE)
        font = Font(size)
        high = len(wrapped(font, text, room)) * line_height(font)
        spare = max(_LEAST - high, 0)
        self._put_text(
            text, size=size, color=color, above=(above or self.layout.sized(14, 8)) + spare // 2, below=below + spare - spare // 2,
            width=room,
        )

    def _card(self, symbol: str, name: str, below: str, note: str = "") -> None:
        sized = self.layout.sized
        self._put("row", sized(86, 74) + 2 * RING_SPACE, lambda: row(
            symbol, name, width=self.width, size=sized(21, 19), look=CARD, below=below, note=note,
        ), key="card")

    def _toggle(self, name: str, on: bool, changed: Callable[[bool], Any], below: str, above: int = 0) -> None:
        sized = self.layout.sized
        self._next += above
        key = self._put("toggle", sized(76, 66) + 2 * RING_SPACE, lambda: toggle(
            name, on, width=self.width, size=sized(18, 17), below=below,
        ), key=f"toggle {name}")
        self._add_row(Item(key, name, functools.partial(changed, not on), "Turn on or off"))

    def _buttons(self, *buttons: Tuple[str, Callable[[], Any]], main: bool = True) -> None:
        """A row of ``(text, press)``. The first one is the main one, unless the page has another."""
        self._put_buttons([
            (text, text, press, main and not index) for index, (text, press) in enumerate(buttons)
        ], self.layout.sized(8, 4))

    def _choices(
        self, now: str, choices: Sequence[Tuple[str, str]], choose: Callable[[str], None], what: str = ""
    ) -> None:
        """``(value, text)`` of which one is chosen. ``what`` tells its names from others."""
        self._put_buttons([
            (f"{what}{text}", text, functools.partial(choose, choice), choice == now) for choice, text in choices
        ], self.layout.sized(6, 2))

    def _put_buttons(self, buttons: Sequence[Tuple[str, str, Callable[[], Any], bool]], above: int) -> None:
        """``(name, text, press, main)``, in as many rows as they need."""
        height, size = self.layout.sized(56, 50), self.layout.sized(17, 16)
        made: List[Item] = []
        x, y = 0, self._next + above
        for name, text, press, main in buttons:
            wide = button_width(text, size) + _BETWEEN
            if made and x + wide > self.width + 2 * RING_SPACE + _BETWEEN:
                self._item_rows.append(made)
                x, y, made = 0, self._next + above, []
            made.append(self._put_button(text, press, height=height, size=size, main=main, name=name, hint=text, x=x, y=y))
            x += wide
        self._item_rows.append(made)

    def _add_row(self, *items: Item) -> None:
        self.items.extend(items)
        self._item_rows.append(items)

    # -- patches

    def _draw_patches(self) -> None:
        config = self.app.config_manager.config
        on_share = config.get("mode", "local") == "smb"
        typed = str(config.get("local_path") or "").strip()
        choose = self.app.choose_patch_folder
        if not on_share and not typed:
            self._heading("Where are your patches?")
            self._text(
                "Choose the folder with your zip, 7z and rar files. It can be on this device, a memory card or a network share."
            )
            self._next += 8
            self._buttons(("Choose a folder", choose), ("Use a network share", self.app.set_up_share))
            return
        self._heading("Your patches are here")
        if on_share:
            share = share_settings(config)
            way = [part for part in (share["smb_server"], share["smb_share"], *share["smb_path"].split("/")) if part]
        else:
            folder = user_folder(typed) or Path(typed)
            way = places.way_to(folder, self._drives)
        *above, name = way or ["Network share"]
        problem = self._patch_problem(on_share)
        self._card("share" if on_share else "folder", name, " / ".join(above), "" if problem else self._patch_note())
        if problem:
            self._text(problem, COLOR_ERROR)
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
            above=1, below=sized(8, 2),
        )
        # Before the folders, so that the first press on this page does not remove one.
        add = ("Add a folder", app.add_game_folder)
        self._buttons(*((("Look for games", app.open_add_game), add) if folders else (add,)))
        self._next += sized(14, 6)
        for folder in folders:
            *above, name = places.way_to(Path(folder), self._drives) or [folder]
            press = functools.partial(app.remove_game_folder, folder)
            key = self._put("row", sized(76, 66) + 2 * RING_SPACE, functools.partial(
                row, "folder", name, below=" / ".join(above), does="Remove", width=self.width, size=sized(18, 17),
            ), key=f"folder {folder}")
            self._add_row(Item(key, folder, press, "Remove from the list"))
        count = sum(bool(answer.get("no_game")) for answer in app.config_manager.game_answers().values())
        if count:
            what = "1 folder is" if count == 1 else f"{count} folders are"
            self._text(f"{what} marked as “not a game” and left out.", above=sized(24, 12))
            self._buttons(("Show them again", app.forget_no_games), main=False)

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
        if left_out := self.app.library.tab_logic.left_out(self.app._all_supported_games):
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
        self.app.library.start_anew()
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
        get, height, size = "Get a free key", sized(56, 50), sized(17, 16)
        wide, y = button_width(get, size), self._next
        self._put(
            "field", height + 2 * RING_SPACE,
            lambda: {"label": "SteamGridDB key", "hint": "Paste a key", "size": sized(18, 17), "secret": False, "can": True},
            y=y, width=self.width + RING_SPACE - 8 - (wide - 2 * RING_SPACE), key=_KEY,
        )
        field = Item(_KEY, _KEY, self._type_key, "Type")
        self.items.append(field)
        button = self._put_button(
            get, self._get_key, height=height, size=size, x=self.width + 2 * RING_SPACE - wide, y=y,
        )
        self._item_rows.append([field, button])
        if self.key_problem:
            self._text(f"This key was not saved. {self.key_problem}", COLOR_ERROR, above=1)
        for name, below, key in (
            ("Adult pictures", "Show pictures that SteamGridDB marks as adult", "steamgriddb_nsfw"),
            ("Animated pictures", "Show moving covers and banners too", "steamgriddb_animated"),
        ):
            self._toggle(name, bool(config.get(key, True)), functools.partial(self._switched, key), below, above=sized(4, 0))

    def _get_key(self) -> None:
        open_link(self.app, SGDB_KEY_URL)

    def _switched(self, key: str, on: bool) -> None:
        self.app._save_settings({key: on})
        self.app._art_settings_changed = True
        self.refresh(ARTWORK)

    def _stored_key(self) -> str:
        return str(self.app.config_manager.config.get("steamgriddb_api_key") or "")

    def field_text(self, _key: str) -> str:
        return self._stored_key() if self._typed_key is None else self._typed_key

    def typed(self, _key: str, text: str) -> None:
        self._typed_key = text

    def _type_key(self) -> None:
        """A starts typing, and Enter in the field, which arrives here too, ends it."""
        if self.typing:
            self._stop_typing()
        else:
            self._type_into(_KEY)

    def _stop_typing(self) -> None:
        """The key is saved when its field is left."""
        typed = bool(self.typing)
        super()._stop_typing()
        if typed:
            self.save_key()

    def tapped(self, key: str) -> None:
        if self.typing and key != _KEY:
            self._stop_typing()
        super().tapped(key)

    def save_key(self) -> bool:
        """Save what was typed. False when it was not saved, which is then told."""
        if self._typed_key is None:
            return not self.key_problem
        key, before = self._typed_key.strip(), self.key_problem
        self.key_problem = api_key_problem(key)
        if self.key_problem != before:
            self.refresh(ARTWORK)
        if self.key_problem:
            return False
        self._typed_key = None
        if key != self._stored_key():
            self.app.services.steamgriddb_client.set_api_key(key)
            self.app._art_settings_changed = True
            return self.app._save_settings({"steamgriddb_api_key": key})
        return True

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
            self._toggle(name, connection.on, connection.chosen, connection.words(), above=sized(12, 6))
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
            self._buttons(("Update", app.luna_update_clicked), ("Remove", app.luna_remove_clicked), project)
        else:
            kept = has_kept_settings()
            self._card("chat", "Not installed", "The official release, from GitHub")
            more = [("Delete settings", app.luna_remove_clicked)] if kept else []
            self._buttons(("Install", app.luna_install_clicked), *more, project)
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
        self._toggle(
            "Look for updates at the start", bool(self.app.config_manager.config.get("check_for_updates", True)),
            self._choose_looking, "Furokuya asks GitHub for the newest release", above=sized(12, 6),
        )
        if release is not None and release.notes:
            self._text("What is new", COLOR_TEXT_PRIMARY, above=sized(24, 12))
            self._text(release.notes, above=1)

    def _choose_looking(self, on: bool) -> None:
        self.app._save_settings({"check_for_updates": on})
        self.refresh(UPDATES)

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
        self._text(
            "Which fix \"Doesn't run right?\" tries first contains information from ProtonDB, the player reports at protondb.com, "
            "which is available under the same license. Furokuya is not part of ProtonDB either."
        )

    # -- leaving, and what shows the buttons of the pad

    def go_back(self) -> None:
        self.app.request_close_settings()

    def _hints(self) -> List[Hint]:
        return self._common_hints("Back to the game" if self.app._game_page is not None else "Back to the library")

    def hints(self) -> List[Hint]:
        return self._hints()

    def sync_hints(self) -> None:
        """The bar at the bottom belongs to the window."""
        self.app.shell.sync_hints()
