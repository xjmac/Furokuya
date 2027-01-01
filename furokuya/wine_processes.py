"""Finds the programs in a Proton prefix, and tells the ones Furokuya started from all others.

Furokuya gives an installer a variable with a value of its own. Every program the
installer starts inherits it, also one that outlives its parent or leaves the
process group. 7z and innoextract get one too.
"""

import atexit
import contextlib
import logging
import os
import signal
import time
import uuid
from pathlib import Path
from typing import Dict, Iterator, List, NamedTuple, Optional, Set, Tuple

from . import running_game

logger = logging.getLogger(__name__)

MARKER = "FUROKUYA_RUN"
# Wine starts these itself, and they end on their own after the last program.
_WINE_SERVICES = frozenset({
    "wineserver", "wineserver64", "services.exe", "winedevice.exe", "plugplay.exe", "explorer.exe",
    "svchost.exe", "rpcss.exe", "wineboot.exe", "conhost.exe", "tabtip.exe", "start.exe",
})


class Process(NamedTuple):
    pid: int
    name: str
    group: int
    variables: Dict[str, str]


_running: Set[str] = set()


@contextlib.contextmanager
def tracked_run() -> Iterator[str]:
    """A marker for one program Furokuya starts in a session of its own.

    Such a program does not get the signals Furokuya gets from a terminal, so it
    would go on when Furokuya ends before it. It is ended then as well.
    """
    marker = uuid.uuid4().hex
    _running.add(marker)
    try:
        yield marker
    finally:
        _running.discard(marker)


@atexit.register
def _end_runs() -> None:
    for marker in list(_running):
        kill_marked(marker)


def _read(pid: str, having: Tuple[str, ...] = ()) -> Optional[Process]:
    folder = running_game.PROC_ROOT / pid
    try:
        # "pid (name) state parent group ...": the name can hold spaces and brackets.
        head, _, tail = (folder / "stat").read_text(encoding="utf-8", errors="replace").rpartition(")")
        fields = tail.split()
        if fields[0] in ("Z", "X"):
            return None  # it has ended
        raw = (folder / "environ").read_bytes()
        if having and not any(b"%s=" % os.fsencode(name) in raw for name in having):
            return None
        group = int(fields[2])
    except (OSError, IndexError, ValueError):
        return None  # it has just ended, or belongs to somebody else
    variables = {}
    for item in raw.split(b"\0"):
        key, equals, value = item.partition(b"=")
        if equals:
            variables[os.fsdecode(key)] = os.fsdecode(value)
    return Process(int(pid), head.partition("(")[2], group, variables)


def _all(having: Tuple[str, ...] = ()) -> Iterator[Process]:
    try:
        pids = [name for name in os.listdir(running_game.PROC_ROOT) if name.isdigit()]
    except OSError:
        return
    for pid in pids:
        process = _read(pid, having) if int(pid) != os.getpid() else None
        if process is not None:
            yield process


def with_marker(marker: str) -> List[Process]:
    """The programs of the run that got ``marker``."""
    return with_variable(MARKER, marker)


def with_variable(name: str, value: str) -> List[Process]:
    """The programs that were started with this variable, or inherited it."""
    return [process for process in _all() if process.variables.get(name) == value]


def having(*names_: str) -> Iterator[Process]:
    """The programs that have one of these variables. Much quicker than a look at the variables of all."""
    return _all(names_)


def is_wine_service(process: Process) -> bool:
    """Whether Wine started it itself. It ends by itself after the last program."""
    return process.name.lower() in _WINE_SERVICES


def others_in_prefix(compatdata: Path, marker: str = "") -> List[Process]:
    """Programs that use the prefix in ``compatdata`` and are not of the run ``marker``."""
    folder = os.path.realpath(compatdata)
    own = with_ancestors(os.getpid())
    found = []
    for process in _all():
        if process.pid in own or (marker and process.variables.get(MARKER) == marker):
            continue
        steam_folder = process.variables.get("STEAM_COMPAT_DATA_PATH", "")
        prefix = process.variables.get("WINEPREFIX", "")
        if (steam_folder and os.path.realpath(steam_folder) == folder) or (
            prefix and os.path.realpath(prefix) == os.path.join(folder, "pfx")
        ):
            found.append(process)
    return found


def with_ancestors(pid: int) -> Set[int]:
    """This program and all that led to it. Furokuya may itself have been started from a shell or a game with such variables."""
    found: Set[int] = set()
    while pid > 1 and pid not in found:
        found.add(pid)
        try:
            text = (running_game.PROC_ROOT / str(pid) / "stat").read_text(encoding="utf-8", errors="replace")
            pid = int(text.rpartition(")")[2].split()[1])
        except (OSError, IndexError, ValueError):
            break
    return found


def names(processes: List[Process]) -> List[str]:
    """Names for a message, without the services of Wine unless there is nothing else."""
    every = {process.name for process in processes}
    return sorted({name for name in every if name.lower() not in _WINE_SERVICES} or every)


def kill_marked(marker: str) -> None:
    """End the programs of a run, also ones that start while this looks for them."""
    for _attempt in range(20):
        processes = with_marker(marker)
        if not processes:
            return
        for process in processes:
            try:
                os.kill(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        time.sleep(0.05)
    logger.error("Could not stop: %s", names(with_marker(marker)))
