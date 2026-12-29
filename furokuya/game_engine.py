"""Which engine a visual novel is made with, going by the files in its folder.

VNDB names the engine for most Steam releases (see ``VNDBScanner``). The files answer for the others, and
without internet. They are only read. The names are those of VNDB, so that both sources can be compared.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Dict, List, NamedTuple, Optional, Set, Tuple

logger = logging.getLogger(__name__)

# Endings that only one engine has.
_ENDINGS = {".xp3": "KiriKiri", ".hcb": "FVP", ".hfa": "HuneX"}
# Endings that several engines have. What the file begins with says which one it is.
_BEGINNINGS: Dict[str, Tuple[Tuple[bytes, str], ...]] = {
    ".arc": ((b"BURIKO ARC", "BGI/Ethornell"), (b"PackFile", "BGI/Ethornell"), (b"MajiroArc", "Majiro")),
    ".int": ((b"KIF\0", "CatSystem2"),),
    ".pac": ((b"PAC\0", "NeXAS"),),
    ".pak": ((b"NEKOPACK", "NekoSDK"),),
    ".pfs": ((b"pf6", "Artemis Engine"), (b"pf8", "Artemis Engine")),
    ".ypf": ((b"YPF\0", "YU-RIS"),),
}
_NAMES = {"scene.pck": "SiglusEngine", "reallive.exe": "RealLive", "unityplayer.dll": "Unity"}
_FOLDERS = {"renpy": "Ren'Py", "tyrano": "TyranoScript"}
_UNITY_DATA = frozenset({"globalgamemanagers", "maindata", "managed"})  # in "<game>_Data"

_MOST_NAMES = 3000  # a game folder may hold very many pictures
_MOST_READ = 4  # files of one ending


class _Listing(NamedTuple):
    files: List[os.DirEntry]
    folders: List[os.DirEntry]


def _look(folder: str) -> _Listing:
    files: List[os.DirEntry] = []
    folders: List[os.DirEntry] = []
    try:
        with os.scandir(folder) as entries:
            for number, entry in enumerate(entries):
                if number == _MOST_NAMES:
                    break
                (folders if entry.is_dir() else files).append(entry)
    except OSError as exc:
        logger.info("Could not look for an engine in %s: %s", folder, exc)
    return _Listing(files, folders)


def _beginning(path: str) -> bytes:
    try:
        with open(path, "rb") as file:
            return file.read(16)
    except OSError:
        return b""


def _signs(files: List[os.DirEntry]) -> Set[str]:
    found: Set[str] = set()
    read: Dict[str, int] = {}
    for entry in files:
        name = entry.name.lower()
        ending = os.path.splitext(name)[1]
        engine = _NAMES.get(name) or _ENDINGS.get(ending)
        if engine is None and ending in _BEGINNINGS and read.get(ending, 0) < _MOST_READ and entry.is_file():
            read[ending] = read.get(ending, 0) + 1
            start = _beginning(entry.path)
            engine = next((name for sign, name in _BEGINNINGS[ending] if start.startswith(sign)), None)
        if engine:
            found.add(engine)
    return found


def engine_in(folder: Optional[str | Path]) -> str:
    """The engine of the game in this folder, or "" when the files do not say, or name more than one.

    Looks at the folder and those directly in it. Reads the disk, so not for the Tk thread.
    """
    if not folder or not os.path.isdir(folder):
        return ""
    top = _look(str(folder))
    found = _signs(top.files) | {_FOLDERS[item.name.lower()] for item in top.folders if item.name.lower() in _FOLDERS}
    if not found:
        for item in top.folders[:30]:
            inside = _look(item.path)
            names = {entry.name.lower() for entry in (*inside.files, *inside.folders)}
            if item.name.lower().endswith("_data") and names & _UNITY_DATA:
                found.add("Unity")
            found |= _signs(inside.files)
            found |= {_FOLDERS[entry.name.lower()] for entry in inside.folders if entry.name.lower() in _FOLDERS}
    return found.pop() if len(found) == 1 else ""
