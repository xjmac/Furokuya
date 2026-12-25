import copy
import fcntl
import json
import os
import sys
import logging
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, Optional

from .safe_write import atomic_write_text, write_target

logger = logging.getLogger(__name__)

CONFIG_DIR = Path.home() / ".config" / "vnpatchmanager"
CONFIG_FILE = CONFIG_DIR / "config.json"

# The user's answers to "which game is this patch for", see ``patch_choices``.
PATCH_CHOICES_KEY = "patch_choices"

# A save that races a writer on another thread is retried this many times.
_SNAPSHOT_ATTEMPTS = 5


def _get_config_dir() -> Path:
    pkg = sys.modules.get("vnpatchmanager")
    if pkg and hasattr(pkg, "CONFIG_DIR"):
        return pkg.CONFIG_DIR
    return CONFIG_DIR

def _get_config_file() -> Path:
    pkg = sys.modules.get("vnpatchmanager")
    if pkg and hasattr(pkg, "CONFIG_FILE"):
        return pkg.CONFIG_FILE
    return CONFIG_FILE


def _backup_path(cfg_file: Path) -> Path:
    return cfg_file.with_name(cfg_file.name + ".bak")


def _note_path(cfg_file: Path) -> Path:
    """Tells every VNPM process of a damaged settings file, not only the one that found it."""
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


class ConfigManager:
    """Handles saving and loading the user's settings, including NAS configurations.

    Saves are serialised by one lock and write a snapshot of the dict, so a
    save never fails because another thread changed it. Each successful save
    also refreshes ``config.json.bak``. A ``config.json`` that cannot be parsed
    is moved aside to ``config.json.corrupt-<stamp>``. The backup is put in its
    place if it is valid, or else the settings this process read before. Without
    either, defaults are used and background saves are refused until the user saves
    Settings (``save_config(user_confirmed=True)``).

    ``load_warning`` holds a message for the user after such a recovery. The window
    and the daemon are different processes, so ``config.json.recovery`` tells the
    others: until settings are saved again when there were none to put back, and
    otherwise until the user dismissed the message somewhere.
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
        self.config: Dict[str, Any] = {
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
            "steamgriddb_animated": True
        }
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
        self.config.update(loaded_config)
        self._settings_are_good()
        note = self._read_note()
        if note is None:
            return
        if note["restored"]:
            self._warn_of_damage(note, note["restored"])
        else:
            self._drop_note()  # somebody put a good file there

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
        head = f"VNPM could not read its settings file ({error})."
        if self._has_settings:
            tail = "It goes on with the settings it read before"
        else:
            tail = "Default settings are in use"
        self.load_warning = f"{head} {tail} and will not save them over it unless you save Settings."
        self._warning_later = f"{head} It can be read again now."

    # ------------------------------------------------------------ a damaged file

    @contextmanager
    def _one_process_at_a_time(self, folder: Path) -> Iterator[None]:
        """So a second process does not move the good file aside that the first just put back."""
        try:
            fd: Optional[int] = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        except OSError:
            fd = None
        try:
            if fd is not None:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX)
                except OSError as exc:
                    logger.debug("No file lock for %s: %s", folder, exc)
            yield
        finally:
            if fd is not None:
                os.close(fd)

    def _recover(self, cfg_file: Path) -> None:
        """Move a damaged ``config.json`` aside if nobody has yet, and put the best settings there is in its place."""
        with self._one_process_at_a_time(cfg_file.parent):
            try:
                self._take(_read_config_object(cfg_file))
                return
            except FileNotFoundError:
                note = self._read_note()
                if note is None or note["restored"]:
                    return  # deleted on purpose: that resets VNPM
            except ValueError as e:
                note = self._set_aside(cfg_file, e)
            except OSError as e:
                self._leave_unreadable(e)
                return
            self._put_settings_back(cfg_file, note)

    def _set_aside(self, cfg_file: Path, error: Exception) -> Dict[str, str]:
        """Move the damaged file away, with a note first: VNPM may be ended in between."""
        stamp = time.strftime("%Y%m%d-%H%M%S")
        # A linked settings file stays linked: the damaged file itself is moved.
        damaged = write_target(cfg_file)
        quarantine = damaged.with_name(f"{damaged.name}.corrupt-{stamp}")
        n = 1
        while quarantine.exists():
            quarantine = damaged.with_name(f"{damaged.name}.corrupt-{stamp}-{n}")
            n += 1
        head = f"VNPM's settings file was damaged ({error})."
        place = quarantine.name if quarantine.parent == cfg_file.parent else str(quarantine)
        note = {"id": uuid.uuid4().hex, "text": f"{head} It was moved to {place}.", "restored": ""}
        self._write_note(note)
        try:
            os.replace(damaged, quarantine)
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
            note["text"] += f" The backup was damaged too and was moved to {bak_quarantine.name}."
        except OSError as move_exc:
            logger.error("Could not move the damaged config backup aside: %s", move_exc)
        return None

    def _put_settings_back(self, cfg_file: Path, note: Dict[str, str]) -> None:
        backup = self._good_backup(cfg_file, note)
        if backup is not None:
            self.config.update(backup)
            restored = f"The last good settings were loaded from the backup {_backup_path(cfg_file).name}."
        elif self._has_settings:
            restored = "The settings VNPM had read before were saved again."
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
            logger.error("Could not note the damaged config for other VNPM processes: %s", exc)

    def _drop_note(self) -> None:
        try:
            _note_path(Path(_get_config_file())).unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("Could not delete the note about the damaged config: %s", exc)

    def _snapshot_text(self) -> str:
        """Serialise the config, retrying if another thread changes it meanwhile."""
        last_error: Optional[Exception] = None
        for _ in range(_SNAPSHOT_ATTEMPTS):
            try:
                # The compact one-shot dump runs in C without releasing the GIL,
                # so it reads one consistent state of the dict.
                snapshot = json.loads(json.dumps(self.config))
                return json.dumps(snapshot, indent=4)
            except RuntimeError as exc:
                last_error = exc
        raise RuntimeError(f"config kept changing while it was saved: {last_error}")

    def save_config(self, *, user_confirmed: bool = False) -> bool:
        """Replace ``config.json`` via a unique same-directory temp file.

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
                choices = self.patch_choices()
                if choices:
                    self.config[PATCH_CHOICES_KEY] = choices
                text = self._snapshot_text()
                cfg_dir.mkdir(parents=True, exist_ok=True)
                _atomic_write_text(cfg_file, text)
            except Exception as e:
                logger.error(f"Failed to save config: {e}")
                return False
            self._settings_are_good()
            self._unsaved_choices = {}
            note = self._read_note()
            if note is not None and not note["restored"]:
                self._drop_note()
            try:
                _atomic_write_text(_backup_path(cfg_file), text)
            except Exception as e:
                logger.warning(f"Saved config, but could not update its backup: {e}")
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

        The window and the daemon both store them, so they come from the file
        and not from what this process read when it started.
        """
        with self._lock:
            try:
                saved = _read_config_object(Path(_get_config_file())).get(PATCH_CHOICES_KEY)
            except (OSError, ValueError):
                saved = self.config.get(PATCH_CHOICES_KEY)
            return {**(saved if isinstance(saved, dict) else {}), **self._unsaved_choices}

    def remember_patch_choice(self, location: str, choice: Dict[str, Any]) -> bool:
        """Store one answer. False when it could not be saved; it then counts until VNPM closes."""
        with self._lock:
            self._unsaved_choices[location] = choice
            return self.update_and_save({})

    def update_and_save(
        self, changes: Dict[str, Any], remove: tuple = (), *, user_confirmed: bool = False
    ) -> bool:
        """Apply ``changes`` and drop ``remove`` keys under the save lock, then save."""
        with self._lock:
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
