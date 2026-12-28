"""Looks through the folders the user named for games that are not in Steam yet. It only reads."""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any, Collection, Dict, Iterator, List, Mapping, NamedTuple, Optional, Sequence

from .game_files import made_with_engine, starting_files
from .places import SeenFolder, walk_folders

SECONDS = 90.0  # a folder on a slow network drive must not keep the page waiting for ever
MOST_FOLDERS = 20_000
DEPTH = 4
# A folder inside the one of the game, which says nothing about it.
_INNER = frozenset({"game", "bin", "app", "windows", "win", "win32", "win64", "x64", "x86"})


class FoundGame(NamedTuple):
    folder: Path  # what the game is known by, also when the answers of the user are stored
    root: Path  # the folder of the user it is in
    files: List[Path]  # that may start it: one, or several that look equally good


def in_steam(games: Mapping[str, Mapping[str, Any]]) -> set[str]:
    """The folders of the games from Steam, and the programs of the shortcuts: one may be loose among other games."""
    paths = (game.get("exe_path" if game.get("is_non_steam") else "path") for game in games.values())
    return {os.path.realpath(path) for path in paths if path}


def _is_known(folder: Path, known: Collection[str]) -> bool:
    here = os.path.realpath(folder)
    return any(path == here or path.startswith(here + os.sep) or here.startswith(path + os.sep) for path in known)


def find_games(
    roots: Sequence[Path], known: Collection[str], answers: Mapping[str, Mapping[str, Any]], stop: threading.Event
) -> Iterator[FoundGame]:
    """The games below ``roots``. ``known`` is from ``in_steam``, and ``answers`` are what the user said about folders before."""
    found: set[Path] = set()

    def files_of(seen: SeenFolder) -> List[str]:
        files = starting_files(seen.path.name, seen.files, seen.folders)
        if files and seen.depth == 0:
            # Loose programs in a folder full of games are no game, but the user may have named the folder of one.
            beside = {name.lower() for name in (*seen.files, *seen.folders)}
            return [name for name in files if made_with_engine(name, beside)]
        return files

    for seen in walk_folders(
        roots, stop, lambda folder: bool(files_of(folder)), seconds=SECONDS, most=MOST_FOLDERS, depth=DEPTH
    ):
        files = files_of(seen)
        if not files:
            continue
        inner = seen.depth > 1 and seen.path.name.lower() in _INNER
        folder = seen.path.parent if inner else seen.path
        answer = answers.get(str(folder), {})
        if folder in found or answer.get("no_game") or _is_known(folder, known):
            continue
        found.add(folder)
        chosen = chosen_file(answer)
        yield FoundGame(folder, seen.root, [chosen] if chosen else [seen.path / name for name in files])


def chosen_file(answer: Mapping[str, Any]) -> Optional[Path]:
    """The file the user said starts the game, while it is there."""
    name = answer.get("file")
    return Path(name) if isinstance(name, str) and os.path.isfile(name) else None


def match(manager: Any, game: FoundGame) -> Dict[str, Any]:
    """What VNDB knows by the names of the folder, the file, and the folder around it ("Title/v1.0/game.exe")."""
    first = manager.match_vn_metadata(game.folder.name, game.files[0].name)
    if first.get("vndb_id") or game.folder == game.root or game.folder.parent == game.root:
        return first
    around = manager.match_vn_metadata(game.folder.parent.name)
    return around if around.get("vndb_id") else first
