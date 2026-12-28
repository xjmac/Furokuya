"""Which file in a folder starts the game, going by names alone."""

from __future__ import annotations

import re
from pathlib import PurePath
from typing import Collection, List, Tuple

# Never the game. The search for folders and the page that adds a game leave these out.
NOT_THE_GAME = re.compile(r"unins|setup|patch|crash|config|redist", re.IGNORECASE)
# Programs that come with an engine or a game. They are taken only when there is nothing else.
_HELPER = re.compile(
    r"notification_helper|unityplayer|subprocess|elevate|dxwebsetup|directx|dotnet|oalinst|updat(?:e|er)\b|ffmpeg"
    r"|^(?:pythonw?|zsync(?:make)?|7za?|settings?|options?|check(?:er)?|readme|manual)\b"
    r"|設定|環境|インストール|チェック|マニュアル",
    re.IGNORECASE,
)
# The program of an engine that is never renamed, and a file that is beside it.
_ENGINES = {
    "siglusengine": "scene.pck", "reallive": "gameexe.ini", "bgi": "bgi.gdb", "cs2": "scene.int", "nw": "package.json",
}
# What RPG Maker puts beside its "Game.exe"
_RPG_MAKER = frozenset({"game.ini", "game.rgssad", "game.rgss2a", "game.rgss3a", "www", "package.json"})

Rank = Tuple[int, int, int, int]


def letters(name: str) -> str:
    return re.sub(r"[\W_]+", "", name.casefold())


def is_helper(name: str) -> bool:
    return bool(NOT_THE_GAME.search(name) or _HELPER.search(name))


def made_with_engine(name: str, beside: Collection[str]) -> bool:
    """Whether an engine that visual novels use starts with this program. ``beside`` has the names around it in lower case."""
    stem = PurePath(name).stem.lower()
    return (
        f"{stem}_data" in beside  # Unity
        or f"{stem}.py" in beside and "renpy" in beside
        or f"{stem}.pck" in beside  # Godot
        or f"{stem}.cf" in beside  # KiriKiri, after its first start
        or stem == "game" and not _RPG_MAKER.isdisjoint(beside)
        or stem in beside and "engine" in beside  # Unreal
        or _ENGINES.get(stem) in beside
    )


def rank(name: str, folder: str, beside: Collection[str]) -> Rank:
    """The lower the better: a Windows program, no helper, the one of an engine, one named like the folder."""
    stem = letters(PurePath(name).stem)
    return (
        0 if name.lower().endswith(".exe") else 1,
        1 if is_helper(name) else 0,
        0 if made_with_engine(name, beside) else 1,
        0 if len(stem) > 1 and stem in letters(folder) else 1,
    )


def starting_files(folder: str, files: Collection[str], folders: Collection[str]) -> List[str]:
    """The files that may start a game in this folder: one, or several that look equally good. Empty when it is no game."""
    beside = {name.lower() for name in (*files, *folders)}
    ranked = sorted(
        (rank(name, folder, beside), name.casefold(), name) for name in files
        if not is_helper(name) and (
            name.lower().endswith(".exe") or name.lower().endswith((".sh", ".x86_64")) and made_with_engine(name, beside)
        )
    )
    return [name for place, _key, name in ranked if place == ranked[0][0]]
