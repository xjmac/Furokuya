import copy
import json
import os
import stat
import sys
import logging
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, FrozenSet, Iterator, List, Optional, Set

from .file_lock import file_lock
from .safe_write import atomic_write_text, write_target

logger = logging.getLogger(__name__)

CONFIG_DIR = Path.home() / ".config" / "furokuya"
CONFIG_FILE = CONFIG_DIR / "config.json"

# The user's answers to "which game is this patch for", see ``patch_choices``.
PATCH_CHOICES_KEY = "patch_choices"

# The non-Steam games Furokuya added to Steam: the app id of the shortcut and the title.
ADDED_SHORTCUTS_KEY = "added_shortcuts"

# The games the user took out of the library: the app id and the title.
HIDDEN_GAMES_KEY = "hidden_games"

GAME_FOLDERS_KEY = "game_folders"
GAME_ANSWERS_KEY = "game_answers"

# The folders the user saved in the file picker, to find them again when adding a game.
SAVED_FOLDERS_KEY = "saved_folders"

# The visual novels the user chose for non-Steam games, by the app id of the shortcut (novel_search.py).
CHOSEN_NOVELS_KEY = "chosen_novels"

# The non-Steam games the user marked as patched, or as a version that needs no patch: the app ids of their shortcuts.
NO_PATCH_NEEDED_KEY = "no_patch_needed"

# The games that are hidden in Steam itself, by their app id, or that of the shortcut. HIDE and SHOW wait for a Steam that can be told.
STEAM_HIDING_KEY = "steam_hiding"
HIDDEN, HIDE, SHOW = "hidden", "hide", "show"

# A save that races a writer on another thread is retried this many times.
_SNAPSHOT_ATTEMPTS = 5

# How long to wait for another Furokuya process that saves settings or puts them back.
_LOCK_SECONDS = 3.0

_DEFAULTS: Dict[str, Any] = {
    "mode": "local", # 'local' or 'smb'
    "local_path": "",
    "smb_server": "",
    "smb_share": "",
    "smb_path": "",
    "smb_username": "",
    "smb_password": "",
    "smb_guest": False,  # log in to the share without an account
    "steamgriddb_api_key": "",
    "steamgriddb_nsfw": True,
    "steamgriddb_animated": True,
    # "ask", "none", "light" or "full": what the first patch of a game saves (backup_choice.py)
    "full_backup_steam": "ask",
    "full_backup_non_steam": "ask",
    # "together", "only_japanese", "only_western" or "separate" (origin.py)
    "libraries": "together",
    "library_sort": "A-Z",  # the order of the library used last, one of SORT_ORDER (gui/constants.py)
    "check_for_updates": True,  # ask GitHub for a newer release at every start
    "steam_connection_asked": False,  # whether the user was asked about changing Steam while it runs
    "update_seen": "",  # the newest version whose page was opened, so the notice about it is not shown again
    "vndb_warning_seen": 0,  # the start of the failures (failing_since) whose notice was followed to Settings
}


def _get_config_dir() -> Path:
    pkg = sys.modules.get("furokuya")
    if pkg and hasattr(pkg, "CONFIG_DIR"):
        return pkg.CONFIG_DIR
    return CONFIG_DIR

def _get_config_file() -> Path:
    pkg = sys.modules.get("furokuya")
    if pkg and hasattr(pkg, "CONFIG_FILE"):
        return pkg.CONFIG_FILE
    return CONFIG_FILE


def _backup_path(cfg_file: Path) -> Path:
    return cfg_file.with_name(cfg_file.name + ".bak")


def _note_path(cfg_file: Path) -> Path:
    """Tells every Furokuya process of a damaged settings file, not only the one that found it."""
    return cfg_file.with_name(cfg_file.name + ".recovery")


def _read_config_object(path: Path) -> Dict[str, Any]:
    """Parse ``path`` as a JSON object. Raises ``ValueError`` for anything else."""
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError(f"expected a JSON object, found {type(data).__name__}")
    return data


def _atomic_write_text(path: Path, text: str) -> None:
    """Replace ``path`` through a unique same-directory temp file (mode ``0600``)."""
    atomic_write_text(path, text, mode=0o600)


def _keep_private(path: Path) -> None:
    """Settings hold a password and a key. A file from elsewhere, or made by hand, may be readable for everyone."""
    try:
        if stat.S_IMODE(path.stat().st_mode) & 0o077:
            os.chmod(path, 0o600)
    except FileNotFoundError:
        pass
    except OSError as exc:
        logger.warning("Could not make %s private: %s", path, exc)


def _merge_changes(
    theirs: Dict[str, Any], before: Dict[str, Any], mine: Dict[str, Any], chosen: FrozenSet[str] = frozenset()
) -> Dict[str, Any]:
    """``theirs`` with what changed from ``before`` to ``mine``, and with ``mine`` for every key in ``chosen``."""
    merged = dict(theirs)
    for key in {**before, **mine, **dict.fromkeys(chosen)}:
        if key not in mine:
            merged.pop(key, None)
        elif key in before and before[key] == mine[key]:
            if key in chosen:
                merged[key] = mine[key]
        elif all(isinstance(value, dict) for value in (theirs.get(key), before.get(key), mine[key])):
            merged[key] = _merge_changes(theirs[key], before[key], mine[key])
        else:
            merged[key] = mine[key]
    return merged


class ConfigManager:
    """Handles saving and loading the user's settings, including NAS configurations.

    Saves are serialised by one lock and write a snapshot of the dict, so a
    save never fails because another thread changed it. Each successful save
    also refreshes ``config.json.bak``. A ``config.json`` that cannot be parsed
    is moved aside to ``config.json.corrupt-<stamp>``. The backup is put in its
    place if it is valid, or else the settings this process read before. Without
    either, defaults are used and background saves are refused until the user saves
    Settings (``save_config(user_confirmed=True)``).

    ``load_warning`` holds a message for the user after such a recovery. Two windows, and
    Furokuya in the background, are different processes, so ``config.json.recovery``
    tells the others: until settings are saved again when there were none to put back, and
    otherwise until the user dismissed the message somewhere.

    They also save to the same file. A save reads it again and changes only
    what this process changed since it last read or wrote it.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._load_failed = False
        # True once ``config`` holds settings of the user and not the defaults below.
        self._has_settings = False
        self._unreadable = False
        # The damage ``load_warning`` is or was about.
        self._note_id: Optional[str] = None
        # What ``load_warning`` becomes when settings can be read again.
        self._warning_later = ""
        self._unsaved_choices: Dict[str, Any] = {}
        self.load_warning: Optional[str] = None
        self.config: Dict[str, Any] = copy.deepcopy(_DEFAULTS)
        # The settings as this process last read or wrote them. What differs in ``config`` is a change of its own.
        self._before: Dict[str, Any] = copy.deepcopy(_DEFAULTS)
        # Keys given to ``update_and_save`` since then: they are saved also when they look unchanged from here.
        self._chosen: Set[str] = set()
        self._file_locked = False
        self.load_config()

    def dismiss_load_warning(self) -> bool:
        """Forget the damaged-config message; True if there was one."""
        with self._lock:
            had = bool(self.load_warning)
            self.load_warning = None
            self._warning_later = ""
            note = self._read_note()
            # Without settings the next process has to know, too: it would start with defaults.
            if note is not None and note["restored"] and note["id"] == self._note_id:
                self._drop_note()
            return had

    def load_config(self) -> None:
        cfg_file = Path(_get_config_file())
        with self._lock:
            for path in (cfg_file, _backup_path(cfg_file)):
                _keep_private(path)
            try:
                loaded_config = _read_config_object(cfg_file)
            except FileNotFoundError:
                if self._read_note() is not None:
                    self._recover(cfg_file)
            except ValueError as e:
                logger.warning(f"Failed to load config: {e}")
                self._recover(cfg_file)
            except Exception as e:
                self._leave_unreadable(e)
            else:
                self._take(loaded_config)

    def _take(self, loaded_config: Dict[str, Any]) -> None:
        """Use settings that were read from the file."""
        self._use(loaded_config)
        self._settings_are_good()
        note = self._read_note()
        if note is None:
            return
        if note["restored"]:
            self._warn_of_damage(note, note["restored"])
        else:
            self._drop_note()  # somebody put a good file there

    def _use(self, settings: Dict[str, Any]) -> None:
        """Fill ``config`` with ``settings`` and the defaults for the rest. It stays the same dict: others hold it."""
        self._before = copy.deepcopy({**_DEFAULTS, **settings})
        self._chosen.clear()
        new = copy.deepcopy(self._before)
        if self._unsaved_choices:
            choices = new.get(PATCH_CHOICES_KEY)
            new[PATCH_CHOICES_KEY] = {**(choices if isinstance(choices, dict) else {}), **self._unsaved_choices}
        self.config.update(new)
        for key in [key for key in self.config if key not in new]:
            self.config.pop(key, None)

    def _settings_are_good(self) -> None:
        """The file holds the user's settings (again), and so does ``config``."""
        self._load_failed = False
        self._unreadable = False
        self._has_settings = True
        if self.load_warning and self._warning_later:
            self.load_warning = self._warning_later
        self._warning_later = ""

    def _leave_unreadable(self, error: Exception) -> None:
        """Unreadable but maybe intact (permissions, I/O): leave it alone and never save over it."""
        logger.warning(f"Failed to load config: {error}")
        self._load_failed = True
        if self._unreadable:
            return
        self._unreadable = True
        head = f"Furokuya could not read its settings file ({error})."
        if self._has_settings:
            tail = "It goes on with the settings it read before"
        else:
            tail = "Default settings are in use"
        self.load_warning = f"{head} {tail} and will not save them over it unless you save Settings."
        self._warning_later = f"{head} It can be read again now."

    # ------------------------------------------------------------ a damaged file

    @contextmanager
    def _one_process_at_a_time(self, folder: Path) -> Iterator[None]:
        """So two processes do not undo each other's saves, or move a file aside that the other just put back.

        Call it with ``_lock`` held. Putting settings back saves them, so it may be entered twice.
        """
        if self._file_locked:
            yield
            return
        with file_lock(folder, _LOCK_SECONDS) as locked:
            if not locked:
                # A process that hangs must not keep the user from saving.
                logger.warning("Another Furokuya process has kept the settings locked. Going on without the lock.")
            self._file_locked = True
            try:
                yield
            finally:
                self._file_locked = False

    def _recover(self, cfg_file: Path) -> None:
        """Move a damaged ``config.json`` aside if nobody has yet, and put the best settings there is in its place."""
        with self._one_process_at_a_time(cfg_file.parent):
            try:
                self._take(_read_config_object(cfg_file))
                return
            except FileNotFoundError:
                note = self._read_note()
                if note is None or note["restored"]:
                    return  # deleted on purpose: that resets Furokuya
            except ValueError as e:
                note = self._set_aside(cfg_file, e)
            except OSError as e:
                self._leave_unreadable(e)
                return
            self._put_settings_back(cfg_file, note)

    def _set_aside(self, cfg_file: Path, error: Exception) -> Dict[str, str]:
        """Move the damaged file away, with a note first: Furokuya may be ended in between."""
        stamp = time.strftime("%Y%m%d-%H%M%S")
        # A linked settings file stays linked: the damaged file itself is moved.
        damaged = write_target(cfg_file)
        quarantine = damaged.with_name(f"{damaged.name}.corrupt-{stamp}")
        n = 1
        while quarantine.exists():
            quarantine = damaged.with_name(f"{damaged.name}.corrupt-{stamp}-{n}")
            n += 1
        head = f"Furokuya's settings file was damaged ({error})."
        place = quarantine.name if quarantine.parent == cfg_file.parent else str(quarantine)
        note = {"id": uuid.uuid4().hex, "text": f"{head} It was moved to {place}.", "restored": ""}
        self._write_note(note)
        try:
            os.replace(damaged, quarantine)
            _keep_private(quarantine)
            logger.warning("Moved the damaged config to %s", quarantine)
        except OSError as exc:
            logger.error("Could not move the damaged config aside: %s", exc)
            note["text"] = f"{head} It was left in place."
        return note

    def _good_backup(self, cfg_file: Path, note: Dict[str, str]) -> Optional[Dict[str, Any]]:
        bak = _backup_path(cfg_file)
        if not bak.exists():
            return None
        try:
            return _read_config_object(bak)
        except Exception as exc:
            logger.warning("The config backup %s is not usable either: %s", bak, exc)
        # A damaged backup is moved aside too, so a later save does not
        # leave it sitting where a recovery would look for a good one.
        stamp = time.strftime("%Y%m%d-%H%M%S")
        bak_quarantine = bak.with_name(f"{bak.name}.corrupt-{stamp}")
        k = 1
        while bak_quarantine.exists():
            bak_quarantine = bak.with_name(f"{bak.name}.corrupt-{stamp}-{k}")
            k += 1
        try:
            os.replace(bak, bak_quarantine)
            _keep_private(bak_quarantine)
            note["text"] += f" The backup was damaged too and was moved to {bak_quarantine.name}."
        except OSError as move_exc:
            logger.error("Could not move the damaged config backup aside: %s", move_exc)
        return None

    def _put_settings_back(self, cfg_file: Path, note: Dict[str, str]) -> None:
        backup = self._good_backup(cfg_file, note)
        if backup is not None:
            self._use(backup)
            restored = f"The last good settings were loaded from the backup {_backup_path(cfg_file).name}."
        elif self._has_settings:
            restored = "The settings Furokuya had read before were saved again."
        else:
            self._load_failed = True
            self._write_note(note)
            self._warn_of_damage(
                note,
                "No usable backup was found, so default settings are in use. "
                "Open Settings and save to keep new settings.",
                later="New settings have been saved since.",
            )
            return
        self._load_failed = False
        self._has_settings = True
        # Now the next start reads them directly.
        if self.save_config():
            self._write_note({**note, "restored": restored})
        self._warn_of_damage(note, restored)

    def _warn_of_damage(self, note: Dict[str, str], outcome: str, later: str = "") -> None:
        """Set ``load_warning``, once per damaged file."""
        if note["id"] == self._note_id:
            return
        self._note_id = note["id"]
        self.load_warning = f"{note['text']} {outcome}"
        self._warning_later = f"{note['text']} {later}" if later else ""

    def _read_note(self) -> Optional[Dict[str, str]]:
        """``id``, ``text`` (what happened) and ``restored`` (which settings were put back, or "")."""
        try:
            note = _read_config_object(_note_path(Path(_get_config_file())))
        except (OSError, ValueError):
            return None
        if not all(isinstance(note.get(key), str) for key in ("id", "text", "restored")):
            return None
        return note

    def _write_note(self, note: Dict[str, str]) -> None:
        try:
            _atomic_write_text(_note_path(Path(_get_config_file())), json.dumps(note))
        except OSError as exc:
            logger.error("Could not note the damaged config for other Furokuya processes: %s", exc)

    def _drop_note(self) -> None:
        try:
            _note_path(Path(_get_config_file())).unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("Could not delete the note about the damaged config: %s", exc)

    def _settings_now(self) -> Dict[str, Any]:
        """The config as it will be in the file, retrying if another thread changes it meanwhile."""
        last_error: Optional[Exception] = None
        for _ in range(_SNAPSHOT_ATTEMPTS):
            try:
                # The compact one-shot dump runs in C without releasing the GIL,
                # so it reads one consistent state of the dict.
                return json.loads(json.dumps(self.config))
            except RuntimeError as exc:
                last_error = exc
        raise RuntimeError(f"config kept changing while it was saved: {last_error}")

    def _settings_to_save(self, cfg_file: Path, mine: Dict[str, Any], user_confirmed: bool) -> Dict[str, Any]:
        """The settings in the file with the changes made here, or all of ``mine`` when there are none to keep."""
        try:
            theirs = _read_config_object(cfg_file)
        except (FileNotFoundError, ValueError):
            return mine
        except OSError as e:
            if user_confirmed:
                return mine
            self._leave_unreadable(e)
            raise
        return _merge_changes({**_DEFAULTS, **theirs}, self._before, mine, frozenset(self._chosen))

    def _saved(self, settings: Dict[str, Any], mine: Dict[str, Any]) -> None:
        """Take over what others had changed in the file. What a thread changed here meanwhile is for the next save."""
        self._before = settings
        self._chosen.clear()
        for key in {**mine, **settings}:
            if settings.get(key) == mine.get(key) and (key in settings) == (key in mine):
                continue
            if self.config.get(key) == mine.get(key):
                if key in settings:
                    self.config[key] = copy.deepcopy(settings[key])
                else:
                    self.config.pop(key, None)

    def save_config(self, *, user_confirmed: bool = False) -> bool:
        """Save the changes made here to ``config.json``, via a unique same-directory temp file.

        Returns True on success and False on failure (the reason is logged).
        A crash while the temp file is being written leaves the previous JSON.
        The new file is mode ``0600``. ``user_confirmed`` is set by the Settings
        save; it is the only save allowed after a load fell back to defaults.
        """
        cfg_dir = _get_config_dir()
        cfg_file = Path(_get_config_file())
        with self._lock:
            if self._load_failed and not user_confirmed:
                logger.warning(
                    "Not saving config: the settings file failed to load and defaults are in use. "
                    "Save Settings to replace it."
                )
                return False
            try:
                cfg_dir.mkdir(parents=True, exist_ok=True)
                with self._one_process_at_a_time(cfg_file.parent):
                    choices = self.patch_choices()
                    if choices:
                        self.config[PATCH_CHOICES_KEY] = choices
                    mine = self._settings_now()
                    settings = self._settings_to_save(cfg_file, mine, user_confirmed)
                    text = json.dumps(settings, indent=4)
                    _atomic_write_text(cfg_file, text)
                    try:
                        _atomic_write_text(_backup_path(cfg_file), text)
                    except Exception as e:
                        logger.warning(f"Saved config, but could not update its backup: {e}")
            except Exception as e:
                logger.error(f"Failed to save config: {e}")
                return False
            self._saved(settings, mine)
            self._settings_are_good()
            self._unsaved_choices = {}
            note = self._read_note()
            if note is not None and not note["restored"]:
                self._drop_note()
            return True

    def snapshot(self) -> Dict[str, Any]:
        """A deep copy of the config taken under the save lock.

        Worker threads read this instead of the live dict, so one scan or apply
        sees one consistent set of settings even while Settings is saved.
        """
        with self._lock:
            return copy.deepcopy(self.config)

    def patch_choices(self) -> Dict[str, Any]:
        """The user's answers to "which game is this patch for", by the patch's location.

        Two windows may both store them, so they come from the file
        and not from what this process read when it started.
        """
        with self._lock:
            try:
                saved = _read_config_object(Path(_get_config_file())).get(PATCH_CHOICES_KEY)
            except (OSError, ValueError):
                saved = self.config.get(PATCH_CHOICES_KEY)
            return {**(saved if isinstance(saved, dict) else {}), **self._unsaved_choices}

    def remember_patch_choice(self, location: str, choice: Dict[str, Any]) -> bool:
        """Store one answer. False when it could not be saved; it then counts until Furokuya closes."""
        with self._lock:
            self._unsaved_choices[location] = choice
            return self.update_and_save({})

    def added_shortcuts(self) -> Dict[str, Any]:
        """The titles of the non-Steam games Furokuya added, by the app id of their shortcut.

        The window and Furokuya in the background both add games, so they come from the file.
        """
        with self._lock:
            try:
                saved = _read_config_object(Path(_get_config_file())).get(ADDED_SHORTCUTS_KEY)
            except (OSError, ValueError):
                saved = self.config.get(ADDED_SHORTCUTS_KEY)
            return dict(saved) if isinstance(saved, dict) else {}

    def note_added_shortcut(self, app_id: int, title: Optional[str]) -> bool:
        """Remember a game Furokuya added, or forget it when ``title`` is None. False when that could not be saved.

        Either way it is not hidden any more: who adds a game again wants to see it.
        """
        with self._lock:
            shown = self.note_hidden_game(str(app_id), None)
            added = self.added_shortcuts()
            if added.get(str(app_id)) == title:
                return shown
            if title is None:
                del added[str(app_id)]
            else:
                added[str(app_id)] = title
            return self.update_and_save({ADDED_SHORTCUTS_KEY: added})

    def chosen_novels(self) -> Dict[str, Any]:
        """The visual novels the user chose for non-Steam games, by the app id of the shortcut.

        They come from the file for the same reason as ``added_shortcuts``.
        """
        with self._lock:
            try:
                saved = _read_config_object(Path(_get_config_file())).get(CHOSEN_NOVELS_KEY)
            except (OSError, ValueError):
                saved = self.config.get(CHOSEN_NOVELS_KEY)
            return dict(saved) if isinstance(saved, dict) else {}

    def note_chosen_novel(self, app_id: int, novel: Optional[Dict[str, Any]]) -> bool:
        """Remember which novel a game is, or forget it when ``novel`` is None. False when that could not be saved."""
        with self._lock:
            chosen = self.chosen_novels()
            if chosen.get(str(app_id)) == novel:
                return True
            if novel is None:
                del chosen[str(app_id)]
            else:
                chosen[str(app_id)] = novel
            return self.update_and_save({CHOSEN_NOVELS_KEY: chosen})

    def no_patch_needed(self) -> List[str]:
        """The app ids of the shortcuts whose games need no patch, because the user said so.

        They come from the file for the same reason as ``added_shortcuts``.
        """
        with self._lock:
            try:
                saved = _read_config_object(Path(_get_config_file())).get(NO_PATCH_NEEDED_KEY)
            except (OSError, ValueError):
                saved = self.config.get(NO_PATCH_NEEDED_KEY)
            return [app_id for app_id in saved if isinstance(app_id, str)] if isinstance(saved, list) else []

    def note_no_patch_needed(self, app_id: int, marked: bool) -> bool:
        """Remember that a game needs no patch, or forget it. False when that could not be saved."""
        with self._lock:
            games = self.no_patch_needed()
            if (str(app_id) in games) == marked:
                return True
            if marked:
                games.append(str(app_id))
            else:
                games = [game for game in games if game != str(app_id)]
            return self.update_and_save({NO_PATCH_NEEDED_KEY: games})

    def steam_hiding(self) -> Dict[str, str]:
        """The games that Steam hides (HIDDEN), or should hide (HIDE) or show again (SHOW) as soon as it can be told.

        They come from the file for the same reason as ``added_shortcuts``.
        """
        with self._lock:
            try:
                saved = _read_config_object(Path(_get_config_file())).get(STEAM_HIDING_KEY)
            except (OSError, ValueError):
                saved = self.config.get(STEAM_HIDING_KEY)
            saved = saved if isinstance(saved, dict) else {}
            return {app_id: state for app_id, state in saved.items() if state in (HIDDEN, HIDE, SHOW)}

    def hidden_in_steam(self, app_id: int) -> bool:
        """Whether the game is hidden in Steam, or will be."""
        return self.steam_hiding().get(str(app_id)) in (HIDDEN, HIDE)

    def note_steam_hiding(self, app_id: int, state: Optional[str]) -> bool:
        """Remember it, or that Steam shows the game when ``state`` is None. False when that could not be saved."""
        with self._lock:
            games = self.steam_hiding()
            if games.get(str(app_id)) == state:
                return True
            if state is None:
                del games[str(app_id)]
            else:
                games[str(app_id)] = state
            return self.update_and_save({STEAM_HIDING_KEY: games})

    def _folders(self, key: str) -> List[str]:
        with self._lock:
            folders = self.config.get(key)
            return [folder for folder in folders if isinstance(folder, str) and folder] if isinstance(folders, list) else []

    def game_folders(self) -> List[str]:
        """Where the user keeps games that are not from Steam."""
        return self._folders(GAME_FOLDERS_KEY)

    def saved_folders(self) -> List[str]:
        """What the file picker lists under "Saved folders"."""
        return self._folders(SAVED_FOLDERS_KEY)

    def game_answers(self) -> Dict[str, Dict[str, Any]]:
        """What the user said about folders with games, by folder: ``title``, ``file``, ``novel``, ``no_patch``, ``hide``, or ``no_game``."""
        with self._lock:
            answers = self.config.get(GAME_ANSWERS_KEY)
            answers = answers if isinstance(answers, dict) else {}
            return {folder: dict(answer) for folder, answer in answers.items() if isinstance(answer, dict)}

    def note_game_answer(self, folder: Path, answer: Optional[Dict[str, Any]]) -> bool:
        """Remember it for the next search, or forget it when it is None. False when it could not be saved."""
        with self._lock:
            answers = self.game_answers()
            if answers.get(str(folder)) == answer:
                return True
            if answer is None:
                del answers[str(folder)]
            else:
                answers[str(folder)] = answer
            return self.update_and_save({GAME_ANSWERS_KEY: answers})

    def hidden_games(self) -> Dict[str, Any]:
        """The titles of the games the user hid from the library, by app id."""
        with self._lock:
            hidden = self.config.get(HIDDEN_GAMES_KEY)
            return dict(hidden) if isinstance(hidden, dict) else {}

    def note_hidden_game(self, app_id: str, title: Optional[str]) -> bool:
        """Hide a game, or show it again when ``title`` is None. False when it could not be saved.

        It then counts until Furokuya closes.
        """
        with self._lock:
            hidden = self.hidden_games()
            if title is None and app_id not in hidden:
                return True
            if title is None:
                del hidden[app_id]
            else:
                hidden[app_id] = title
            return self.update_and_save({HIDDEN_GAMES_KEY: hidden})

    def update_and_save(
        self, changes: Dict[str, Any], remove: tuple = (), *, user_confirmed: bool = False
    ) -> bool:
        """Apply ``changes`` and drop ``remove`` keys under the save lock, then save.

        They replace what is in the file even when they are nothing new here.
        """
        with self._lock:
            self._chosen.update(changes, remove)
            for key in remove:
                self.config.pop(key, None)
            self.config.update(changes)
            return self.save_config(user_confirmed=user_confirmed)


class SettingsSnapshot:
    """Settings that stay as they are, in place of a ``ConfigManager``, for one patch from start to end."""

    def __init__(self, config: Dict[str, Any]) -> None:
        self.config = config


def config_snapshot(config_manager: Any) -> Dict[str, Any]:
    """Locked copy of a ``ConfigManager``'s settings; the live dict for other stand-ins."""
    if isinstance(config_manager, ConfigManager):
        return config_manager.snapshot()
    return config_manager.config
