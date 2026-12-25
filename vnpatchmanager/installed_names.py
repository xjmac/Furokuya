"""Finds the name a game uses for a file or folder of a patch.

Patches are made for Windows, where ``data/script.xp3`` and ``Data/Script.xp3``
are the same file. On Linux they are two files, and the game may go on reading
the old one. So a name is looked up first as it is, then without regard to
upper and lower case.
"""

import errno
import os
from typing import Callable, Dict, Hashable, List

from .exceptions import PatchExtractionError


def _fold(char: str) -> str:
    upper = char.upper()
    return upper if len(upper) == 1 and upper.lower() == char else char


def windows_key(name: str) -> str:
    """The same text for all names Windows takes for one file.

    Windows pairs single letters. It does not know that ``ß`` is ``ss``, and it
    keeps differently composed characters apart (``が`` as one or as two code
    points), so ``str.casefold`` and Unicode normalisation would join too much.
    """
    return name.upper() if name.isascii() else "".join(map(_fold, name))


class InstalledNames:
    """Looks up names in folders. Each folder is read once; report new entries with ``add``.

    ``owner`` starts the error message, for example "The game folder".
    """

    def __init__(self, owner: str, listdir: Callable[..., List[str]] = os.listdir) -> None:
        self._owner = owner
        self._listdir = listdir
        self._folders: Dict[Hashable, Dict[str, List[str]]] = {}

    def _entries(self, folder: Hashable) -> Dict[str, List[str]]:
        known = self._folders.get(folder)
        if known is None:
            known = self._folders[folder] = {}
            try:
                names = self._listdir(folder)
            except OSError as exc:
                if exc.errno not in (errno.ENOENT, errno.ENOTDIR):
                    raise
                names = []
            for name in sorted(names):
                known.setdefault(windows_key(name), []).append(name)
        return known

    def add(self, folder: Hashable, name: str) -> None:
        same = self._entries(folder).setdefault(windows_key(name), [])
        if name not in same:
            same.append(name)

    def matches(self, folder: Hashable, name: str) -> List[str]:
        """The entry called ``name``, else every entry that differs from it only in case."""
        same = self._entries(folder).get(windows_key(name), [])
        return [name] if name in same else list(same)

    def choose(self, name: str, matches: List[str]) -> str:
        """The one match, or ``name`` when there is none. Several matches are an error."""
        if len(matches) > 1:
            raise PatchExtractionError(
                f"{self._owner} holds {' and '.join(matches)}, which differ only in upper and lower case. "
                f"It is not clear which one the patch means with {name}. Nothing was changed."
            )
        return matches[0] if matches else name

    def find(self, folder: Hashable, name: str) -> str:
        return self.choose(name, self.matches(folder, name))
