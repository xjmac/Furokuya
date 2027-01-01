"""Backups of a game's saves, and the way back to one.

Each backup is a folder with plain copies of the files and a list of them. They are in a folder of their own beside
Furokuya's, so neither an update nor removing Furokuya deletes them.

A save must never be lost, also when something fails or the power goes halfway. So

- a backup counts only once all of it is on the drive,
- a restore first checks the whole backup, and backs up what is there now,
- it deletes or replaces a file only while that is the same as in one of these backups,
- when it fails, it puts back what was there. What was cut off is finished the next time.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import stat
import tempfile
import time
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, Iterator, List, Mapping, NamedTuple, Optional, Sequence, Tuple

from .exceptions import FurokuyaError
from .file_lock import file_lock
from .install_lock import InstallLockTimeout, install_lock
from .luna import furokuya_share_dir
from .safe_write import atomic_write_text, fsync_dir
from .save_places import ANYWHERE, GAME, GONE, OWN_FILES, File, Looked, Place, Roots, files_in, folder_of, folder_since, too_much
from .tree_files import flush_tree, remove_tree

logger = logging.getLogger(__name__)

KEEP = 10
PLAYED, BY_USER, BEFORE = "played", "user", "before restore"  # why there is a backup
_PRUNED = (PLAYED, BEFORE)  # of each the newest are kept. One the user made stays
_ABOUT, _LIST, _FILES, _RESTORING = "game.json", "backup.json", "files", "restoring.json"
_NAME = re.compile(r"(\d{6,})-\d{8}-\d{6}")
_NEW, _OLD = ".new-", ".old-"
_LOCK_SECONDS, _INSTALL_SECONDS = 20.0, 120.0
_TRIES = 3  # to copy files while a game writes them

Key = Tuple[int, str]  # the number of the place, and the path in it


class SavesError(FurokuyaError):
    """The message is for the user, and says what happened to the saves."""


class NothingThere(SavesError):
    """There are no saves to back up."""


class Saved(NamedTuple):
    """A file in a backup."""

    size: int
    mtime: int
    sha256: str


class Backup(NamedTuple):
    folder: Path
    number: int  # the order, whatever the clock said
    made: float
    why: str
    seconds: Optional[int]  # so long the game was played before
    places: Tuple[Place, ...]
    files: Dict[Key, Saved]

    @property
    def name(self) -> str:
        return self.folder.name

    @property
    def size(self) -> int:
        return sum(file.size for file in self.files.values())

    @property
    def newest(self) -> float:
        """When the newest save in it was made."""
        return max((file.mtime for file in self.files.values()), default=0) / 1e9

    def path(self, key: Key) -> Path:
        return self.folder / _FILES / str(key[0]) / key[1]


class About(NamedTuple):
    """What is noted for a game."""

    name: str = ""
    path: str = ""
    chosen: Tuple[Place, ...] = ()  # by the user. Empty: Furokuya finds them
    auto: bool = True
    folders: Tuple[Tuple[str, str], ...] = ()  # the folders the game had before, and where each is now. "": nobody knows


def saves_dir(share_dir: Optional[Path] = None) -> Path:
    share = furokuya_share_dir(share_dir)
    return share.with_name(f"{share.name}-saves")


# ---------------------------------------------------------------- what is noted


def _object(path: Path) -> Optional[Dict[str, Any]]:
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    return stored if isinstance(stored, dict) else None


def _places(stored: Any) -> Tuple[Place, ...]:
    """Raises ValueError or TypeError for something else."""
    found = tuple(Place(str(base), str(path), bool(named), str(at)) for base, path, named, at in stored)
    if any(place.base != ANYWHERE and not _inside(place.path, True) or place.at and not os.path.isabs(place.at) for place in found):
        raise ValueError("a place leads somewhere else")
    return found


def _stamped(places: Sequence[Place], game: str) -> Tuple[Place, ...]:
    """To store them: each says which folder of the game it begins at, because that can be another one later."""
    return tuple(place._replace(at=game) if place.base == GAME and not place.at else place for place in places)


def _since(places: Sequence[Place], about: About) -> Tuple[Place, ...]:
    """Stored places as they are now. ``about`` has the game's folder now."""
    return tuple(_place_since(place, about) if place.base == GAME and place.at else place for place in places)


def _place_since(place: Place, about: About) -> Place:
    if not about.path or place.at == about.path:
        return place._replace(at="")
    folders = dict(about.folders)
    at = folders[place.at] if place.at in folders else folder_since(place.at, place.at, about.path)
    if not at:
        return place._replace(base=GONE, at="")
    if at == about.path or not (Path(at) / place.path).exists() and (Path(about.path) / place.path).exists():
        return place._replace(at="")
    return place._replace(at=at)


def _inside(path: str, empty: bool = False) -> bool:
    parts = PurePosixPath(path).parts
    return (bool(parts) or empty) and not path.startswith("/") and ".." not in parts


class Store:
    """The backups of one game. Everything here reads or writes files, so it is not for the thread of the window."""

    def __init__(self, app_id: str, share_dir: Optional[Path] = None) -> None:
        if not (app_id.isascii() and app_id.isdigit()):
            raise ValueError(f"{app_id!r} is no number of a game")
        self.folder = saves_dir(share_dir) / app_id

    def about(self) -> About:
        stored = self._about()
        return stored._replace(chosen=_since(stored.chosen, stored))

    def _about(self) -> About:
        """With the chosen places as they are stored."""
        try:
            stored = _object(self.folder / _ABOUT) or {}
            return About(
                str(stored.get("name", "")), str(stored.get("path", "")), _places(stored.get("chosen") or ()), stored.get("auto") is not False,
                tuple((str(old), str(now)) for old, now in stored.get("folders") or ()))
        except (OSError, ValueError, TypeError) as exc:
            logger.warning("Could not read what is noted about the saves of %s: %s", self.folder.name, exc)
            return About()

    def note(self, **changes: Any) -> About:
        """With another ``path``, it also notes where the folders from before are. Raises OSError."""
        self._make()
        with file_lock(self.folder / ".noting", _LOCK_SECONDS):
            before = self._about()
            about = before._replace(**changes)
            if before.path and about.path != before.path:
                folders = dict(before.folders)
                folders.update({now: now for now in (*folders.values(), before.path) if now})  # backups were made there too
                since = {old: now and folder_since(now, before.path, about.path) for old, now in folders.items() if old != about.path}
                about = about._replace(folders=tuple(since.items()))
            if "chosen" in changes:
                about = about._replace(chosen=_stamped(about.chosen, about.path))
            atomic_write_text(self.folder / _ABOUT, json.dumps(about._asdict(), indent=1), mode=0o600)
        return self.about()

    def is_in(self, path: str) -> None:
        """The game's folder now, before anything is read. Another one is noted right away, while the folder from before can tell why."""
        noted = self._about().path
        if noted and path and noted != path:
            self.note(path=path)

    def _make(self) -> None:
        self.folder.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.folder.mkdir(exist_ok=True, mode=0o700)

    # -- the backups

    def backups(self) -> List[Backup]:
        """The newest first. One that can't be read is left out and left alone."""
        found, about = [], self._about()
        for folder in self._backup_folders():
            try:
                found.append(_read(folder, about))
            except (OSError, ValueError, TypeError, KeyError) as exc:
                logger.warning("The backup %s can't be used: %s", folder, exc)
        return sorted(found, key=lambda backup: backup.number, reverse=True)

    def _backup_folders(self) -> List[Path]:
        try:
            return [Path(entry.path) for entry in os.scandir(self.folder) if _NAME.fullmatch(entry.name) and entry.is_dir(follow_symlinks=False)]
        except (FileNotFoundError, NotADirectoryError):
            return []

    def last(self) -> float:
        """When the newest backup was made, 0 without one. Reads only that one."""
        for folder in sorted(self._backup_folders(), key=lambda each: int(each.name.split("-")[0]), reverse=True):
            with contextlib.suppress(OSError, ValueError, TypeError, KeyError):
                return _read(folder, About()).made
        return 0.0

    @contextlib.contextmanager
    def _alone(self, roots: Roots, places: Sequence[Place]) -> Iterator[None]:
        """Nobody else uses the backups, and no patch swaps the folder of the game meanwhile."""
        self._make()
        with contextlib.ExitStack() as stack:
            # A restore that was cut off is finished first, and that one may go into the game's folder.
            if roots.game is not None and (any(place.base == GAME for place in places) or self.was_cut_off()):
                try:
                    stack.enter_context(install_lock(roots.game, timeout=_INSTALL_SECONDS))
                except InstallLockTimeout as exc:
                    raise SavesError("Furokuya is changing this game right now. Try again when that is done.") from exc
            if not stack.enter_context(file_lock(self.folder / ".lock", _LOCK_SECONDS)):
                raise SavesError("Another Furokuya is working on these saves. Try again in a moment.")
            yield

    def back_up(self, roots: Roots, places: Sequence[Place], why: str, seconds: Optional[int] = None) -> Optional[Backup]:
        """None when the newest backup has the same files already. Raises SavesError, and OSError when a drive does."""
        with self._alone(roots, places):
            self._sweep()
            if self.was_cut_off():
                self._finish(roots)
            return self._back_up(roots, tuple(places), why, seconds)[0]

    def _sweep(self) -> None:
        """What is left of a backup that was cut off, or one that was being deleted."""
        for entry in os.scandir(self.folder):
            if entry.name.startswith((_NEW, _OLD)):
                left = remove_tree(Path(entry.path))
                if left:
                    logger.warning("Could not delete %s: %s", entry.path, left)

    def _back_up(
        self, roots: Roots, places: Tuple[Place, ...], why: str, seconds: Optional[int] = None, keep: str = "",
    ) -> Tuple[Optional[Backup], Backup]:
        """The new backup, or None, and the one that has the files now. ``keep`` is not deleted for it."""
        exact = why == BEFORE  # the files are replaced next, so the size and the time alone are not enough
        before = self.backups()
        last = before[0] if before else None
        if last is not None and why != PLAYED and not _whole(last):
            logger.warning("The backup %s is damaged, so the next one shares nothing with it", last.folder)
            last = None
        for place in places:
            folder = folder_of(place, roots)
            if folder is not None:
                _delete_left(folder)
        new = Path(tempfile.mkdtemp(prefix=_NEW, dir=self.folder))
        try:
            for attempt in range(_TRIES):
                now = _present(roots, places)
                if not now:
                    raise NothingThere("There are no saves in the folder yet.")
                if too_much(list(now.values())):
                    raise SavesError("There is far too much in the save folder. Choose the one with only the saves.")
                if last is not None and not exact and last.places == places and {key: File(file.size, file.mtime) for key, file in last.files.items()} == now:
                    return None, last
                copied = self._copy(roots, places, now, new, last, exact)
                if copied is not None:
                    break
                time.sleep(0.5)
            else:
                raise SavesError("The game is writing its saves right now. Try again in a moment.")
            if last is not None and last.places == places and _same(last.files, copied):
                return None, last  # only the times are new
            made = time.time()
            numbers = [int(folder.name.split("-")[0]) for folder in self._backup_folders()]
            number = max(numbers, default=0) + 1
            stored = {
                "version": 1, "made": made, "why": why, "seconds": seconds, "places": _stamped(places, str(roots.game or "")),
                "files": [[place, path, *file] for (place, path), file in copied.items()],
            }
            (new / _LIST).write_text(json.dumps(stored), encoding="utf-8")
            flush_tree(new, new.with_name("nothing"))
            folder = self.folder / f"{number:06d}-{time.strftime('%Y%m%d-%H%M%S', time.gmtime(made))}"
            os.rename(new, folder)
            fsync_dir(self.folder)
        finally:
            if new.exists():
                remove_tree(new)
        backup = Backup(folder, number, made, why, seconds, places, copied)
        self._prune(backup, [each for each in before if each.name != keep])
        return backup, backup

    def _copy(
        self, roots: Roots, places: Tuple[Place, ...], now: Mapping[Key, File], new: Path, last: Optional[Backup], exact: bool,
    ) -> Optional[Dict[Key, Saved]]:
        """None when a file changed meanwhile. A file that is in the last backup already takes no room a second time."""
        copied: Dict[Key, Saved] = {}
        remove_tree(new / _FILES)
        for key, file in now.items():
            number, path = key
            target = new / _FILES / str(number) / path
            target.parent.mkdir(parents=True, exist_ok=True)
            old = last.files.get(key) if last is not None and last.places == places else None
            if last is not None and old is not None and (old.size, old.mtime) == file:
                with contextlib.suppress(OSError):
                    if os.stat(last.path(key)).st_size == old.size and (not exact or _hash(_at(roots, places, key)) == old.sha256):
                        os.link(last.path(key), target)
                        copied[key] = old
                        continue
            source = _at(roots, places, key)
            try:
                digest = _copy_file(source, target)
                info = os.stat(source)
            except FileNotFoundError:
                return None
            if (info.st_size, info.st_mtime_ns) != file or os.stat(target).st_size != file.size:
                return None
            copied[key] = Saved(file.size, file.mtime, digest)
        return copied if _present(roots, places) == now else None

    def _prune(self, new: Backup, before: Sequence[Backup]) -> None:
        """Delete the oldest of this kind. Nothing depends on them: each backup has all its files."""
        if new.why not in _PRUNED:
            return
        for backup in [each for each in before if each.why == new.why][KEEP - 1:]:
            gone = backup.folder.with_name(_OLD + backup.name)
            try:
                os.rename(backup.folder, gone)
                remove_tree(gone)
            except OSError as exc:
                logger.warning("Could not delete the old backup %s: %s", backup.folder, exc)

    # -- the way back

    def restore(self, roots: Roots, name: str, places: Sequence[Place], require_closed: Callable[[], None]) -> Optional[Backup]:
        """Make the saves those of this backup. Returns the backup of what was there, None when there was nothing.

        ``places`` are those of the game now, which are backed up too. ``require_closed`` raises when the game runs.
        Raises SavesError, whose message says how the saves are now.
        """
        folder = self.folder / name
        if not _NAME.fullmatch(name):
            raise ValueError(name)
        try:
            backup = _read(folder, self._about())
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise SavesError("This backup can't be read. Your saves are as they were.") from exc
        every = together(backup.places, places, roots)
        with self._alone(roots, every):
            require_closed()
            self._sweep()
            if self.was_cut_off():
                self._finish(roots)
            _check(backup, roots)
            now: Optional[Backup] = None
            try:
                _new, now = self._back_up(roots, every, BEFORE, keep=name)
            except NothingThere:
                pass
            except SavesError:
                raise
            except OSError as exc:
                raise SavesError(f"Your saves could not be backed up first, so nothing was changed: {exc.strerror or exc}.") from exc
            self._put(roots, backup, now, require_closed)
            return now

    def _put(self, roots: Roots, backup: Backup, now: Optional[Backup], require_closed: Callable[[], None]) -> None:
        """Change the files. What fails is taken back."""
        note = self.folder / _RESTORING
        known = [each for each in (now, backup) if each is not None]
        staged: List[Path] = []
        try:
            ready = _stage(roots, backup, known, staged)
            require_closed()
            atomic_write_text(note, json.dumps({"to": backup.name, "before": now.name if now is not None else ""}), mode=0o600)
            _replace(roots, backup, ready, known)
        except BaseException as exc:
            if note.exists():
                self._take_back(roots, backup, now, exc)
            if isinstance(exc, FurokuyaError) or not isinstance(exc, Exception):
                raise
            logger.error("The saves were not restored", exc_info=True)
            raise SavesError(f"{_reason(exc)} Your saves are as they were.") from exc
        finally:
            for folder in staged:
                remove_tree(folder)
        try:
            note.unlink()
        except OSError as exc:  # it is done. Doing it a second time changes nothing
            logger.warning("Could not delete the note about a finished restore: %s", exc)
        fsync_dir(self.folder)

    def _take_back(self, roots: Roots, backup: Backup, now: Optional[Backup], failed: BaseException) -> None:
        known = [each for each in (now, backup) if each is not None]
        back = now if now is not None else backup._replace(files={})
        staged: List[Path] = []
        try:
            _replace(roots, back, _stage(roots, back, known, staged), known)
            (self.folder / _RESTORING).unlink()
        except Exception as exc:
            logger.error("The saves could not be put back after a failed restore", exc_info=True)
            where = f" The saves from before are safe in {now.folder / _FILES}." if now is not None else ""
            raise SavesError(
                f"{_reason(failed)} Some saves are changed already, and they could not be put back: {_reason(exc)}{where} "
                "Furokuya tries again when you open this page.") from failed
        finally:
            for folder in staged:
                remove_tree(folder)

    def was_cut_off(self) -> bool:
        return (self.folder / _RESTORING).exists()

    def finish(self, roots: Roots, require_closed: Callable[[], None]) -> bool:
        """Finish a restore that was cut off. False when the saves are left as they are, because they are newer."""
        places = [place for backup in self.backups() for place in backup.places]
        with self._alone(roots, places):
            require_closed()
            return self._finish(roots)

    def _finish(self, roots: Roots) -> bool:
        note = self.folder / _RESTORING
        try:
            stored = _object(note) or {}
        except ValueError:
            stored = {}
        by_name = {backup.name: backup for backup in self.backups()}
        backup, now = by_name.get(str(stored.get("to"))), by_name.get(str(stored.get("before")))
        if backup is None or stored.get("before") and now is None or any(place.base == GONE for place in backup.places):
            note.unlink(missing_ok=True)
            return False
        known = [each for each in (now, backup) if each is not None]
        staged: List[Path] = []
        try:
            _check(backup, roots)
            _replace(roots, backup, _stage(roots, backup, known, staged), known)
        except (_Newer, _Damaged) as exc:  # most likely the game was played since. What is there is backed up like any other saves
            logger.warning("A restore that was cut off stays as it is: %s", exc)
            note.unlink()
            return False
        finally:
            for folder in staged:
                remove_tree(folder)
        note.unlink()
        fsync_dir(self.folder)
        return True


class _Newer(SavesError):
    """A file that is there now is in none of the backups."""

    def __init__(self, path: Path) -> None:
        super().__init__(f"{path.name} has changed just now, so the restore was stopped. Close the game, then try again.")


# ---------------------------------------------------------------- the steps of a restore


class _Damaged(SavesError):
    def __init__(self, path: str) -> None:
        super().__init__(f"This backup is damaged: {path} is not as it was saved. Your saves are as they were.")


def _check(backup: Backup, roots: Roots) -> None:
    """Nothing is changed for a backup that is damaged, or whose folder is not known now."""
    for place in backup.places:
        if folder_of(place, roots) is None:
            raise SavesError(
                "The game has no Proton folder yet. Start it once, close it, then try again." if place.base == "prefix"
                else "The folder of these saves is not there now. Your saves are as they were.")
    for key, file in backup.files.items():
        if not _good(backup, key, file):
            raise _Damaged(key[1])


def _good(backup: Backup, key: Key, file: Saved) -> bool:
    try:
        return _hash(backup.path(key)) == file.sha256
    except OSError:
        return False


def _whole(backup: Backup) -> bool:
    return all(_good(backup, key, file) for key, file in backup.files.items())


def _stage(roots: Roots, backup: Backup, known: Sequence[Backup], staged: List[Path]) -> Dict[Key, Path]:
    """Copy what will change beside the place it goes to. The longest part, and the one that can run out of room."""
    ready: Dict[Key, Path] = {}
    for index, place in enumerate(backup.places):
        root = folder_of(place, roots)
        assert root is not None  # _check
        live = files_in(place, root)
        for path, file in live.items():
            _require_known(root / path, file, place, path, known)
        wanted = {path: saved for (number, path), saved in backup.files.items() if number == index}
        changed = {
            path: file for path, file in wanted.items() if path not in live or not _is(root / path, live[path], file)
        }
        _delete_left(root)
        if not changed:
            continue
        root.mkdir(parents=True, exist_ok=True)
        folder = Path(tempfile.mkdtemp(prefix=f"{OWN_FILES}restore-", dir=root))
        staged.append(folder)
        for number, (path, saved) in enumerate(changed.items()):
            copy = folder / str(number)
            if _copy_file(backup.path((index, path)), copy) != saved.sha256:
                raise _Damaged(path)
            handle = os.open(copy, os.O_RDONLY)
            try:
                os.fsync(handle)
            finally:
                os.close(handle)
            ready[index, path] = copy
    return ready


def _delete_left(root: Path) -> None:
    """The copies beside the saves of a restore that was cut off."""
    for entry in os.scandir(root) if root.is_dir() else ():
        if entry.name.startswith(f"{OWN_FILES}restore-"):
            remove_tree(Path(entry.path))


def _replace(roots: Roots, backup: Backup, ready: Mapping[Key, Path], known: Sequence[Backup]) -> None:
    """Every file that goes is in one of the ``known`` backups. That is checked right before each."""
    changed = set()
    for index, place in enumerate(backup.places):
        root = folder_of(place, roots)
        assert root is not None
        live = files_in(place, root)
        for path, file in live.items():
            if (index, path) in backup.files:
                continue
            _require_known(root / path, _now(root / path), place, path, known)
            os.unlink(root / path)
            changed.add((root / path).parent)
        for (number, path), copy in ready.items():
            if number != index:
                continue
            target = root / path
            if path in live:
                _require_known(target, _now(target), place, path, known)
            elif os.path.lexists(target) and not target.is_dir():
                raise _Newer(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_dir() and not any(target.iterdir()):
                target.rmdir()
            os.replace(copy, target)
            changed.add(target.parent)
    for folder in changed:
        fsync_dir(folder)


def _now(path: Path) -> File:
    info = os.stat(path)
    return File(info.st_size, info.st_mtime_ns)


def _require_known(target: Path, file: File, place: Place, path: str, known: Sequence[Backup]) -> None:
    for backup in known:
        saved = backup.files.get((backup.places.index(place), path)) if place in backup.places else None
        if saved is not None and _is(target, file, saved):
            return
    raise _Newer(target)


def _is(path: Path, file: File, saved: Saved) -> bool:
    return file.size == saved.size and _hash(path) == saved.sha256


# ---------------------------------------------------------------- files


def _present(roots: Roots, places: Sequence[Place]) -> Dict[Key, File]:
    found: Dict[Key, File] = {}
    for index, place in enumerate(places):
        folder = folder_of(place, roots)
        for path, file in files_in(place, folder).items() if folder is not None else ():
            found[index, path] = file
    return found


def present(roots: Roots, places: Sequence[Place]) -> Dict[Key, File]:
    """The saves as they are now. Raises OSError when a folder can't be read."""
    return _present(roots, places)


def together(places: Sequence[Place], others: Sequence[Place], roots: Roots) -> Tuple[Place, ...]:
    """The places and those of the others that are not the same folder by another name."""
    known = {(folder_of(place, roots), place.named) for place in places}
    return (*places, *(place for place in others if place not in places and (folder_of(place, roots), place.named) not in known))


def _at(roots: Roots, places: Sequence[Place], key: Key) -> Path:
    folder = folder_of(places[key[0]], roots)
    assert folder is not None  # _present found the file there
    return folder / key[1]


def _same(one: Mapping[Key, Saved], other: Mapping[Key, Saved]) -> bool:
    return {key: file.sha256 for key, file in one.items()} == {key: file.sha256 for key, file in other.items()}


def _read(folder: Path, about: About) -> Backup:
    stored = _object(folder / _LIST)
    if stored is None or stored["version"] != 1:
        raise ValueError("there is no list of its files that this Furokuya knows")
    files = {(int(place), str(path)): Saved(int(size), int(mtime), str(digest)) for place, path, size, mtime, digest in stored["files"]}
    places = _since(_places(stored["places"]), about)
    if not all(0 <= index < len(places) and _inside(path) for index, path in files):
        raise ValueError("a file leads somewhere else")
    seconds = stored.get("seconds")
    return Backup(
        folder, int(folder.name.split("-")[0]), float(stored["made"]), str(stored["why"]), int(seconds) if seconds else None, places, files)


def _hash(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while block := handle.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def _copy_file(source: Path, target: Path) -> str:
    """With its time. Returns the hash of what was copied."""
    digest = hashlib.sha256()
    with open(source, "rb") as read, open(target, "xb") as write:
        while block := read.read(1 << 20):
            digest.update(block)
            write.write(block)
    info = os.stat(source)
    with contextlib.suppress(OSError):  # a card without permissions
        os.chmod(target, stat.S_IMODE(info.st_mode) | stat.S_IRUSR | stat.S_IWUSR)
    os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns))
    return digest.hexdigest()


def _reason(exc: BaseException) -> str:
    text = (exc.strerror if isinstance(exc, OSError) else "") or str(exc) or type(exc).__name__
    return text if text.endswith(".") else f"{text}."


def places_now(store: Store, look: Callable[[], Looked]) -> Tuple[Tuple[Place, ...], bool]:
    """Where the saves are, and whether that is clear. When it no longer is, the places of the last backup go on."""
    chosen = tuple(place for place in store.about().chosen if place.base != GONE) or look().sure
    if chosen:
        return chosen, True
    last = next((backup.places for backup in store.backups() if backup.why != BEFORE), ())
    return tuple(place for place in last if place.base != GONE), False


# ---------------------------------------------------------------- games that were added to Steam again


def adopt(app_id: str, path: str, in_library: Sequence[str], share_dir: Optional[Path] = None) -> None:
    """A game that was removed from Steam and added again has another number. Its backups are found by its folder."""
    store = Store(app_id, share_dir)
    if not path or store.folder.exists():
        return
    try:
        others = [entry.name for entry in os.scandir(store.folder.parent) if entry.name.isdigit() and entry.name not in in_library]
    except OSError:
        return
    same = [name for name in others if Store(name, share_dir).about().path == path]
    if len(same) == 1:
        try:
            os.rename(store.folder.with_name(same[0]), store.folder)
        except OSError as exc:
            logger.warning("The backups of %s could not be taken over: %s", same[0], exc)
