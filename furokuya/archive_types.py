"""The archive types the patch engine unpacks, for the engine and the patch scan alike."""

import re
from typing import Dict, List, Tuple

TAR_SUFFIXES = (".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz")
ARCHIVE_SUFFIXES = (".zip", *TAR_SUFFIXES, ".7z", ".rar")

_PIECE = re.compile(r"\.\d{3}$")
_RAR_VOLUME = re.compile(r"\.part(\d+)(?=\.rar$)", re.IGNORECASE)


def is_archive(name: str) -> bool:
    return name.lower().endswith(ARCHIVE_SUFFIXES)


def is_split_piece(name: str) -> bool:
    """True for ``Sample.7z.001``: a piece the engine cannot unpack."""
    return bool(_PIECE.search(name)) and is_archive(_PIECE.sub("", name))


def strip_archive_suffix(name: str) -> str:
    plain = _PIECE.sub("", name) if is_split_piece(name) else name
    lower = plain.lower()
    suffix = max((s for s in ARCHIVE_SUFFIXES if lower.endswith(s)), key=len, default="")
    return plain[:len(plain) - len(suffix)] if suffix else name


def later_volume(name: str) -> Tuple[str, int]:
    """``("Sample.rar", 2)`` for ``Sample.part2.rar``, and ``(name, 0)`` when it is no later volume."""
    volume = _RAR_VOLUME.search(name)
    if volume is None or int(volume.group(1)) < 2:
        return name, 0
    return _RAR_VOLUME.sub("", name), int(volume.group(1))


def first_volumes(names: List[str]) -> Dict[str, str]:
    """The archives in ``names``, each split one once, by its first volume.

    The value is the name to match a game with. Of ``Sample.part1.rar`` and
    ``Sample.part2.rar`` that is ``Sample.rar``. The number of a single
    ``Sample.part1.rar`` may be the game's own part, so it stays. So do those of
    ``Sample.part2.rar`` and ``Sample.part3.rar`` when there is no first volume.
    """
    volumes: Dict[str, List[str]] = {}
    result: Dict[str, str] = {}
    for name in names:
        if not is_archive(name):
            continue
        if _RAR_VOLUME.search(name):
            volumes.setdefault(_RAR_VOLUME.sub("", name).lower(), []).append(name)
        else:
            result[name] = name
    for pieces in volumes.values():
        first = min(pieces, key=lambda name: int(_RAR_VOLUME.findall(name)[0]))
        if later_volume(first)[1]:
            result.update((piece, piece) for piece in pieces)
        else:
            result[first] = first if len(pieces) == 1 else _RAR_VOLUME.sub("", first)
    return {name: result[name] for name in names if name in result}
