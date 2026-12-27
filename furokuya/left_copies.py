"""What Furokuya left on the drive of a game: files it moved aside, and earlier copies of the whole game."""

import os
from pathlib import Path
from typing import List, NamedTuple, Sequence, Union

from .backup_manager import BackupManager
from .disk_space import format_bytes, tree_size

_SHOWN = 4
_NUMBERS = ("No", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten")


class LeftCopies(NamedTuple):
    """The copies of one kind."""

    title: str
    text: str  # why they are there, and whether they can go
    where: str
    number: int
    size: int


class _Folder(NamedTuple):
    name: str
    size: int


def _measured(folders: List[Path]) -> List[_Folder]:
    return [_Folder(folder.name, tree_size(folder)) for folder in folders if not folder.is_symlink()]


def _listed(folders: List[_Folder]) -> str:
    """The newest folders, with their sizes when there are several, and how much the rest takes."""
    if len(folders) == 1:
        return folders[0].name
    newest = folders[::-1]
    text = ", ".join(f"{folder.name} ({format_bytes(folder.size)})" for folder in newest[:_SHOWN])
    rest = newest[_SHOWN:]
    if rest:
        text += f" and {len(rest)} older ({format_bytes(sum(folder.size for folder in rest))})"
    return text


def _kind(title: str, text: str, where: str, folders: List[_Folder]) -> LeftCopies:
    return LeftCopies(title, text, where, len(folders), sum(folder.size for folder in folders))


def find_left_copies(game_folder: Union[str, Path]) -> List[LeftCopies]:
    """Each kind of copy that is there, the ones of the whole game first.

    Measures whole folders, so it does not belong on the Tk thread. Raises
    ``OSError`` when a folder cannot be read.
    """
    install_dir = BackupManager.real_install_dir(game_folder)
    found: List[LeftCopies] = []

    old = BackupManager._old_tree_path(install_dir)
    if BackupManager.has_interrupted_swap(install_dir):
        copies = [_Folder(old.name, tree_size(old))]
        where = f"{old.name}, next to the game's folder"
        if (install_dir / BackupManager.SWAP_MARKER_NAME).is_file():
            found.append(_kind(
                "The previous copy of the game",
                "It is not needed any more, but it could not be deleted completely. Furokuya tries again at the next patch "
                "or restore. You can also delete it by hand.",
                where, copies,
            ))
        else:
            found.append(_kind(
                "The game as it was before",
                "The last patch or restore was cut short. Furokuya sorts this out at the next one. Do not delete it before.",
                where, copies,
            ))

    kept = _measured(BackupManager.kept_old_tree_paths(install_dir))
    if kept:
        one = len(kept) == 1
        found.append(_kind(
            "An earlier copy of the whole game" if one else "Earlier copies of the whole game",
            f"Furokuya kept {'it' if one else 'them'} when its work was cut short. {'It' if one else 'One of them'} may be "
            f"the only complete copy of your saves, so start the game and check them before you delete "
            f"{'it' if one else 'them'}.",
            f"{_listed(kept)}, next to the game's folder", kept,
        ))

    moved_root = install_dir / BackupManager.MOVED_ASIDE_DIR_NAME
    if moved_root.is_dir() and not moved_root.is_symlink():
        moved = _measured(sorted(moved_root / name for name in os.listdir(moved_root)))
        if moved:
            found.append(_kind(
                "Files moved out of the way",
                "A patch or restore needed their place. Take out what you still need. The rest can go.",
                f"{moved_root.name}, in the game's folder" + (f": {_listed(moved)}" if len(moved) > 1 else ""), moved,
            ))
    return found


def in_one_line(found: Sequence[LeftCopies]) -> str:
    """How many there are and what they take up, or "" when there are none."""
    count = sum(kind.number for kind in found)
    if not count:
        return ""
    number = _NUMBERS[count] if count < len(_NUMBERS) else str(count)
    size = format_bytes(sum(kind.size for kind in found))
    return f"{number} older {'copy' if count == 1 else 'copies'} of this game's files {'takes' if count == 1 else 'take'} up {size}."
