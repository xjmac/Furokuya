import copy
import json
import os
import sys
import logging
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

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
    is moved aside to ``config.json.corrupt-<stamp>``; the backup is loaded if
    it is valid, otherwise defaults are used and background saves are refused
    until the user saves Settings (``save_config(user_confirmed=True)``).
    ``load_warning`` holds a message for the user after such a recovery.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._load_failed = False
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
        had = bool(self.load_warning)
        self.load_warning = None
        return had

    def load_config(self) -> None:
        cfg_file = Path(_get_config_file())
        with self._lock:
            if not cfg_file.exists():
                return
            try:
                loaded_config = _read_config_object(cfg_file)
            except ValueError as e:
                logger.warning(f"Failed to load config: {e}")
                self._recover_damaged_config(cfg_file, e)
                return
            except Exception as e:
                # Unreadable but maybe intact (permissions, I/O): leave it alone
                # and never save defaults over it.
                logger.warning(f"Failed to load config: {e}")
                self._load_failed = True
                self.load_warning = (
                    f"VNPM could not read its settings file ({e}). Default settings are in use "
                    "and will not be saved over it unless you save Settings."
                )
                return
            self.config.update(loaded_config)

    def _recover_damaged_config(self, cfg_file: Path, error: Exception) -> None:
        """Move a damaged ``config.json`` aside, then load the last good backup if any."""
        stamp = time.strftime("%Y%m%d-%H%M%S")
        # A linked settings file stays linked: the damaged file itself is moved.
        damaged = write_target(cfg_file)
        quarantine = damaged.with_name(f"{damaged.name}.corrupt-{stamp}")
        n = 1
        while quarantine.exists():
            quarantine = damaged.with_name(f"{damaged.name}.corrupt-{stamp}-{n}")
            n += 1
        moved = False
        try:
            os.replace(damaged, quarantine)
            moved = True
            logger.warning("Moved the damaged config to %s", quarantine)
        except OSError as exc:
            logger.error("Could not move the damaged config aside: %s", exc)
        place = quarantine.name if quarantine.parent == cfg_file.parent else str(quarantine)
        kept = f"It was moved to {place}." if moved else "It was left in place."

        backup: Optional[Dict[str, Any]] = None
        bak = _backup_path(cfg_file)
        if bak.exists():
            try:
                backup = _read_config_object(bak)
            except Exception as exc:
                logger.warning("The config backup %s is not usable either: %s", bak, exc)
                # A damaged backup is moved aside too, so a later save does not
                # leave it sitting where a recovery would look for a good one.
                bak_quarantine = bak.with_name(f"{bak.name}.corrupt-{stamp}")
                k = 1
                while bak_quarantine.exists():
                    bak_quarantine = bak.with_name(f"{bak.name}.corrupt-{stamp}-{k}")
                    k += 1
                try:
                    os.replace(bak, bak_quarantine)
                    kept += f" The backup was damaged too and was moved to {bak_quarantine.name}."
                except OSError as move_exc:
                    logger.error("Could not move the damaged config backup aside: %s", move_exc)

        if backup is not None:
            self.config.update(backup)
            self._load_failed = False
            self.load_warning = (
                f"VNPM's settings file was damaged ({error}). {kept} "
                f"The last good settings were loaded from the backup {bak.name}."
            )
            # Put the recovered settings back so the next start reads them directly.
            self.save_config()
            return

        self._load_failed = True
        self.load_warning = (
            f"VNPM's settings file was damaged ({error}). {kept} No usable backup was found, "
            "so default settings are in use. Open Settings and save to keep new settings."
        )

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
            self._load_failed = False
            self._unsaved_choices = {}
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


def config_snapshot(config_manager: Any) -> Dict[str, Any]:
    """Locked copy of a ``ConfigManager``'s settings; the live dict for other stand-ins."""
    if isinstance(config_manager, ConfigManager):
        return config_manager.snapshot()
    return config_manager.config
