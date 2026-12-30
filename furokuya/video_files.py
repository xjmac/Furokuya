"""Installs Microsoft's video files (Windows Media Player 9) in the Proton folder of one game, and takes them out again.

protontricks does the installing and downloads the files from the internet. That replaces files and settings of the
prefix in many places, so the only sure way back is a copy of the whole prefix from before. It is made first, beside
the prefix, where it goes too when Steam deletes that.

Saves can be in the prefix as well. What was written since the files were installed comes along when they are undone,
and the prefix as it was then is kept, so that nothing is lost when something is missing afterwards.
"""

from __future__ import annotations

import json
import logging
import os
import struct
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, NamedTuple, Optional, Tuple

from . import luna, tool_output, wine_processes
from .backup_manager import BackupManager
from .disk_space import SpaceCheck, tree_size
from .exceptions import FurokuyaError
from .game_files import starting_files
from .install_lock import InstallLockTimeout, install_lock
from .safe_write import atomic_write_text
from .save_paths import is_save_path
from .tree_files import copy_folder_modes, flush_tree, remove_tree
from .updater import plain_environment

logger = logging.getLogger(__name__)

VERB = "wmp9"
FOLDER = "furokuya-video-files"  # in the game's compatdata folder
_BEFORE, _AFTER, _NEW, _NOTES = "before", "after", "new", "notes.json"
_PREFIX = "pfx"
_SWAPPING = "swapping"  # in the notes: which folder the prefix is taken from at the moment
_BESIDE = ("version", "config_info", "tracked_files")  # what Proton notes about the prefix
_INSTALL_SECONDS = 30 * 60.0  # the download is 10 MB, but a slow line is no failure
_IDLE_SECONDS = 15.0
_END_SECONDS = 60.0  # Wine writes its settings to the drive while it ends
_LOCK_SECONDS = 60.0
_ROOM_TO_INSTALL = 100 * 1024 * 1024
# Wine writes one of these into the DLLs it makes, right behind the DOS header.
_WINES_OWN = (b"Wine builtin DLL", b"Wine placeholder DLL")
_32_BIT = 0x14C

COPY, INSTALL, CHECK = 1, 2, 3
STEPS = ("Copy the game's Proton folder", "Install the video files", "Check that they are there")
Tell = Callable[[int, int, int], None]  # the step, and how much of it is done


class VideoFilesError(FurokuyaError):
    """The message is for the user, and says what became of the Proton folder."""


class Status(NamedTuple):
    there: bool = False  # in the prefix, whoever installed them
    copied: Optional[float] = None  # when the copy was made that an undo brings back
    kept: Optional[float] = None  # when they were undone, while the prefix from then is still there

    @property
    def ours(self) -> bool:
        """An undo is possible."""
        return self.copied is not None


# ---------------------------------------------------------------- what is there


def _is_microsofts(dll: Path) -> bool:
    try:
        with dll.open("rb") as file:
            start = file.read(0x40 + 32)
    except OSError:
        return False
    return start[:2] == b"MZ" and not start[0x40:].startswith(_WINES_OWN)


def _in_prefix(prefix: Path) -> bool:
    """Whether Microsoft's files are in this prefix. They are for 32-bit games only."""
    windows = prefix / "drive_c" / "windows"
    system = windows / "syswow64"
    if not system.is_dir():
        system = windows / "system32"
    return all(_is_microsofts(system / name) for name in ("wmp.dll", "wmvcore.dll"))


def _notes(compatdata: Path) -> Dict[str, Any]:
    try:
        notes = json.loads((compatdata / FOLDER / _NOTES).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        logger.warning("Could not read the notes about the video files: %s", exc)
        return {}
    return notes if isinstance(notes, dict) else {}


def _write_notes(compatdata: Path, **changes: Any) -> None:
    notes = {**_notes(compatdata), **changes}
    atomic_write_text(compatdata / FOLDER / _NOTES, json.dumps(notes), mode=0o600, errors="surrogateescape")


def _time(compatdata: Path, name: str, folder: str) -> Optional[float]:
    kept = compatdata / FOLDER / folder
    if not (kept / _PREFIX).is_dir():
        return None
    noted = _notes(compatdata).get(name)
    return float(noted) if isinstance(noted, (int, float)) else kept.stat().st_mtime


def status(compatdata: Path) -> Status:
    if _notes(compatdata).get(_SWAPPING):
        try:
            with install_lock(compatdata / _PREFIX, timeout=0):  # else it is happening right now
                _finish_swap(compatdata)
        except (InstallLockTimeout, OSError) as exc:
            logger.warning("Could not put the Proton folder in place: %s", exc)
    copied = _time(compatdata, "copied", _BEFORE)
    return Status(_in_prefix(compatdata / _PREFIX), copied, _time(compatdata, "undone", _AFTER) if copied is None else None)


def is_64_bit(folder: Any) -> bool:
    """True when the program that starts the game is known to be 64-bit. Microsoft's files are of no use for that."""
    if not folder or not os.path.isdir(folder):
        return False
    try:
        with os.scandir(folder) as found:
            entries = list(found)
        names = starting_files(str(folder), [e.name for e in entries if e.is_file()], [e.name for e in entries if e.is_dir()])
        kinds = {_machine(Path(folder, name)) for name in names if name.lower().endswith(".exe")}
    except OSError:
        return False
    return bool(kinds) and None not in kinds and _32_BIT not in kinds


def _machine(program: Path) -> Optional[int]:
    with program.open("rb") as file:
        start = file.read(0x40)
        if len(start) < 0x40 or start[:2] != b"MZ":
            return None
        file.seek(struct.unpack_from("<I", start, 0x3C)[0])
        header = file.read(6)
    return int(struct.unpack_from("<H", header, 4)[0]) if header[:4] == b"PE\0\0" and len(header) == 6 else None


# ---------------------------------------------------------------- protontricks


def command(library: Path) -> Optional[List[str]]:
    """How to run protontricks here, for a game in this Steam library. None when it is not installed."""
    found = luna.protontricks_launch_command()
    if found is None:
        return None
    first, *rest = found[1]
    if rest:  # flatpak run --command=protontricks-launch ... It may not see a library on another drive by itself.
        return [first, rest[0], f"--filesystem={os.path.realpath(library)}", *(
            "--command=protontricks" if part.startswith("--command=") else part for part in rest[1:]
        )]
    program = Path(first).with_name("protontricks")
    return [str(program)] if program.is_file() and os.access(program, os.X_OK) else None


def _environment(compatdata: Path, marker: str) -> Dict[str, str]:
    env = plain_environment()
    # What Steam gives to the programs it starts would lead protontricks to another prefix or another Wine.
    for name in ("LD_PRELOAD", "STEAM_RUNTIME", "WINE", "WINESERVER", "WINELOADER", "WINEDLLPATH", "WINEDLLOVERRIDES", "PROTON_VERSION"):
        env.pop(name, None)
    libraries = env.pop("SYSTEM_LD_LIBRARY_PATH", None)
    if libraries is not None:
        env.pop("LD_LIBRARY_PATH", None)
        if libraries:
            env["LD_LIBRARY_PATH"] = libraries
    env["STEAM_COMPAT_DATA_PATH"] = str(compatdata)
    env[wine_processes.MARKER] = marker
    return env


def _run(argv: List[str], compatdata: Path) -> str:
    """Install, and wait until nothing runs in the prefix any more. Returns what went wrong, or ""."""
    # Files, because a program that is left over could keep a pipe open.
    with wine_processes.tracked_run() as marker, tempfile.TemporaryFile("w+", errors="replace") as out, \
            tempfile.TemporaryFile("w+", errors="replace") as err:
        problem = ""
        try:
            try:
                ended = subprocess.run(
                    argv, env=_environment(compatdata, marker), stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                    timeout=_INSTALL_SECONDS, start_new_session=True,
                )
            except subprocess.TimeoutExpired:
                return "The installer did not end."
            except OSError as exc:
                return f"Protontricks could not be started: {exc.strerror or exc}."
            deadline = time.monotonic() + _END_SECONDS
            while wine_processes.others_in_prefix(compatdata) and time.monotonic() < deadline:
                time.sleep(0.2)
            out.seek(0)
            err.seek(0)
            said, complained = out.read(), err.read()
            logger.info("protontricks ended with code %s\n%s\n%s", ended.returncode, said[-4000:], complained[-4000:])
            if ended.returncode:
                problem = tool_output.reason(said, complained) or f"Protontricks ended with code {ended.returncode}."
        finally:
            wine_processes.kill_marked(marker)
        return problem


# ---------------------------------------------------------------- the prefix and its copy


def _files(prefix: Path) -> Iterator[Tuple[str, os.stat_result]]:
    """The files a game may have written: everything on drive C but Windows itself and what is only there for a while."""
    drive = prefix / "drive_c"
    for root, dirs, files in os.walk(drive, followlinks=False):
        here = Path(root)
        if here == drive:
            dirs[:] = [name for name in dirs if name.lower() != "windows"]
        dirs[:] = [name for name in dirs if name.lower() != "temp" and not (here / name).is_symlink()]
        for name in files:
            try:
                info = os.lstat(here / name)
            except OSError:
                continue
            if os.path.isfile(here / name) and not os.path.islink(here / name):
                yield (here / name).relative_to(prefix).as_posix(), info


def _stamp(info: os.stat_result) -> List[int]:
    return [info.st_size, info.st_mtime_ns]


def newer_files(compatdata: Path) -> List[str]:
    """What was written since the files were installed, the likeliest save first and the newest of them before the others."""
    base = compatdata / FOLDER / _BEFORE / _PREFIX
    known = _notes(compatdata).get("files")
    found = []
    for name, info in _files(compatdata / _PREFIX):
        try:
            before = os.lstat(base / name)
        except OSError:
            before = None
        if before is not None and (_stamp(before) == _stamp(info) or before.st_mtime_ns > info.st_mtime_ns):
            continue
        # Without a list, because the installing was cut off, everything that is not in the copy counts.
        if isinstance(known, dict) and known.get(name) == _stamp(info):
            continue
        found.append((not is_save_path(name), -info.st_mtime_ns, name))
    return [name for _likely, _time, name in sorted(found)]


def _swap(compatdata: Path, keep: str, take: str) -> None:
    """The prefix goes to the folder ``keep``, and the one in ``take`` comes in its place."""
    folder = compatdata / FOLDER
    if not (folder / keep / _PREFIX).exists():
        _remove(folder / keep)  # nothing but an empty folder
    (folder / keep).mkdir(parents=True)
    _write_notes(compatdata, **{_SWAPPING: take})
    os.rename(compatdata / _PREFIX, folder / keep / _PREFIX)
    try:
        os.rename(folder / take / _PREFIX, compatdata / _PREFIX)
    except OSError:
        os.rename(folder / keep / _PREFIX, compatdata / _PREFIX)
        _write_notes(compatdata, **{_SWAPPING: ""})
        raise
    for name in _BESIDE:
        if (compatdata / name).exists():
            os.replace(compatdata / name, folder / keep / name)
    _put_beside(folder / take, compatdata)
    _remove(folder / take)
    _write_notes(compatdata, **{_SWAPPING: ""})


def _put_beside(source: Path, compatdata: Path) -> None:
    for name in _BESIDE:
        if (source / name).exists():
            os.replace(source / name, compatdata / name)


def _finish_swap(compatdata: Path) -> None:
    """Furokuya ended in the middle of ``_swap``: do the rest."""
    take = _notes(compatdata).get(_SWAPPING)
    if take not in (_BEFORE, _AFTER):
        return
    source = compatdata / FOLDER / take
    if not os.path.lexists(compatdata / _PREFIX):
        if not (source / _PREFIX).is_dir():
            return
        os.rename(source / _PREFIX, compatdata / _PREFIX)
    if not (source / _PREFIX).exists():  # else nothing had moved yet
        _put_beside(source, compatdata)
        _remove(source)
    _write_notes(compatdata, **{_SWAPPING: ""})


def _remove(folder: Path) -> None:
    left = remove_tree(folder)
    if left:
        logger.warning("Could not delete all of %s: %s", folder.name, left)


def _tidy(compatdata: Path) -> None:
    """Delete what is of no use any more."""
    folder = compatdata / FOLDER
    _remove(folder / _NEW)
    if not (folder / _BEFORE).exists() and not (folder / _AFTER).exists():
        _remove(folder)


def _wait_until_idle(compatdata: Path, so: str = "Nothing was changed.") -> None:
    deadline = time.monotonic() + _IDLE_SECONDS
    while True:
        others = wine_processes.others_in_prefix(compatdata)
        if not others:
            return
        if time.monotonic() >= deadline:
            names = ", ".join(wine_processes.names(others))
            raise VideoFilesError(f"The game or another program still uses its Proton folder: {names}. Close it and try again. {so}")
        time.sleep(0.2)


def _locked(compatdata: Path) -> Any:
    return install_lock(compatdata / _PREFIX, timeout=_LOCK_SECONDS)


def _guarded(work: Callable[[], Any]) -> Any:
    try:
        return work()
    except InstallLockTimeout as exc:
        raise VideoFilesError("Another Furokuya works on this Proton folder. Try again in a moment. Nothing was changed.") from exc
    except OSError as exc:
        raise VideoFilesError(f"The Proton folder could not be changed: {exc.strerror or exc}.") from exc


# ---------------------------------------------------------------- the three things to do


def install(app_id: str, compatdata: Path, library: Path, tell: Tell = lambda *_: None) -> None:
    """Raises ``FurokuyaError``. The prefix is then as it was before."""
    _guarded(lambda: _install(app_id, compatdata, library, tell))


def _install(app_id: str, compatdata: Path, library: Path, tell: Tell) -> None:
    prefix, folder = compatdata / _PREFIX, compatdata / FOLDER
    argv = command(library)
    if argv is None:
        raise VideoFilesError("Protontricks was not found. Nothing was changed.")
    with _locked(compatdata):
        _finish_swap(compatdata)
        if not (prefix / "user.reg").is_file():
            raise VideoFilesError("The game has no Proton folder yet. Start it once through Steam, close it, and try again.")
        _wait_until_idle(compatdata)
        if (folder / _BEFORE / _PREFIX).is_dir():  # the last time was cut off
            _undo(compatdata)
        tell(COPY, 0, 0)
        source = prefix.resolve()
        SpaceCheck(compatdata).require(game=tree_size(source) + _ROOM_TO_INSTALL)
        new = folder / _NEW
        _remove(new)  # from a copy that was cut off
        new.mkdir(parents=True)
        try:
            total = sum(len(files) for _root, _dirs, files in os.walk(source))
            BackupManager._clone_tree(source, new / _PREFIX, link_files=False, on_file=lambda done: tell(COPY, done, total))
            copy_folder_modes(source, new / _PREFIX)
            for name in _BESIDE:
                if (compatdata / name).is_file():
                    BackupManager._place_file(compatdata / name, new / name)
            flush_tree(new, compatdata)
            _write_notes(compatdata, copied=time.time(), files=None)
            os.rename(new, folder / _BEFORE)
        except BaseException:
            _tidy(compatdata)
            raise
        tell(INSTALL, 0, 0)
        problem = _run([*argv, app_id, "-q", "--force", VERB], compatdata)
        tell(CHECK, 0, 0)
        # Players report that the installer names a failure although the files are there and work.
        if not _in_prefix(prefix):
            _wait_until_idle(compatdata, "The video files were not installed, but the Proton folder was changed.")
            _swap(compatdata, _NEW, _BEFORE)
            _tidy(compatdata)
            why = problem or "Protontricks ended, but the files are not there."
            raise VideoFilesError(f"{why}\n\nThe game's Proton folder is as it was before.")
        _write_notes(compatdata, files={name: _stamp(info) for name, info in _files(prefix)})


def undo(compatdata: Path) -> int:
    """Bring back the copy, with what was written since. Returns how many files that were. Raises ``FurokuyaError``."""
    def work() -> int:
        with _locked(compatdata):
            _finish_swap(compatdata)
            _wait_until_idle(compatdata)
            return _undo(compatdata)

    return int(_guarded(work))


def _undo(compatdata: Path) -> int:
    folder = compatdata / FOLDER
    copy = folder / _BEFORE
    if not (copy / _PREFIX).is_dir():
        raise VideoFilesError("The copy of the Proton folder is gone, so the video files cannot be undone.")
    names = newer_files(compatdata)
    SpaceCheck(compatdata).require(game=sum((compatdata / _PREFIX / name).stat().st_size for name in names))
    for name in names:
        source, target = compatdata / _PREFIX / name, copy / _PREFIX / name
        BackupManager._place_file(source, target)
        if target.stat().st_size != source.stat().st_size:
            raise VideoFilesError(f"{Path(name).name} could not be copied. Nothing was changed.")
    flush_tree(copy, compatdata / FOLDER / _AFTER)
    _remove(folder / _AFTER)
    _write_notes(compatdata, undone=time.time())
    _swap(compatdata, _AFTER, _BEFORE)
    return len(names)


def bring_back(compatdata: Path) -> None:
    """Take the prefix again that ``undo`` kept, with the video files. Raises ``FurokuyaError``."""
    def work() -> None:
        folder = compatdata / FOLDER
        with _locked(compatdata):
            _finish_swap(compatdata)
            _wait_until_idle(compatdata)
            if not (folder / _AFTER / _PREFIX).is_dir() or (folder / _BEFORE / _PREFIX).exists():
                raise VideoFilesError("The Proton folder with the video files is gone. Nothing was changed.")
            _write_notes(compatdata, copied=time.time())
            _swap(compatdata, _BEFORE, _AFTER)

    _guarded(work)


def delete_kept(compatdata: Path) -> None:
    """Free the space of the prefix that ``undo`` kept. Raises ``FurokuyaError``."""
    left = remove_tree(compatdata / FOLDER / _AFTER)
    if left:
        raise VideoFilesError(f"It could not be deleted completely: {left}")
    _tidy(compatdata)
