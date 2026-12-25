"""What VNPM left on the drive of a game: files it moved aside, and earlier copies of the whole game."""

import os
from pathlib import Path
from typing import List, NamedTuple, Union

from .backup_manager import BackupManager
from .disk_space import format_bytes, tree_size

_SHOWN = 4


class _Folder(NamedTuple):
    name: str
    size: int


def _measured(folders: List[Path]) -> List[_Folder]:
    return [_Folder(folder.name, tree_size(folder)) for folder in folders if not folder.is_symlink()]


def _listed(folders: List[_Folder]) -> str:
    """The newest folders with their sizes, and how much the rest takes."""
    newest = folders[::-1]
    text = ", ".join(f"{folder.name} ({format_bytes(folder.size)})" for folder in newest[:_SHOWN])
    rest = newest[_SHOWN:]
    if rest:
        text += f" and {len(rest)} older ({format_bytes(sum(folder.size for folder in rest))})"
    return text


def describe_left_copies(game_folder: Union[str, Path]) -> List[str]:
    """A sentence or two for the user about each kind of copy that is there.

    Measures whole folders, so it does not belong on the Tk thread. Raises
    ``OSError`` when a folder cannot be read.
    """
    install_dir = BackupManager.real_install_dir(game_folder)
    texts: List[str] = []

    moved_root = install_dir / BackupManager.MOVED_ASIDE_DIR_NAME
    if moved_root.is_dir() and not moved_root.is_symlink():
        moved = _measured(sorted(moved_root / name for name in os.listdir(moved_root)))
        if moved:
            texts.append(
                f"VNPM moved files aside that were in the way of a patch or restore. They are in {moved_root.name} in "
                f"the game folder: {_listed(moved)}. Take out what you still need; the rest can be deleted."
            )

    kept = _measured(BackupManager.kept_old_tree_paths(install_dir))
    if kept:
        texts.append(
            f"VNPM kept an earlier copy of this game after an interrupted patch or restore, next to the game folder in "
            f"{install_dir.parent}: {_listed(kept)}. {BackupManager.KEPT_COPY_ADVICE}"
        )

    old = BackupManager._old_tree_path(install_dir)
    if BackupManager.has_interrupted_swap(install_dir):
        where = f"{old.name} ({format_bytes(tree_size(old))}), next to the game folder in {install_dir.parent}"
        if (install_dir / BackupManager.SWAP_MARKER_NAME).is_file():
            texts.append(
                f"The previous copy of this game could not be deleted completely: {where}. It is not needed any more. "
                "VNPM tries again at the next patch or restore; you can also delete it by hand."
            )
        else:
            texts.append(
                f"The last patch or restore of this game was cut short, and an earlier copy of the game is still there: "
                f"{where}. VNPM sorts this out at the next patch or restore. Do not delete it before."
            )
    return texts
