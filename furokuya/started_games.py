"""Tells which games run right now, and ends one.

Steam gives each game it starts a variable with the number it knows the game by. Every program of the
game inherits it, also one that a launcher opened before it ended. So a game counts as running for as
long as one of its programs is there, which Steam itself can miss. Wine's own services don't count:
they stay a moment longer and end by themselves.
"""

from __future__ import annotations

import logging
import os
import signal
import time
from typing import Dict, FrozenSet, List, Set

from . import wine_processes
from .steam_guard import STEAM_PROCESS_NAMES
from .wine_processes import Process

logger = logging.getLogger(__name__)

GAME_ID = "SteamGameId"
PATIENCE_SECONDS = 5.0  # so long a program has to end by itself before it is made to
_CLOSING_SECONDS = 1.0  # so long one that waited for the others has to end before it is asked to
_LOOK_SECONDS = 0.2
_WINESERVERS = frozenset({"wineserver", "wineserver64"})
# A game can open Steam, which then has the number of that game.
_NOT_A_GAME = STEAM_PROCESS_NAMES | {"steamwebhelper"}


def _programs() -> List[Process]:
    """Everything that belongs to a game from Steam. What Furokuya itself started, such as an installer, does not."""
    own = wine_processes.with_ancestors(os.getpid())
    return [
        process for process in wine_processes.having(GAME_ID)
        if process.variables.get(GAME_ID, "").isdigit() and process.pid not in own and wine_processes.MARKER not in process.variables and process.name not in _NOT_A_GAME
    ]


def running() -> FrozenSet[str]:
    """The numbers of the games that run, as ``steam_play.steam_game_id`` has them. Reads all processes, so not for the main thread."""
    return frozenset(process.variables[GAME_ID] for process in _programs() if not wine_processes.is_wine_service(process))


def _of(game_id: str) -> List[Process]:
    return [process for process in _programs() if process.variables[GAME_ID] == game_id]


def _last_ones(processes: List[Process]) -> List[Process]:
    """Those that wait for no other of them. A launch script, Proton or Steam's container ends by itself once the game has."""
    waiting: Set[int] = set()
    for process in processes:
        waiting |= wine_processes.with_ancestors(process.pid) - {process.pid}
    return [process for process in processes if process.pid not in waiting]


def _send(process: Process, number: signal.Signals) -> None:
    logger.info("Sending %s to %s (%s)", number.name, process.name, process.pid)
    try:
        os.kill(process.pid, number)
    except (ProcessLookupError, PermissionError) as exc:
        logger.info("%s did not get it: %s", process.name, exc)


def stop(game_id: str) -> List[str]:
    """End a game. Returns the names of its programs that are still there, usually none. Takes seconds.

    The game goes first, and what started it ends by itself then, as when the game is closed. Wine's server writes
    down what the game put into the registry when it ends, so it is never killed.
    """
    first = True
    last_since: Dict[int, float] = {}
    asked: Dict[int, float] = {}
    killed: Set[int] = set()
    only_wine_since = 0.0
    end = time.monotonic() + 4 * PATIENCE_SECONDS
    while True:
        processes, now = _of(game_id), time.monotonic()
        programs = [process for process in processes if not wine_processes.is_wine_service(process)]
        if not programs:
            return []
        if now >= end:
            logger.error("Could not stop: %s", ", ".join(f"{process.name} ({process.pid})" for process in processes))
            return wine_processes.names(programs)
        if now >= end - PATIENCE_SECONDS:  # for example a script that starts the game again and again
            for process in programs:
                _send(process, signal.SIGKILL)
            time.sleep(_LOOK_SECONDS)
            continue
        last = _last_ones(processes)
        last_since = {process.pid: last_since.get(process.pid, now) for process in last}
        for process in last:
            if wine_processes.is_wine_service(process):
                continue
            if process.pid not in asked:
                if first or now - last_since[process.pid] >= _CLOSING_SECONDS:
                    asked[process.pid] = now
                    _send(process, signal.SIGTERM)
            elif process.pid not in killed and now - asked[process.pid] >= PATIENCE_SECONDS:
                killed.add(process.pid)
                _send(process, signal.SIGKILL)
        if all(wine_processes.is_wine_service(process) for process in last):
            # Proton waits for Wine, and Wine for something that hangs. This is how "wineserver -k" ends all of it.
            only_wine_since = only_wine_since or now
            if now - only_wine_since >= PATIENCE_SECONDS:
                only_wine_since = now
                for process in processes:
                    if process.name in _WINESERVERS:
                        _send(process, signal.SIGINT)
        else:
            only_wine_since = 0.0
        first = False
        time.sleep(_LOOK_SECONDS)
