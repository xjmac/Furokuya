"""Keep VNPM's Steam config writes away from a running Steam client.

Steam keeps ``localconfig.vdf`` and ``shortcuts.vdf`` in memory and writes them
back when it exits, so a change VNPM makes while Steam runs can be silently
undone. This module:

- tells whether the Steam client is running (``steam.pid`` checked against the
  live process table, never a process scan);
- asks a running Steam to exit (``steam -shutdown``) and waits for it;
- keeps a queue of Steam changes that are pending until Steam is closed
  (Game Mode, where Steam always runs), applied the next time VNPM runs with
  Steam closed;
- holds the daemon side of the Decky plugin contract: the plugin reports which
  change kinds it can apply through ``SteamClient``, lists matching pending
  changes, and reports each one done or failed. A failed change stays pending.

Grid artwork files are not covered: Steam does not rewrite them on exit.
"""

from __future__ import annotations

import fcntl
import json
import logging
import os
import shutil
import subprocess
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

# Live process table. Tests point this at a tree under tmp_path.
PROC_ROOT = Path("/proc")

# comm / argv[0] names of the Steam client process that writes steam.pid.
STEAM_PROCESS_NAMES = frozenset({"steam", "steam.sh"})

PENDING_FILE_NAME = "steam-pending.json"
PLUGIN_STATE_FILE_NAME = "steam-client.json"
PLUGIN_FRESH_SECONDS = 120.0
PLUGIN_PROTOCOL = 1

KIND_LUNA_OPTION = "luna_option"
KIND_CLEAR_LUNA = "clear_luna"
KIND_ADD_SHORTCUT = "add_shortcut"
KIND_REMOVE_SHORTCUT = "remove_shortcut"
CHANGE_KINDS: Tuple[str, ...] = (KIND_LUNA_OPTION, KIND_CLEAR_LUNA, KIND_ADD_SHORTCUT, KIND_REMOVE_SHORTCUT)

STEAM_RUNNING_MESSAGE = (
    "Steam is running. Steam rewrites its config files when it exits, so VNPM "
    "did not change them. Exit Steam, then try again."
)
PENDING_LABEL = "pending until Steam is closed"

Change = Dict[str, Any]
Handler = Callable[[Change], Tuple[bool, str]]


# ---------------------------------------------------------------- Steam process


def steam_pid_files(home: Optional[Path] = None, steam_root: Optional[Path] = None) -> List[Path]:
    """Places the Steam client writes ``steam.pid`` (native and Flatpak)."""
    base = Path(home) if home is not None else Path.home()
    files = [
        base / ".steam" / "steam.pid",
        base / ".var" / "app" / "com.valvesoftware.Steam" / ".steam" / "steam.pid",
    ]
    if steam_root is not None:
        files.append(Path(steam_root) / "steam.pid")
    unique: List[Path] = []
    for path in files:
        if path not in unique:
            unique.append(path)
    return unique


def _read_pid(path: Path) -> Optional[int]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    return int(text) if text.isdigit() and int(text) > 0 else None


def _pid_is_steam(pid: int, proc_root: Path) -> bool:
    """True when ``pid`` is alive and is the Steam client (not a reused pid)."""
    entry = proc_root / str(pid)
    try:
        comm = (entry / "comm").read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return False
    if comm in STEAM_PROCESS_NAMES:
        return True
    try:
        argv = (entry / "cmdline").read_bytes().split(b"\0")
    except OSError:
        return False
    for arg in argv[:2]:
        name = os.path.basename(arg.decode("utf-8", errors="replace"))
        if name in STEAM_PROCESS_NAMES:
            return True
    return False


def running_steam_pid(
    *,
    home: Optional[Path] = None,
    steam_root: Optional[Path] = None,
    proc_root: Optional[Path] = None,
) -> Optional[int]:
    proc = Path(proc_root) if proc_root is not None else PROC_ROOT
    for path in steam_pid_files(home, steam_root):
        pid = _read_pid(path)
        if pid is not None and _pid_is_steam(pid, proc):
            return pid
    return None


def is_steam_running(
    *,
    home: Optional[Path] = None,
    steam_root: Optional[Path] = None,
    proc_root: Optional[Path] = None,
) -> bool:
    """True when a live Steam client owns one of the ``steam.pid`` files."""
    return running_steam_pid(home=home, steam_root=steam_root, proc_root=proc_root) is not None


def is_game_mode() -> bool:
    from .steamos_helper import SteamOSHelper

    return SteamOSHelper.is_game_mode()


def steam_shutdown_command() -> Optional[List[str]]:
    steam = shutil.which("steam")
    if steam:
        return [steam, "-shutdown"]
    flatpak = shutil.which("flatpak")
    if flatpak:
        return [flatpak, "run", "com.valvesoftware.Steam", "-shutdown"]
    return None


def shutdown_steam(
    *,
    timeout: float = 60.0,
    poll: float = 0.5,
    runner: Optional[Callable[..., Any]] = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    steam_root: Optional[Path] = None,
) -> Tuple[bool, str]:
    """Ask Steam to exit and wait until it has. Returns (stopped, message)."""
    if not is_steam_running(steam_root=steam_root):
        return True, "Steam is not running."
    command = steam_shutdown_command()
    if command is None:
        return False, "Could not find the steam command to ask Steam to exit. Exit Steam yourself, then try again."
    run = runner or subprocess.run
    try:
        run(
            command,
            check=False,
            timeout=30,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.error("steam -shutdown failed: %s", exc)
        return False, f"Could not ask Steam to exit ({exc}). Exit Steam yourself, then try again."
    deadline = clock() + timeout
    while is_steam_running(steam_root=steam_root):
        if clock() >= deadline:
            return False, f"Steam did not exit within {int(timeout)} seconds. Nothing was changed."
        sleep(poll)
    return True, "Steam has exited."


# ---------------------------------------------------------------- pending queue


def _share_dir(share_dir: Optional[Path]) -> Path:
    if share_dir is not None:
        return Path(share_dir)
    from .luna import vnpm_share_dir

    return vnpm_share_dir()


def pending_file(share_dir: Optional[Path] = None) -> Path:
    return _share_dir(share_dir) / PENDING_FILE_NAME


def plugin_state_file(share_dir: Optional[Path] = None) -> Path:
    return _share_dir(share_dir) / PLUGIN_STATE_FILE_NAME


@contextmanager
def _file_lock(path: Path, *, blocking: bool = True) -> Iterator[bool]:
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ".lock")
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _read_json(path: Path, default: Any) -> Any:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return default
    except OSError as exc:
        logger.error("Could not read %s: %s", path, exc)
        return default
    try:
        return json.loads(raw)
    except ValueError as exc:
        logger.error("Ignoring damaged %s: %s", path, exc)
        return default


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f"{path.name}.{uuid.uuid4().hex}.partial")
    try:
        with open(partial, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(partial, path)
    finally:
        if partial.exists():
            try:
                partial.unlink()
            except OSError:
                pass


def _load_unlocked(share_dir: Optional[Path]) -> List[Change]:
    data = _read_json(pending_file(share_dir), {"changes": []})
    changes = data.get("changes") if isinstance(data, dict) else None
    return [item for item in changes or [] if isinstance(item, dict) and item.get("kind") in CHANGE_KINDS]


def _save_unlocked(changes: List[Change], share_dir: Optional[Path]) -> None:
    _write_json(pending_file(share_dir), {"version": 1, "changes": changes})


def load_pending(share_dir: Optional[Path] = None) -> List[Change]:
    path = pending_file(share_dir)
    if not path.exists():
        return []
    with _file_lock(path):
        return _load_unlocked(share_dir)


def validate_change(change: Mapping[str, Any]) -> Change:
    """Normalise a change record. Raises ValueError for a bad kind or field."""
    kind = change.get("kind")
    if kind == KIND_LUNA_OPTION:
        app_id = str(change.get("app_id") or "")
        if not app_id.isdigit():
            raise ValueError("luna_option needs a numeric app_id")
        return {
            "kind": kind,
            "app_id": app_id,
            "enabled": bool(change.get("enabled")),
            "is_non_steam": bool(change.get("is_non_steam")),
            "wrapper_path": _required_text(change, "wrapper_path"),
        }
    if kind == KIND_CLEAR_LUNA:
        return {"kind": kind, "wrapper_path": _required_text(change, "wrapper_path")}
    if kind == KIND_ADD_SHORTCUT:
        return {
            "kind": kind,
            "game_path": _required_text(change, "game_path"),
            "app_name": _required_text(change, "app_name"),
            "replace_same_name": bool(change.get("replace_same_name")),
        }
    if kind == KIND_REMOVE_SHORTCUT:
        raw_id = change.get("appid_32")
        appid_32 = int(raw_id) if raw_id is not None and str(raw_id).isdigit() else None
        raw_exe = change.get("exe_path")
        exe_path = raw_exe if isinstance(raw_exe, str) and raw_exe.strip() else None
        if appid_32 is None and exe_path is None:
            raise ValueError("remove_shortcut needs appid_32 or exe_path")
        return {
            "kind": kind,
            "app_name": _required_text(change, "app_name"),
            "appid_32": appid_32,
            "exe_path": exe_path,
        }
    raise ValueError(f"unknown Steam change kind: {kind!r}")


def _required_text(change: Mapping[str, Any], key: str) -> str:
    value = change.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{change.get('kind')} needs {key}")
    return value


def _same_target(a: Change, b: Change) -> bool:
    if a["kind"] != b["kind"]:
        return False
    if a["kind"] == KIND_LUNA_OPTION:
        return a["app_id"] == b["app_id"] and a["is_non_steam"] == b["is_non_steam"]
    if a["kind"] == KIND_CLEAR_LUNA:
        return a["wrapper_path"] == b["wrapper_path"]
    if a["kind"] == KIND_ADD_SHORTCUT:
        return a.get("game_path") == b.get("game_path")
    # remove_shortcut: the same stable key, never the name alone
    return a.get("appid_32") == b.get("appid_32") and a.get("exe_path") == b.get("exe_path")


def queue_change(
    change: Mapping[str, Any],
    *,
    share_dir: Optional[Path] = None,
    clock: Callable[[], float] = time.time,
) -> Change:
    """Add a change that waits until Steam is closed. A newer change for the same target replaces the older one."""
    entry = validate_change(change)
    entry["id"] = uuid.uuid4().hex
    entry["queued_at"] = clock()
    entry["plugin_failed"] = False
    path = pending_file(share_dir)
    with _file_lock(path):
        changes = [item for item in _load_unlocked(share_dir) if not _same_target(item, entry)]
        changes.append(entry)
        _save_unlocked(changes, share_dir)
    return entry


def _drop_where(unwanted: Callable[[Change], bool], share_dir: Optional[Path]) -> int:
    path = pending_file(share_dir)
    if not path.exists():
        return 0
    with _file_lock(path):
        changes = _load_unlocked(share_dir)
        kept = [item for item in changes if not unwanted(item)]
        if len(kept) != len(changes):
            _save_unlocked(kept, share_dir)
    return len(changes) - len(kept)


def drop_pending_luna_enables(share_dir: Optional[Path] = None) -> int:
    """Forget queued changes that would add the LunaTranslator option (it is being removed)."""
    return _drop_where(lambda item: item.get("kind") == KIND_LUNA_OPTION and bool(item.get("enabled")), share_dir)


def withdraw_change(change_id: str, share_dir: Optional[Path] = None) -> bool:
    """Take back a queued change whose action did not go ahead."""
    return _drop_where(lambda item: item.get("id") == change_id, share_dir) > 0


def pending_for_app(app_id: str, *, share_dir: Optional[Path] = None) -> List[Change]:
    return [
        item for item in load_pending(share_dir)
        if item.get("kind") == KIND_LUNA_OPTION and item.get("app_id") == str(app_id)
    ]


def _take(change_id: str, share_dir: Optional[Path]) -> Optional[Change]:
    path = pending_file(share_dir)
    with _file_lock(path):
        changes = _load_unlocked(share_dir)
        for index, item in enumerate(changes):
            if item.get("id") == change_id:
                del changes[index]
                _save_unlocked(changes, share_dir)
                return item
    return None


# ---------------------------------------------------------------- apply with Steam closed


def default_handlers(
    steam_root: Optional[Path] = None,
    non_steam_manager: Optional[Callable[[], Any]] = None,
) -> Dict[str, Handler]:
    """Writers for each change kind. ``non_steam_manager`` builds a NonSteamManager on first use."""
    from .luna import ensure_wrapper_for_option
    from .steam_launch_options import apply_luna_launch_option, clear_luna_launch_options

    manager_cache: Dict[str, Any] = {}

    def _manager() -> Any:
        if "m" not in manager_cache:
            if non_steam_manager is not None:
                manager_cache["m"] = non_steam_manager()
            else:
                from .non_steam_manager import NonSteamManager

                manager_cache["m"] = NonSteamManager(steam_root=steam_root)
        return manager_cache["m"]

    def _luna_option(change: Change) -> Tuple[bool, str]:
        result = apply_luna_launch_option(
            change["app_id"],
            bool(change["enabled"]),
            wrapper_path=Path(change["wrapper_path"]),
            is_non_steam=bool(change.get("is_non_steam")),
            steam_root=steam_root,
            prepare=lambda: ensure_wrapper_for_option(Path(change["wrapper_path"])),
        )
        return bool(result.get("success")), str(result.get("message") or "")

    def _clear(change: Change) -> Tuple[bool, str]:
        result = clear_luna_launch_options(wrapper_path=Path(change["wrapper_path"]), steam_root=steam_root)
        errors = [str(item) for item in result.get("errors") or []]
        if result.get("success"):
            return True, f"Cleared the LunaTranslator launch option from {int(result.get('changed') or 0)} Steam file(s)."
        return False, "; ".join(errors) or "The launch option was not cleared."

    def _add(change: Change) -> Tuple[bool, str]:
        ok, message, _appid = _manager().register_non_steam_game(
            Path(change["game_path"]),
            change["app_name"],
            replace_same_name=bool(change.get("replace_same_name")),
        )
        return bool(ok), str(message)

    def _remove(change: Change) -> Tuple[bool, str]:
        ok, message = _manager().remove_non_steam_game(
            change["app_name"], appid_32=change.get("appid_32"), exe_path=change.get("exe_path")
        )
        return bool(ok), str(message)

    return {
        KIND_LUNA_OPTION: _luna_option,
        KIND_CLEAR_LUNA: _clear,
        KIND_ADD_SHORTCUT: _add,
        KIND_REMOVE_SHORTCUT: _remove,
    }


def describe_change(change: Mapping[str, Any]) -> str:
    kind = change.get("kind")
    if kind == KIND_LUNA_OPTION:
        verb = "Add" if change.get("enabled") else "Remove"
        return f"{verb} the LunaTranslator launch option for app {change.get('app_id')}"
    if kind == KIND_CLEAR_LUNA:
        return "Clear the LunaTranslator launch option from every game"
    if kind == KIND_ADD_SHORTCUT:
        return f"Add the non-Steam shortcut '{change.get('app_name')}'"
    if kind == KIND_REMOVE_SHORTCUT:
        return f"Remove the non-Steam shortcut '{change.get('app_name')}'"
    return str(kind)


def apply_pending_changes(
    *,
    steam_root: Optional[Path] = None,
    handlers: Optional[Mapping[str, Handler]] = None,
    share_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Apply every pending change in order, but only while Steam is closed.

    Each change is taken off the queue when it is tried. A failure is reported
    in ``failed`` (the same as a direct write that fails) and not retried.
    """
    summary: Dict[str, Any] = {"applied": [], "failed": [], "pending": 0, "steam_running": False, "busy": False}
    path = pending_file(share_dir)
    if not path.exists() or not load_pending(share_dir):
        return summary
    if is_steam_running(steam_root=steam_root):
        summary["steam_running"] = True
        summary["pending"] = len(load_pending(share_dir))
        return summary
    apply_lock = path.with_name(path.name + ".apply")
    with _file_lock(apply_lock, blocking=False) as acquired:
        if not acquired:
            summary["busy"] = True
            summary["pending"] = len(load_pending(share_dir))
            return summary
        table = dict(handlers) if handlers is not None else default_handlers(steam_root)
        for change in load_pending(share_dir):
            if is_steam_running(steam_root=steam_root):
                summary["steam_running"] = True
                break
            taken = _take(str(change.get("id")), share_dir)
            if taken is None:
                continue
            handler = table.get(str(taken.get("kind")))
            label = describe_change(taken)
            if handler is None:
                summary["failed"].append({"id": taken.get("id"), "change": label, "error": "no handler"})
                continue
            try:
                ok, message = handler(taken)
            except Exception as exc:
                logger.error("Pending Steam change %s failed: %s", taken.get("id"), exc, exc_info=True)
                ok, message = False, str(exc)
            record = {"id": taken.get("id"), "change": label, "message": message}
            if ok:
                summary["applied"].append(record)
            else:
                record["error"] = message
                summary["failed"].append(record)
        summary["pending"] = len(load_pending(share_dir))
    return summary


# ---------------------------------------------------------------- Decky plugin contract


def record_plugin_hello(
    capabilities: Sequence[Any],
    *,
    plugin_version: Optional[str] = None,
    share_dir: Optional[Path] = None,
    clock: Callable[[], float] = time.time,
) -> Dict[str, Any]:
    accepted = sorted({str(item) for item in capabilities if str(item) in CHANGE_KINDS})
    state = {"capabilities": accepted, "plugin_version": plugin_version, "last_seen": clock()}
    path = plugin_state_file(share_dir)
    with _file_lock(path):
        _write_json(path, state)
    return {
        "protocol": PLUGIN_PROTOCOL,
        "accepted": accepted,
        "pending": len(load_pending(share_dir)),
    }


def _touch_plugin(share_dir: Optional[Path], clock: Callable[[], float]) -> None:
    path = plugin_state_file(share_dir)
    with _file_lock(path):
        state = _read_json(path, None)
        if isinstance(state, dict):
            state["last_seen"] = clock()
            _write_json(path, state)


def plugin_capabilities(
    *,
    share_dir: Optional[Path] = None,
    clock: Callable[[], float] = time.time,
    max_age: float = PLUGIN_FRESH_SECONDS,
) -> List[str]:
    """Change kinds a recently connected plugin said it can apply. Empty when stale."""
    state = _read_json(plugin_state_file(share_dir), None)
    if not isinstance(state, dict):
        return []
    try:
        age = clock() - float(state.get("last_seen") or 0)
    except (TypeError, ValueError):
        return []
    if age < 0 or age > max_age:
        return []
    return [item for item in state.get("capabilities") or [] if item in CHANGE_KINDS]


def plugin_can_apply(kind: str, **kwargs: Any) -> bool:
    return kind in plugin_capabilities(**kwargs)


def changes_for_plugin(
    *,
    share_dir: Optional[Path] = None,
    clock: Callable[[], float] = time.time,
) -> List[Change]:
    """Pending changes the plugin said it can apply and has not failed yet."""
    _touch_plugin(share_dir, clock)
    kinds = set(plugin_capabilities(share_dir=share_dir, clock=clock))
    return [
        item for item in load_pending(share_dir)
        if item.get("kind") in kinds and not item.get("plugin_failed")
    ]


def finish_plugin_change(
    change_id: str,
    ok: bool,
    *,
    error: Optional[str] = None,
    share_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """The plugin reports one change. Done: off the queue. Failed: stays pending for Steam closed."""
    if not isinstance(change_id, str) or not change_id:
        return {"id": change_id, "status": "missing"}
    if ok:
        taken = _take(change_id, share_dir)
        return {"id": change_id, "status": "applied" if taken is not None else "missing"}
    path = pending_file(share_dir)
    with _file_lock(path):
        changes = _load_unlocked(share_dir)
        for item in changes:
            if item.get("id") == change_id:
                item["plugin_failed"] = True
                item["plugin_error"] = str(error or "plugin reported a failure")
                _save_unlocked(changes, share_dir)
                return {"id": change_id, "status": "pending", "label": PENDING_LABEL}
    return {"id": change_id, "status": "missing"}


def check_luna_enable(wrapper_path: str, steam_root: Optional[Path] = None) -> None:
    """Raise LunaError when the plugin must not add the LunaTranslator option."""
    from .exceptions import LunaError
    from .luna import ensure_wrapper_for_option, luna_wrapper_path
    from .steam_launch_options import luna_unsupported_reason

    reason = luna_unsupported_reason(steam_root)
    if reason:
        raise LunaError(reason)
    if Path(wrapper_path) == luna_wrapper_path():
        ensure_wrapper_for_option(Path(wrapper_path))


def compute_launch_options(current: str, wrapper_path: str, enabled: bool) -> str:
    """The launch-option text VNPM would write, for the plugin to hand to SteamClient."""
    from .steam_launch_options import insert_wrapper, strip_wrapper

    wrapper = Path(wrapper_path)
    return insert_wrapper(current or "", wrapper) if enabled else strip_wrapper(current or "", wrapper)


def pending_status(
    *,
    steam_root: Optional[Path] = None,
    share_dir: Optional[Path] = None,
    clock: Callable[[], float] = time.time,
) -> Dict[str, Any]:
    changes = load_pending(share_dir)
    return {
        "steam_running": is_steam_running(steam_root=steam_root),
        "plugin_capabilities": plugin_capabilities(share_dir=share_dir, clock=clock),
        "label": PENDING_LABEL,
        "changes": [dict(item, description=describe_change(item)) for item in changes],
    }
