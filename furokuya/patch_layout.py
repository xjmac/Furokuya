"""Finds out where the files of an archive belong when nothing but the archive says so.

Many patches are packed as one folder, such as ``Sample VN Patch 1.02/``, and
their readme says to copy what is in it into the game. Furokuya leaves such a
folder out when its contents plainly belong into the game folder itself. It
compares with the game's own files, not with what an earlier patch added.
"""

import filecmp
import re
from pathlib import Path
from typing import AbstractSet, Dict, List

from .backup_manager import BackupManager
from .installed_names import windows_key

# Files about a patch. They say nothing about where it belongs.
_TEXTS = frozenset(".txt .md .nfo .rtf .pdf .doc .docx .htm .html .url .md5 .sfv .sha256".split())
_PICTURES = frozenset(".jpg .jpeg .png .gif .bmp .webp .ico".split())
_NOT_OF_THE_PATCH = frozenset({"__macosx", ".ds_store", "thumbs.db", "desktop.ini"})
# Archives that engines read from a fixed folder, each under its own number or name.
_ENGINE_DATA = re.compile(r"(\.(?:xp3|arc|rpa|noa|npa|int|ypf|gxp|wolf|nsa|sar|pfs))(?:\.\d+)?$", re.IGNORECASE)


def _engine_data(name: str) -> str:
    """The type of an engine's archive, such as ``.xp3``, or "" for any other file."""
    match = _ENGINE_DATA.search(name)
    return match[1].lower() if match else ""


def _parts(folder: Path) -> List[Path]:
    """What is in an unpacked folder, without what macOS and Windows put there by themselves."""
    return sorted(path for path in folder.iterdir() if path.name.lower() not in _NOT_OF_THE_PATCH)


def _is_about_it(path: Path) -> bool:
    return not path.is_dir() and path.suffix.lower() in _TEXTS | _PICTURES


def _own_entries(game: Path, root: Path, earlier: AbstractSet[str]) -> Dict[str, bool]:
    """The entries of ``game`` that an earlier patch did not add, and whether each is a folder."""
    own: Dict[str, bool] = {}
    for path in game.iterdir():
        rel = path.relative_to(root).as_posix()
        if BackupManager.is_furokuya_entry(rel):
            continue
        if path.is_symlink() or not path.is_dir():
            if rel not in earlier:
                own[windows_key(path.name)] = path.is_dir()
        elif any(
            (Path(folder) / name).relative_to(root).as_posix() not in earlier
            for folder, _dirs, files in BackupManager.walk_tree(path) for name in files
        ):
            own[windows_key(path.name)] = True
    return own


def _fits(parts: List[Path], own: Dict[str, bool]) -> bool:
    """True when one of ``parts`` is in the game too, or is an engine's archive of a type that lies there."""
    data = {_engine_data(name) for name, is_folder in own.items() if not is_folder} - {""}
    return any(
        own.get(windows_key(path.name)) == path.is_dir() and (path.is_dir() or path.suffix.lower() not in _TEXTS)
        or (not path.is_dir() and _engine_data(path.name) in data)
        for path in parts
    )


def contents_for_game(unpacked: Path, game: Path, root: Path, earlier: AbstractSet[str]) -> Path:
    """The folder of an unpacked archive whose contents belong into ``game``.

    That is ``unpacked``, unless it holds only one folder, apart from texts and
    pictures, and only what is in that folder fits the game. ``root`` is the
    whole game, and ``earlier`` has the files earlier patches added to it.
    """
    own = _own_entries(game, root, earlier)
    folder = unpacked
    while True:
        parts = _parts(folder)
        if _fits(parts, own):
            return folder
        rest = [path for path in parts if not _is_about_it(path)]
        if len(rest) != 1 or not rest[0].is_dir():
            return unpacked
        folder = rest[0]


def only_new_folders(contents: Path, game: Path, root: Path, earlier: AbstractSet[str]) -> List[str]:
    """The folders that take in all of a patch though the game has none of them. Empty when that is not so."""
    parts = [path for path in _parts(contents) if not _is_about_it(path)]
    own = _own_entries(game, root, earlier)
    if any(not path.is_dir() or windows_key(path.name) in own for path in parts):
        return []
    return [path.name for path in parts]


def remove_misplaced(unpacked: Path, game: Path, root: Path, earlier: AbstractSet[str]) -> List[str]:
    """Delete what an earlier Furokuya installed of this archive together with its outer folder.

    Only files that Furokuya recorded as added and that are still the same as in
    the archive go. Returns their paths in ``root``.
    """
    removed: List[str] = []
    for folder, _dirs, files in BackupManager.walk_tree(unpacked):
        for name in files:
            source = Path(folder) / name
            target = game / source.relative_to(unpacked)
            rel = target.relative_to(root).as_posix()
            if (
                rel in earlier
                and not BackupManager.is_protected_save_path(rel)
                and target.parent.resolve() == (root.resolve() / rel).parent  # not through a linked folder
                and target.is_file() and not target.is_symlink()
                and filecmp.cmp(source, target, shallow=False)
            ):
                target.unlink()
                BackupManager.prune_empty_parents(root, target)
                removed.append(rel)
    return removed
