"""Finds programs that use a game folder right now.

A patch or restore swaps the whole folder. A game that runs meanwhile keeps
writing its saves into the old one, which is then deleted.
"""

import os
from pathlib import Path
from typing import Callable, Iterator, List, Optional, Tuple

from .exceptions import GameRunningError

PROC_ROOT = Path("/proc")
_DELETED = " (deleted)"


def _relative_to_install(target: str, install: Path, same_file: Callable[[Path], bool]) -> Optional[str]:
    """``target`` as a path inside ``install`` ("" for the folder itself), or None.

    A Flatpak Steam runs games in a sandbox where the folder can have another
    path. A path that names the folder is then compared by file identity.
    """
    if target.endswith(_DELETED):
        target = target[: -len(_DELETED)]
    base = str(install)
    if target == base:
        return ""
    if target.startswith(base + "/"):
        return target[len(base) + 1:]
    parts = target.split("/")
    for index, part in enumerate(parts):
        if part == install.name:
            relative = "/".join(parts[index + 1:])
            if same_file(install / relative):
                return relative
    return None


def _open_paths(process: Path) -> Iterator[Tuple[str, Callable[[Path], bool]]]:
    """The process's working directory, executable, open files and mapped files."""

    def same_as(link: Path) -> Callable[[Path], bool]:
        def check(candidate: Path) -> bool:
            try:
                return os.path.samestat(os.stat(link), os.stat(candidate))
            except OSError:
                return False
        return check

    links = [process / "cwd", process / "exe"]
    try:
        links += [process / "fd" / name for name in os.listdir(process / "fd")]
    except OSError:
        pass  # another user's process, or it has just ended
    for link in links:
        try:
            target = os.readlink(link)
        except OSError:
            continue
        if target.startswith("/"):
            yield target, same_as(link)

    def same_inode(number: str) -> Callable[[Path], bool]:
        def check(candidate: Path) -> bool:
            try:
                return str(os.stat(candidate).st_ino) == number
            except OSError:
                return False
        return check

    # Wine and the dynamic loader close a file once it is mapped.
    try:
        with open(process / "maps", encoding="utf-8", errors="surrogateescape") as handle:
            seen = set()
            for line in handle:
                fields = line.rstrip("\n").split(None, 5)
                if len(fields) == 6 and fields[5].startswith("/") and fields[5] not in seen:
                    seen.add(fields[5])
                    yield fields[5], same_inode(fields[4])
    except OSError:
        pass


def _process_name(process: Path) -> str:
    try:
        return (process / "comm").read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def programs_using(install_dir: Path, ignore: Callable[[str], bool] = lambda _rel: False) -> List[str]:
    """Names of other programs whose working directory, executable or open files
    are inside ``install_dir``. ``ignore`` gets a path relative to the folder and
    returns True for one that does not count.

    Only the user's own processes can be looked at. Without ``/proc`` the list
    is empty.
    """
    install = Path(install_dir).resolve()
    try:
        pids = [name for name in os.listdir(PROC_ROOT) if name.isdigit()]
    except OSError:
        return []
    names: List[str] = []
    for pid in pids:
        if int(pid) == os.getpid():
            continue
        process = PROC_ROOT / pid
        for target, same_file in _open_paths(process):
            relative = _relative_to_install(target, install, same_file)
            if relative is None or (relative and ignore(relative)):
                continue
            name = _process_name(process) or f"process {pid}"
            if name not in names:
                names.append(name)
            break
    return sorted(names)


def require_not_running(install_dir: Path, ignore: Callable[[str], bool] = lambda _rel: False) -> None:
    """Raise ``GameRunningError`` when a program uses ``install_dir``."""
    names = programs_using(install_dir, ignore)
    if names:
        raise GameRunningError(
            f"The game is running, or another program is using its folder: {', '.join(names)}. "
            "Close it and try again. Nothing was changed.",
            names,
        )
