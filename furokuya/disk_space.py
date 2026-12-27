"""Whether a patch or restore fits on the drives it writes to, before it has written much.

The numbers are what Furokuya knows for sure that it will copy. A drive that
compresses may still have room for more, so a user may go on all the same.
"""

import os
import shutil
import stat
from pathlib import Path
from typing import Dict, List, Optional, Union

from .exceptions import NotEnoughSpaceError

GAME_DRIVE = "the drive of the game"
CACHE_DRIVE = "the drive of Furokuya's working files"


def format_bytes(size: int) -> str:
    """Short size text for dialogs: ``512 B``, ``3.4 MB``, ``12.0 GB``."""
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{int(value)} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def tree_size(folder: Union[str, Path]) -> int:
    """Bytes of all regular files below ``folder``. Links are not followed; what cannot be read counts as nothing."""
    total = 0
    for root, _dirs, files in os.walk(folder, followlinks=False):
        for name in files:
            try:
                info = os.lstat(os.path.join(root, name))
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode):
                total += info.st_size
    return total


def can_hardlink(folder: Path) -> bool:
    """True when the drive of ``folder`` (a folder of Furokuya's own) can give one file two names."""
    probe, second = folder / ".furokuya-probe", folder / ".furokuya-probe-2"
    try:
        probe.touch()
        os.link(probe, second)
        return True
    except OSError:
        return False
    finally:
        for path in (second, probe):
            try:
                path.unlink()
            except OSError:
                pass


def _device(folder: Path) -> int:
    return os.stat(folder).st_dev


class SpaceCheck:
    """Compares what one action still has to write with what is free, on the game's drive and the cache's."""

    def __init__(self, game_folder: Path, cache_folder: Optional[Path] = None, ignore: bool = False) -> None:
        self._folders = {GAME_DRIVE: game_folder, CACHE_DRIVE: cache_folder}
        self._ignore = ignore

    def require(self, game: int = 0, cache: int = 0) -> None:
        """Raise ``NotEnoughSpaceError`` when that many more bytes do not fit."""
        if self._ignore:
            return
        needed = {GAME_DRIVE: game, CACHE_DRIVE: cache}
        drives: Dict[int, dict] = {}
        for label, folder in self._folders.items():
            if folder is None or needed[label] <= 0:
                continue
            try:
                device = _device(folder)
                usage = shutil.disk_usage(folder)
            except OSError:
                continue
            if usage.total <= 0:  # some network and FUSE drives do not know
                continue
            drive = drives.setdefault(device, {"drive": label, "needed": 0, "free": usage.free})
            drive["needed"] += needed[label]
        short: List[dict] = [drive for drive in drives.values() if drive["needed"] > drive["free"]]
        if short:
            where = "; ".join(
                f"{drive['drive']} needs about {format_bytes(drive['needed'])} more, and "
                f"{format_bytes(drive['free'])} are free"
                for drive in short
            )
            raise NotEnoughSpaceError(f"There is not enough free space: {where}. Nothing was changed.", short)
