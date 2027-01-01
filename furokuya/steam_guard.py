"""Keep Furokuya's Steam config writes away from a running Steam client.

Steam keeps ``localconfig.vdf`` and ``shortcuts.vdf`` in memory and writes them
back when it exits, so a change Furokuya makes while Steam runs can be silently
undone. This module:

- tells whether the Steam client is running (``steam.pid`` checked against the
  live process table; the table is searched only when the number in the file
  cannot answer, as with the Flatpak, whose sandbox numbers its own processes);
- asks a running Steam to exit (``steam -shutdown``) and waits for it;
- keeps a queue of Steam changes that are pending until Steam is closed
  (Game Mode, where Steam always runs), applied the next time Furokuya runs with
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
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Mapping, NamedTuple, Optional, Sequence, Tuple

from . import novel_search, steam_paths
from .safe_write import atomic_write_text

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
KIND_PROTON = "proton_version"
KIND_STARTER = "starter_option"
KIND_ICON = "shortcut_icon"
KIND_EXE = "shortcut_exe"
CHANGE_KINDS: Tuple[str, ...] = (KIND_LUNA_OPTION, KIND_CLEAR_LUNA, KIND_ADD_SHORTCUT, KIND_REMOVE_SHORTCUT, KIND_PROTON, KIND_STARTER, KIND_ICON, KIND_EXE)
_OPTIONS = (KIND_LUNA_OPTION, KIND_STARTER)  # a wrapper in the launch options of one game

STEAM_RUNNING_MESSAGE = (
    "Steam is running. Steam rewrites its config files when it exits, so Furokuya "
    "did not change them. Exit Steam, then try again."
)
PENDING_LABEL = "pending until Steam is closed"
NO_ACCOUNT_RECORDED_MESSAGE = (
    "An older Furokuya queued this without noting the Steam account it is for, and more than one account uses Steam "
    "here, so it was not applied. Make the change again."
)
QUEUE_NO_ACCOUNT_MESSAGE = (
    "Furokuya could not tell which Steam account is in use, so the change was not queued. "
    "Log in to Steam with the account you play on, then try again."
)
READY, WAIT, UNKNOWN = "ready", "wait", "unknown"
# Failure notices kept until the user has seen them.
MAX_FAILURES = 20
STOPPED_WAITING_MESSAGE = "Stopped waiting, so nothing was changed. Steam was asked to exit and may still close."
# How long a change waits for another Furokuya that is working through the queue.
WRITER_WAIT_SECONDS = 60.0

Change = Dict[str, Any]
Handler = Callable[[Change], Tuple[bool, str]]


# ---------------------------------------------------------------- Steam process


class SteamClient(NamedTuple):
    """A live Steam client: its process id as this process sees it, and which install it is."""

    pid: int
    flatpak: bool


def steam_pid_files(home: Optional[Path] = None, steam_root: Optional[Path] = None) -> List[Path]:
    """Places the Steam client writes ``steam.pid`` (native and Flatpak)."""
    base = Path(home) if home is not None else Path.home()
    files = [
        base / ".steam" / "steam.pid",
        base / steam_paths.FLATPAK_APP / ".steam" / "steam.pid",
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
    return int(text) if text.isascii() and text.isdigit() and int(text) > 0 else None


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


def _is_flatpak_steam(pid: int, proc_root: Path) -> Optional[bool]:
    """Whether ``pid`` runs inside the Steam Flatpak. None when that cannot be told."""
    entry = proc_root / str(pid)
    try:
        cgroup: Optional[str] = (entry / "cgroup").read_text(encoding="utf-8", errors="replace")
    except OSError:
        cgroup = None
    if cgroup is not None and f"flatpak-{steam_paths.FLATPAK_APP.name}-" in cgroup:
        return True
    try:
        info = (entry / "root" / ".flatpak-info").read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        # The file is in every Flatpak sandbox, so this is no Flatpak at all.
        return None if cgroup is None else False
    except OSError:
        return None
    return f"name={steam_paths.FLATPAK_APP.name}" in info.splitlines()


def _sandbox_pid(pid: int, proc_root: Path) -> Optional[int]:
    """The id ``pid`` has in its own (innermost) pid namespace, from ``NSpid`` in its status."""
    try:
        status = (proc_root / str(pid) / "status").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for line in status.splitlines():
        if line.startswith("NSpid:"):
            ids = line.split()[1:]
            return int(ids[-1]) if ids and ids[-1].isdigit() else None
    return None


def _find_flatpak_steam(sandbox_pid: Optional[int], proc_root: Path) -> Optional[int]:
    """Host pid of the Steam client in the Flatpak sandbox, or None when there is none.

    The sandbox has process ids of its own, so the number in its ``steam.pid``
    says nothing in the host's process table. Any Steam process that belongs
    to the Flatpak counts, whatever its number. When the owner cannot be read,
    the number decides. Raises OSError when the process table cannot be listed.
    """
    for name in os.listdir(proc_root):
        if not name.isdigit() or not _pid_is_steam(int(name), proc_root):
            continue
        pid = int(name)
        owned = _is_flatpak_steam(pid, proc_root)
        if owned or (owned is None and sandbox_pid is not None and _sandbox_pid(pid, proc_root) == sandbox_pid):
            return pid
    return None


def _find_native_steam(proc_root: Path) -> Optional[int]:
    """Pid of any Steam client of this user outside the Flatpak. Raises OSError like the one above."""
    for name in os.listdir(proc_root):
        if not name.isdigit() or not _pid_is_steam(int(name), proc_root):
            continue
        try:
            mine = (proc_root / name).stat().st_uid == os.getuid()
        except OSError:
            continue
        if mine and _is_flatpak_steam(int(name), proc_root) is not True:
            return int(name)
    return None


def running_steam_clients(
    *,
    home: Optional[Path] = None,
    steam_root: Optional[Path] = None,
    proc_root: Optional[Path] = None,
) -> List[SteamClient]:
    """Every live Steam client that has a ``steam.pid`` file.

    A file left behind by a Steam that is gone does not count. A file that
    cannot be read or holds no number does not decide anything by itself: the
    process table is searched instead. When that cannot be listed either, the
    client counts as running (with pid 0), because a wrong "closed" would let
    Furokuya write files Steam overwrites later.
    """
    proc = Path(proc_root) if proc_root is not None else PROC_ROOT
    clients: List[SteamClient] = []
    for path in steam_pid_files(home, steam_root):
        if not os.path.lexists(path):
            continue
        flatpak_file = steam_paths.is_flatpak_root(path.parent)
        pid = _read_pid(path)
        found: Optional[SteamClient] = None
        if pid is not None and _pid_is_steam(pid, proc):
            owned = _is_flatpak_steam(pid, proc)
            found = SteamClient(pid, flatpak_file if owned is None else owned)
        elif flatpak_file or pid is None:
            try:
                other = _find_flatpak_steam(pid, proc) if flatpak_file else _find_native_steam(proc)
            except OSError as exc:
                logger.warning("Could not list the running programs (%s); taking Steam as running", exc)
                other = 0
            if other is not None:
                found = SteamClient(other, flatpak_file)
        if found is not None and found not in clients:
            clients.append(found)
    return clients


def is_steam_running(
    *,
    home: Optional[Path] = None,
    steam_root: Optional[Path] = None,
    proc_root: Optional[Path] = None,
) -> bool:
    """True when a live Steam client owns one of the ``steam.pid`` files, or that cannot be told."""
    return bool(running_steam_clients(home=home, steam_root=steam_root, proc_root=proc_root))


def is_game_mode() -> bool:
    from .steamos_helper import SteamOSHelper

    return SteamOSHelper.is_game_mode()


def steam_shutdown_command(flatpak: bool = False) -> Optional[List[str]]:
    """The command that asks the native or the Flatpak Steam to exit, or None when it is not installed."""
    if flatpak:
        program = shutil.which("flatpak")
        return [program, "run", steam_paths.FLATPAK_APP.name, "-shutdown"] if program else None
    steam = shutil.which("steam")
    return [steam, "-shutdown"] if steam else None


def shutdown_steam(
    *,
    timeout: float = 60.0,
    poll: float = 0.5,
    runner: Optional[Callable[..., Any]] = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    steam_root: Optional[Path] = None,
    stop: Optional[threading.Event] = None,
) -> Tuple[bool, str]:
    """Ask the Steam that is running to exit and wait until it has. Returns (stopped, message).

    Setting ``stop`` ends the wait. Steam cannot be asked back: it may still exit.
    """
    gave_up = stop.is_set if stop is not None else lambda: False
    pause = stop.wait if stop is not None else sleep
    clients = running_steam_clients(steam_root=steam_root)
    if not clients:
        return True, "Steam is not running."
    commands: List[List[str]] = []
    for flatpak in sorted({client.flatpak for client in clients}):
        command = steam_shutdown_command(flatpak)
        if command is None:
            name = "flatpak" if flatpak else "steam"
            return False, (
                f"Could not find the {name} command to ask Steam to exit. Exit Steam yourself, then try again."
            )
        commands.append(command)
    run = runner or subprocess.run
    for command in commands:
        if gave_up():
            return False, STOPPED_WAITING_MESSAGE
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
        if gave_up():
            return False, STOPPED_WAITING_MESSAGE
        if clock() >= deadline:
            return False, (
                f"Steam did not exit within {int(timeout)} seconds. Nothing was changed. "
                "It was asked to exit and may still close."
            )
        pause(poll)
    return True, "Steam has exited."


# ---------------------------------------------------------------- pending queue


def _share_dir(share_dir: Optional[Path]) -> Path:
    if share_dir is not None:
        return Path(share_dir)
    from .luna import furokuya_share_dir

    return furokuya_share_dir()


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
    atomic_write_text(path, json.dumps(data, indent=2))


class PendingQueueError(OSError):
    """The file with the waiting Steam changes exists but cannot be read, so it is not known what waits."""


class _Queue(NamedTuple):
    changes: List[Change]
    failed: List[Dict[str, Any]]


def _failure(what: str, error: str) -> Dict[str, Any]:
    return {"id": uuid.uuid4().hex, "change": what, "error": error, "failed_at": time.time()}


def _stored_change(item: Any) -> Change:
    """One entry of the file, checked like a new change. Raises ValueError when it cannot be used."""
    if not isinstance(item, dict):
        raise ValueError("not an object")
    entry = validate_change(item)
    entry_id, queued_at, error = item.get("id"), item.get("queued_at"), item.get("plugin_error")
    entry["id"] = entry_id if isinstance(entry_id, str) and entry_id else uuid.uuid4().hex
    entry["queued_at"] = queued_at if isinstance(queued_at, (int, float)) else 0
    entry["plugin_failed"] = bool(item.get("plugin_failed"))
    if entry["kind"] == KIND_ADD_SHORTCUT and "replace_exe" not in item:
        # An older version did not note which shortcut the user agreed to replace. No guess: ask again.
        entry["replace_same_name"] = False
    if error is not None:
        entry["plugin_error"] = str(error)
    return entry


def _set_aside(path: Path) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    aside = path.with_name(f"{path.name}.corrupt-{stamp}-{uuid.uuid4().hex[:6]}")
    os.replace(path, aside)
    return aside


def _load_unlocked(share_dir: Optional[Path]) -> _Queue:
    """The queue. The caller holds its lock, because damage found here is repaired in the file.

    A file that is not a queue at all is moved aside, and an entry that cannot
    be used is taken out. Both leave a failure notice, so the user is told.
    """
    path = pending_file(share_dir)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return _Queue([], [])
    except OSError as exc:
        raise PendingQueueError(f"Furokuya could not read the Steam changes that wait in {path} ({exc}).") from exc
    try:
        data = json.loads(raw)
        items, notices = data["changes"], data.get("failed")
        if not isinstance(items, list):
            raise TypeError("changes is not a list")
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
        logger.error("Damaged %s: %s", path, exc)
        try:
            aside = _set_aside(path)
        except OSError as error:
            raise PendingQueueError(f"The Steam changes that wait in {path} are damaged ({error}).") from error
        queue = _Queue([], [_failure(
            "Steam changes that were waiting",
            f"The list was damaged and was moved to {aside}. Make the changes again that are missing in Steam.",
        )])
        _save_unlocked(queue, share_dir)
        return queue

    queue = _Queue([], [
        item for item in notices if isinstance(item, dict)
        and all(isinstance(item.get(key), str) for key in ("id", "change", "error"))
    ] if isinstance(notices, list) else [])
    for item in items:
        try:
            queue.changes.append(_stored_change(item))
        except (ValueError, TypeError) as exc:
            logger.error("Dropped a waiting Steam change that cannot be used: %s", exc)
            kind = item.get("kind") if isinstance(item, dict) else None
            queue.failed.append(_failure(
                describe_change(item) if kind in CHANGE_KINDS else "A Steam change that was waiting",
                f"Furokuya could not read it ({exc}) and dropped it. Make the change again.",
            ))
    if len(queue.changes) != len(items):
        _save_unlocked(queue, share_dir)
    return queue


def _save_unlocked(queue: _Queue, share_dir: Optional[Path]) -> None:
    _write_json(
        pending_file(share_dir), {"version": 1, "changes": queue.changes, "failed": queue.failed[-MAX_FAILURES:]}
    )


def _load_queue(share_dir: Optional[Path]) -> _Queue:
    path = pending_file(share_dir)
    if not os.path.lexists(path):
        return _Queue([], [])
    with _file_lock(path):
        return _load_unlocked(share_dir)


def load_pending(share_dir: Optional[Path] = None) -> List[Change]:
    """The waiting changes, oldest first. Raises PendingQueueError (an OSError) when they cannot be read."""
    return _load_queue(share_dir).changes


def load_failures(share_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    """What went wrong with waiting changes and was not shown yet: ``id``, ``change`` and ``error``."""
    return _load_queue(share_dir).failed


def dismiss_failures(ids: Sequence[str], share_dir: Optional[Path] = None) -> int:
    """Forget failures the user has seen. Returns how many there were."""
    path = pending_file(share_dir)
    if not os.path.lexists(path):
        return 0
    with _file_lock(path):
        queue = _load_unlocked(share_dir)
        kept = [item for item in queue.failed if item["id"] not in ids]
        if len(kept) != len(queue.failed):
            _save_unlocked(_Queue(queue.changes, kept), share_dir)
        return len(queue.failed) - len(kept)


def needs_account(change: Mapping[str, Any]) -> bool:
    """True for a change to one account's profile. Removing LunaTranslator's option covers every profile."""
    kind = change.get("kind")
    return kind in (KIND_ADD_SHORTCUT, KIND_REMOVE_SHORTCUT, KIND_ICON, KIND_EXE) or (
        kind in _OPTIONS and bool(change.get("enabled"))
    )


def validate_change(change: Mapping[str, Any]) -> Change:
    """Normalise a change record. Raises ValueError for a bad kind or field.

    ``account`` (the Steam account it is for) and ``steam_root`` are None in a
    change queued by a Furokuya that did not record them yet.
    """
    entry = _validate_fields(change)
    if needs_account(entry):
        account, root = change.get("account"), change.get("steam_root")
        entry["account"] = str(account) if account is not None and _is_number(str(account)) else None
        entry["steam_root"] = root if isinstance(root, str) and root else None
    return entry


def _validate_fields(change: Mapping[str, Any]) -> Change:
    kind = change.get("kind")
    if kind in _OPTIONS:
        app_id = str(change.get("app_id") or "")
        if not _is_number(app_id):
            raise ValueError(f"{kind} needs a numeric app_id")
        named = {"app_name": _required_text(change, "app_name")} if kind == KIND_STARTER else {}
        return {
            "kind": kind,
            **named,
            "app_id": app_id,
            "enabled": bool(change.get("enabled")),
            "is_non_steam": bool(change.get("is_non_steam")),
            "wrapper_path": _required_text(change, "wrapper_path"),
        }
    if kind == KIND_CLEAR_LUNA:
        return {"kind": kind, "wrapper_path": _required_text(change, "wrapper_path")}
    if kind == KIND_ADD_SHORTCUT:
        replaced_exe, replaced_id = change.get("replace_exe"), change.get("replace_appid_32")
        return {
            "kind": kind,
            "game_path": _required_text(change, "game_path"),
            "app_name": _required_text(change, "app_name"),
            "replace_same_name": bool(change.get("replace_same_name")),
            # The shortcut the user was shown and agreed to replace.
            "replace_exe": replaced_exe if isinstance(replaced_exe, str) else None,
            "replace_appid_32": int(replaced_id) if replaced_id is not None and _is_number(str(replaced_id)) else None,
            "novel": novel_search.usable(change.get("novel")),  # that the user chose
            # Whether the user marked it as needing no patch. None says nothing about it.
            "no_patch": change["no_patch"] if isinstance(change.get("no_patch"), bool) else None,
            # Whether Steam should hide it in its library. None leaves that as it is.
            "hide": change["hide"] if isinstance(change.get("hide"), bool) else None,
        }
    if kind == KIND_REMOVE_SHORTCUT:
        raw_id = change.get("appid_32")
        appid_32 = int(raw_id) if raw_id is not None and _is_number(str(raw_id)) else None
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
    if kind == KIND_PROTON:
        app_id, tool = str(change.get("app_id") or ""), change.get("tool")
        if not _is_number(app_id) or not isinstance(tool, str):
            raise ValueError("proton_version needs a numeric app_id and a tool")
        return {"kind": kind, "app_id": app_id, "tool": tool, "app_name": _required_text(change, "app_name")}
    if kind == KIND_ICON:
        app_id = str(change.get("appid_32") or "")
        if not _is_number(app_id):
            raise ValueError("shortcut_icon needs a numeric appid_32")
        return {"kind": kind, "appid_32": int(app_id), "app_name": _required_text(change, "app_name")}
    if kind == KIND_EXE:
        app_id = str(change.get("appid_32") or "")
        if not _is_number(app_id):
            raise ValueError("shortcut_exe needs a numeric appid_32")
        return {
            "kind": kind, "appid_32": int(app_id), "app_name": _required_text(change, "app_name"),
            "exe_path": _required_text(change, "exe_path"),  # that the shortcut starts until then
            "new_exe": _required_text(change, "new_exe"),
        }
    raise ValueError(f"unknown Steam change kind: {kind!r}")


def _is_number(text: str) -> bool:
    return text.isascii() and text.isdigit()  # isdigit alone also takes characters int() refuses


def _required_text(change: Mapping[str, Any], key: str) -> str:
    value = change.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{change.get('kind')} needs {key}")
    return value


def _account_overlaps(a: Change, b: Change) -> bool:
    """False only when both changes are for one account each, and not the same one."""
    first, second = a.get("account"), b.get("account")
    return first is None or second is None or first == second


def _replaces(new: Change, old: Change) -> bool:
    """True when ``new`` makes ``old`` pointless, so only ``new`` has to wait.

    Switching LunaTranslator off covers every profile. Switching it on for one
    account does not undo a waiting "off" for the others, so both stay.
    """
    if new["kind"] != old["kind"] or not _account_overlaps(new, old):
        return False
    if new["kind"] in _OPTIONS:
        return (new["app_id"], new["is_non_steam"]) == (old["app_id"], old["is_non_steam"]) and (
            old["enabled"] or not new["enabled"]
        )
    if new["kind"] == KIND_CLEAR_LUNA:
        return new["wrapper_path"] == old["wrapper_path"]
    if new["kind"] == KIND_ADD_SHORTCUT:
        return new["game_path"] == old["game_path"]
    if new["kind"] == KIND_PROTON:
        return new["app_id"] == old["app_id"]
    if new["kind"] in (KIND_ICON, KIND_EXE):
        return new["appid_32"] == old["appid_32"]
    # remove_shortcut: the same stable key, never the name alone
    return (new["appid_32"], new["exe_path"]) == (old["appid_32"], old["exe_path"])


def _supersedes(new: Change, old: Change) -> bool:
    """True when an older waiting change must not be applied any more after ``new`` was: it would undo it."""
    if new["kind"] == KIND_CLEAR_LUNA and old["kind"] == KIND_LUNA_OPTION:
        return new["wrapper_path"] == old["wrapper_path"]
    return _replaces(new, old)


def _same_shortcut(a: Change, b: Change) -> bool:
    """True when two shortcut changes may be about one shortcut. In doubt they are."""
    if a["app_name"] == b["app_name"]:
        return True
    for key in ("game_path", "appid_32", "exe_path"):
        if a.get(key) is not None and a.get(key) == b.get(key):
            return True
    return any(
        Path(remove["exe_path"]).is_relative_to(add["game_path"])
        for add, remove in ((a, b), (b, a)) if add.get("game_path") and remove.get("exe_path")
    )


def shortcut_waits(change: Mapping[str, Any], share_dir: Optional[Path] = None) -> bool:
    """True when a waiting change may be about the shortcut ``change`` is about: applied later, it would undo it.

    One that ``change`` replaces undoes nothing. ``drop_replaced`` takes it out of the queue.
    """
    entry = validate_change(change)
    return any(
        item["kind"] in (KIND_ADD_SHORTCUT, KIND_REMOVE_SHORTCUT) and _same_shortcut(entry, item)
        and not _replaces(entry, item)
        for item in load_pending(share_dir)
    )


def drop_replaced(change: Mapping[str, Any], share_dir: Optional[Path] = None) -> int:
    """The running Steam made ``change``, so an older one for the same that waits has nothing left to do."""
    entry = validate_change(change)
    return _drop_where(lambda item: _replaces(entry, item), share_dir)


def _must_stay_in_order(a: Change, b: Change) -> bool:
    """True when applying two changes the other way round could end differently."""
    if KIND_PROTON in (a["kind"], b["kind"]):
        return a["kind"] == b["kind"] and a["app_id"] == b["app_id"]
    if not _account_overlaps(a, b):
        return False
    luna = [item for item in (a, b) if item["kind"] in (*_OPTIONS, KIND_CLEAR_LUNA)]
    if not luna:
        return _same_shortcut(a, b)
    if len(luna) == 2:
        return KIND_CLEAR_LUNA in (a["kind"], b["kind"]) or a["app_id"] == b["app_id"]
    option, other = (a, b) if luna[0] is a else (b, a)
    if not option.get("is_non_steam"):
        return False
    return other["kind"] == KIND_ADD_SHORTCUT or other["appid_32"] in (None, int(option["app_id"]))


def _profile_count(steam_root: Optional[Path]) -> int:
    return len(steam_paths.userdata_dirs(steam_root, all_roots=True))


def _account_name(steam_root: Optional[Path], account: str) -> str:
    """How the user knows the account: its profile name, or the number of its folder."""
    for steam_id, info in (steam_paths.read_login_users(steam_root) if steam_root is not None else {}).items():
        if steam_paths.account_id_from_steam_id(steam_id) == account:
            return str(info.get("personaname") or info.get("accountname") or account)
    return account


def _account_status(change: Change, steam_root: Optional[Path]) -> Tuple[str, str]:
    """``(READY, "")``, ``(WAIT, why)`` or ``(UNKNOWN, why)`` for the account in use now."""
    if not needs_account(change):
        return READY, ""
    root = steam_root if steam_root is not None else steam_paths.resolve_steam_root()
    account = change.get("account")
    if account is None:
        # No guess when there is only one profile it can be about.
        return (READY, "") if _profile_count(root) <= 1 else (UNKNOWN, NO_ACCOUNT_RECORDED_MESSAGE)
    made_for = change.get("steam_root")
    if made_for and (root is None or os.path.realpath(made_for) != os.path.realpath(root)):
        return WAIT, f"It is for the Steam installed in {made_for}, and that one is not in use."
    if steam_paths.active_account_id(root) != account:
        return WAIT, f"It waits until the Steam account '{_account_name(root, account)}' is in use again."
    return READY, ""


def queue_change(
    change: Mapping[str, Any],
    *,
    steam_root: Optional[Path] = None,
    share_dir: Optional[Path] = None,
    clock: Callable[[], float] = time.time,
) -> Change:
    """Add a change that waits until Steam is closed. A newer change for the same target replaces the older one.

    A change to one profile notes the account that is in use now and is applied
    only when that account is in use. Raises ValueError when several accounts
    use Steam and it is not known which one this is.
    """
    entry = validate_change(change)
    if needs_account(entry) and entry["account"] is None:
        root = steam_root if steam_root is not None else steam_paths.resolve_steam_root()
        entry["account"] = steam_paths.active_account_id(root)
        entry["steam_root"] = str(root) if root is not None else None
        if entry["account"] is None and _profile_count(root) > 1:
            raise ValueError(QUEUE_NO_ACCOUNT_MESSAGE)
    entry["id"] = uuid.uuid4().hex
    entry["queued_at"] = clock()
    entry["plugin_failed"] = False
    path = pending_file(share_dir)
    with _file_lock(path):
        queue = _load_unlocked(share_dir)
        changes = [item for item in queue.changes if not _replaces(entry, item)]
        _save_unlocked(_Queue([*changes, entry], queue.failed), share_dir)
    return entry


def _drop_where(unwanted: Callable[[Change], bool], share_dir: Optional[Path]) -> int:
    path = pending_file(share_dir)
    if not os.path.lexists(path):
        return 0
    with _file_lock(path):
        queue = _load_unlocked(share_dir)
        kept = [item for item in queue.changes if not unwanted(item)]
        if len(kept) != len(queue.changes):
            _save_unlocked(_Queue(kept, queue.failed), share_dir)
    return len(queue.changes) - len(kept)


def drop_pending_luna_enables(share_dir: Optional[Path] = None) -> int:
    """Forget queued changes that would add the LunaTranslator option (it is being removed)."""
    return _drop_where(lambda item: item.get("kind") == KIND_LUNA_OPTION and bool(item.get("enabled")), share_dir)


def drop_pending_proton(app_id: str, share_dir: Optional[Path] = None) -> int:
    """Forget what waits for the Proton version of this game: it was changed another way."""
    return _drop_where(lambda item: item["kind"] == KIND_PROTON and item["app_id"] == app_id, share_dir)


def pending_proton(app_id: str, share_dir: Optional[Path] = None) -> Optional[str]:
    """The tool this game gets once Steam is closed ("": Steam's choice), or None when nothing waits."""
    waiting = [item["tool"] for item in load_pending(share_dir) if item["kind"] == KIND_PROTON and item["app_id"] == app_id]
    return waiting[-1] if waiting else None


def drop_pending_starter(app_id: str, share_dir: Optional[Path] = None) -> int:
    """Forget what waits for Furokuya's starter in the launch options of this game."""
    return _drop_where(lambda item: item["kind"] == KIND_STARTER and item["app_id"] == app_id, share_dir)


def pending_starter(app_id: str, share_dir: Optional[Path] = None) -> Optional[bool]:
    """Whether the launch options name Furokuya's starter once Steam is closed, or None when nothing waits."""
    waiting = [item["enabled"] for item in load_pending(share_dir) if item["kind"] == KIND_STARTER and item["app_id"] == app_id]
    return waiting[-1] if waiting else None


def drop_pending_exe(app_id: int, share_dir: Optional[Path] = None) -> int:
    """Forget that this shortcut was to start another program."""
    return _drop_where(lambda item: item["kind"] == KIND_EXE and item["appid_32"] == app_id, share_dir)


def pending_exe(app_id: int, share_dir: Optional[Path] = None) -> Optional[str]:
    """The program this shortcut starts once Steam is closed, or None when nothing waits."""
    waiting = [item["new_exe"] for item in load_pending(share_dir) if item["kind"] == KIND_EXE and item["appid_32"] == app_id]
    return waiting[-1] if waiting else None


def withdraw_change(change_id: str, share_dir: Optional[Path] = None) -> bool:
    """Take back a queued change whose action did not go ahead."""
    return _drop_where(lambda item: item.get("id") == change_id, share_dir) > 0


def pending_for_app(app_id: str, *, old_app_id: str = "", share_dir: Optional[Path] = None) -> List[Change]:
    """Waiting LunaTranslator changes for one app, without those another Steam account made.

    ``old_app_id`` is the id an older Furokuya used for the same shortcut.
    """
    return [
        item for item in load_pending(share_dir)
        if item["kind"] == KIND_LUNA_OPTION and item["app_id"] in (str(app_id), old_app_id)
        and _account_status(item, Path(item["steam_root"]) if item.get("steam_root") else None)[0] != WAIT
    ]


def is_temporary_failure(message: str) -> bool:
    """True for a failed write that is worth trying again as it is, so the change must keep waiting."""
    from .steam_files import FILE_CHANGED_MESSAGE

    return STEAM_RUNNING_MESSAGE in message or FILE_CHANGED_MESSAGE in message


def _fail(change: Change, error: str, share_dir: Optional[Path]) -> None:
    """Take a change that failed for good off the queue and leave a notice, in one step."""
    path = pending_file(share_dir)
    with _file_lock(path):
        queue = _load_unlocked(share_dir)
        kept = [item for item in queue.changes if item["id"] != change["id"]]
        if len(kept) != len(queue.changes):
            notice = {**_failure(describe_change(change), error), "id": change["id"]}
            _save_unlocked(_Queue(kept, [*queue.failed, notice]), share_dir)


def _done(change_id: str, share_dir: Optional[Path]) -> Optional[Change]:
    """Take an applied change off the queue, with the older ones it supersedes (they wait for another account)."""
    path = pending_file(share_dir)
    with _file_lock(path):
        queue = _load_unlocked(share_dir)
        for index, item in enumerate(queue.changes):
            if item["id"] == change_id:
                older = [old for old in queue.changes[:index] if not _supersedes(item, old)]
                _save_unlocked(_Queue([*older, *queue.changes[index + 1:]], queue.failed), share_dir)
                return item
    return None


# ---------------------------------------------------------------- apply with Steam closed


def default_handlers(
    steam_root: Optional[Path] = None,
    non_steam_manager: Optional[Callable[[], Any]] = None,
) -> Dict[str, Handler]:
    """Writers for each change kind. ``non_steam_manager`` builds a NonSteamManager on first use."""
    from .luna import ensure_wrapper_for_option
    from .shortcuts_vdf import ShortcutRef
    from .steam_launch_options import apply_launch_wrapper, apply_luna_launch_option, clear_luna_launch_options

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
        exe = change.get("replace_exe")
        target = ShortcutRef(exe, change.get("replace_appid_32")) if exe is not None else None
        ok, message, _appid = _manager().register_non_steam_game(
            Path(change["game_path"]),
            change["app_name"],
            replace_same_name=bool(change.get("replace_same_name")),
            replace_target=target,
            novel=change.get("novel"),
            no_patch=change.get("no_patch"),
            hide=change.get("hide"),
        )
        return bool(ok), str(message)

    def _remove(change: Change) -> Tuple[bool, str]:
        ok, message = _manager().remove_non_steam_game(
            change["app_name"],
            appid_32=change.get("appid_32"),
            exe_path=change.get("exe_path"),
            missing_ok=True,
        )
        return bool(ok), str(message)

    def _icon(change: Change) -> Tuple[bool, str]:
        return _manager().write_icon(change["appid_32"])

    def _exe(change: Change) -> Tuple[bool, str]:
        return _manager().change_exe(change["appid_32"], Path(change["new_exe"]), change["exe_path"])

    def _proton(change: Change) -> Tuple[bool, str]:
        from . import steam_compat

        root = steam_root if steam_root is not None else steam_paths.resolve_steam_root()
        if root is None:
            return False, "Steam was not found."
        steam_compat.write(root, change["app_id"], change["tool"])
        return True, "The Proton version was changed."

    def _starter(change: Change) -> Tuple[bool, str]:
        from . import game_starter

        result = apply_launch_wrapper(
            change["app_id"], bool(change["enabled"]), wrapper_path=Path(change["wrapper_path"]),
            is_non_steam=bool(change["is_non_steam"]), steam_root=steam_root, prepare=game_starter.ensure, what="Furokuya",
        )
        return bool(result.get("success")), str(result.get("message") or "")

    return {
        KIND_LUNA_OPTION: _luna_option,
        KIND_CLEAR_LUNA: _clear,
        KIND_ADD_SHORTCUT: _add,
        KIND_REMOVE_SHORTCUT: _remove,
        KIND_PROTON: _proton,
        KIND_STARTER: _starter,
        KIND_ICON: _icon,
        KIND_EXE: _exe,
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
    if kind == KIND_ICON:
        return f"Change the icon of '{change.get('app_name')}'"
    if kind == KIND_EXE:
        return f"Start '{change.get('app_name')}' with {Path(str(change.get('new_exe'))).name}"
    if kind == KIND_PROTON:
        from .proton_builds import shown_name

        return f"Set the Proton version of '{change.get('app_name')}' to {shown_name(str(change.get('tool'))) or 'the choice of Steam'}"
    if kind == KIND_STARTER:
        return f"{'Use' if change.get('enabled') else 'Remove'} Furokuya's start settings for '{change.get('app_name')}'"
    return str(kind)


def _try_change(change: Change, table: Mapping[str, Handler]) -> Tuple[bool, str]:
    handler = table.get(str(change["kind"]))
    if handler is None:
        return False, "no handler"
    try:
        return handler(change)
    except Exception as exc:
        logger.error("Pending Steam change %s failed: %s", change["id"], exc, exc_info=True)
        return False, str(exc) or type(exc).__name__


@contextmanager
def _writers_turn(share_dir: Optional[Path], wait: float = 0.0) -> Iterator[bool]:
    """Only one Furokuya works through the queue, or writes a newer change, at a time. False when ``wait`` ran out."""
    path = pending_file(share_dir)
    lock = path.with_name(path.name + ".apply")
    deadline = time.monotonic() + wait
    while True:
        with _file_lock(lock, blocking=False) as acquired:
            if acquired:
                yield True
                return
        if time.monotonic() >= deadline:
            yield False
            return
        time.sleep(0.1)


def _new_summary() -> Dict[str, Any]:
    return {"applied": [], "failed": [], "waiting": [], "pending": 0, "steam_running": False, "busy": False}


def apply_pending_changes(
    *,
    steam_root: Optional[Path] = None,
    handlers: Optional[Mapping[str, Handler]] = None,
    share_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Apply every pending change in order, but only while Steam is closed.

    A change leaves the queue once it is applied. A crash before that only
    means it is applied again, which changes nothing. One that fails for good
    is in ``failed``, is not tried again, and leaves a notice for the user
    (``load_failures``). When Steam is started or a file keeps changing, that
    change and the ones after it stay pending. A change for another account
    waits for that account. ``waiting`` says why.
    """
    summary = _new_summary()
    if not load_pending(share_dir):
        return summary
    if is_steam_running(steam_root=steam_root):
        summary["steam_running"] = True
        summary["pending"] = len(load_pending(share_dir))
        return summary
    with _writers_turn(share_dir) as mine:
        if mine:
            return _apply_in_order(steam_root, handlers, share_dir)
    summary["busy"] = True
    summary["pending"] = len(load_pending(share_dir))
    return summary


def changes_ready(steam_root: Optional[Path] = None, share_dir: Optional[Path] = None) -> bool:
    """True when apply_pending_changes has something to do now. Cheap when nothing waits."""
    return any(
        _account_status(change, steam_root)[0] != WAIT for change in load_pending(share_dir)
    ) and not is_steam_running(steam_root=steam_root)


def _apply_in_order(
    steam_root: Optional[Path], handlers: Optional[Mapping[str, Handler]], share_dir: Optional[Path]
) -> Dict[str, Any]:
    summary = _new_summary()
    table = dict(handlers) if handlers is not None else default_handlers(steam_root)
    for change in load_pending(share_dir):
        if is_steam_running(steam_root=steam_root):
            summary["steam_running"] = True
            break
        if all(item["id"] != change["id"] for item in load_pending(share_dir)):
            continue  # withdrawn or replaced meanwhile
        state, reason = _account_status(change, steam_root)
        if state == WAIT:
            summary["waiting"].append({"id": change["id"], "change": describe_change(change), "reason": reason})
            continue
        ok, message = _try_change(change, table) if state == READY else (False, reason)
        record = {"id": change["id"], "change": describe_change(change), "message": message}
        if ok:
            _done(change["id"], share_dir)
            summary["applied"].append(record)
        elif is_temporary_failure(message):
            summary["steam_running"] = STEAM_RUNNING_MESSAGE in message
            summary["waiting"].append({"id": change["id"], "change": record["change"], "reason": message})
            break
        else:
            record["error"] = message
            _fail(change, message, share_dir)
            summary["failed"].append(record)
    summary["pending"] = len(load_pending(share_dir))
    return summary


def write_in_order(
    change: Mapping[str, Any],
    write: Callable[[], bool],
    *,
    steam_root: Optional[Path] = None,
    handlers: Optional[Mapping[str, Handler]] = None,
    share_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Run ``write``, which makes ``change`` right now, after everything that was queued before it.

    Without this an older waiting change would be applied later and undo the
    newer one. Older changes for another account stay in the queue, except the
    ones ``change`` makes pointless; those are dropped once ``write`` returned
    True. Returns the summary of the older changes, like
    ``apply_pending_changes``. Raises SteamFileError, without running
    ``write``, when the older ones cannot be applied now.
    """
    from .exceptions import SteamFileError

    entry = validate_change(change)
    root = steam_root if steam_root is not None else steam_paths.resolve_steam_root()
    if needs_account(entry):
        entry["account"] = steam_paths.active_account_id(root)
    with _writers_turn(share_dir, WRITER_WAIT_SECONDS) as mine:
        if not mine:
            raise SteamFileError("Furokuya is still working on earlier Steam changes. Try again in a moment.")
        summary = _apply_in_order(steam_root, handlers, share_dir)
        for item in summary["waiting"]:
            if is_temporary_failure(item["reason"]):
                raise SteamFileError(item["reason"])
        older = {item["id"] for item in load_pending(share_dir)}
        if write():
            _drop_where(lambda item: item["id"] in older and _supersedes(entry, item), share_dir)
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
    steam_root: Optional[Path] = None,
    share_dir: Optional[Path] = None,
    clock: Callable[[], float] = time.time,
) -> List[Change]:
    """Pending changes for the account in use that the plugin said it can apply and has not failed yet.

    A change is held back while an older one it could conflict with has to
    wait for Steam to be closed: that one would undo it later.
    """
    _touch_plugin(share_dir, clock)
    kinds = set(plugin_capabilities(share_dir=share_dir, clock=clock))
    offered: List[Change] = []
    held: List[Change] = []
    for item in load_pending(share_dir):
        possible = (
            item["kind"] in kinds and not item["plugin_failed"] and _account_status(item, steam_root)[0] == READY
            and not any(_must_stay_in_order(old, item) for old in held)
        )
        (offered if possible else held).append(item)
    return offered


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
        applied = _done(change_id, share_dir)
        return {"id": change_id, "status": "applied" if applied is not None else "missing"}
    path = pending_file(share_dir)
    with _file_lock(path):
        queue = _load_unlocked(share_dir)
        for item in queue.changes:
            if item.get("id") == change_id:
                item["plugin_failed"] = True
                item["plugin_error"] = str(error or "plugin reported a failure")
                _save_unlocked(queue, share_dir)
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
    """The launch-option text Furokuya would write, for the plugin to hand to SteamClient."""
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
        "changes": [
            dict(item, description=describe_change(item), waiting_for=_account_status(item, steam_root)[1] or None)
            for item in changes
        ],
        "failed": load_failures(share_dir),
    }
