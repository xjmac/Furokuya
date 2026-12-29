"""Recognises installers made with Inno Setup, and fetches the program that unpacks them.

innoextract is not part of Furokuya. It is downloaded the first time a patch
needs it: the official release, checked against the checksums below.
"""

import hashlib
import io
import logging
import os
import platform
import re
import struct
import tarfile
import tempfile
from pathlib import Path
from typing import Callable, Optional, Tuple

import requests

from .exceptions import PatchExtractionError
from .version import get_version

logger = logging.getLogger(__name__)

VERSION = "1.9"
_FOLDER = f"innoextract-{VERSION}-linux"
# The same file at both addresses. The author's own site is asked when GitHub does not answer.
URLS = (
    f"https://github.com/dscharrer/innoextract/releases/download/{VERSION}/{_FOLDER}.tar.xz",
    f"https://constexpr.org/innoextract/files/{_FOLDER}.tar.xz",
)
# docs/INNOEXTRACT.md says how these were checked.
ARCHIVE_SIZE = 890320
ARCHIVE_SHA256 = "008efe5011476ccc4aae17c3e22038b5a1bc5c7aad2b9d4d869537bf3874d21f"
PROGRAM_SHA256 = "7a8ad941deeb0de8d1f804830f339fd17e27cfbce473615d79d1d65c106884e9"
_TIMEOUT = 30  # seconds without any answer

# The newest format innoextract 1.9 reads. Inno Setup 6.1 and 6.2 write it; 6.3 has a new one.
NEWEST_FORMAT = (6, 1)

# So that an installer runs without questions and puts its files into the game.
SILENT_ARGS = ("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/DIR={game_dir_win}")

# Files an installer renames after unpacking them, which innoextract cannot see.
# The game does not look at them under the name they have in the installer.
RENAMES = {
    "muvluv16.rio.drcruo1": "muvluv16.rio.ruo1",  # Muv-Luv, Director's Cut
}
# Files of such an installer that are left out when the game has its own.
# Muv-Luv's patch brings an older program, and with that the game does not show the patch.
KEEP_OF_GAME = {
    "muvluv16.rio.drcruo1": ("muvluv16.exe",),
}

Format = Tuple[int, ...]
# ``read(offset, size)`` gives the bytes there, fewer at the end of the file.
Read = Callable[[int, int], bytes]

_MARK = b"Inno Setup Setup Data ("
_MARKED = re.compile(re.escape(_MARK) + rb"(\d+(?:\.\d+){1,3})")
_TABLE = b"rDlPtS"
_MAX_RESOURCES = 8 * 1024 * 1024
_BLOCK = 1024 * 1024


def _format_in(data: bytes) -> Optional[Format]:
    found = _MARKED.search(data)
    return tuple(int(part) for part in found.group(1).split(b".")) if found else None


def _resources(read: Read) -> bytes:
    """The resource section of a Windows program, or nothing."""
    head = read(0, 4096)
    if head[:2] != b"MZ" or len(head) < 64:
        return b""
    start = struct.unpack_from("<I", head, 60)[0]
    if head[start:start + 4] != b"PE\0\0" or len(head) < start + 24:
        return b""
    count, table = struct.unpack_from("<H", head, start + 6)[0], struct.unpack_from("<H", head, start + 20)[0]
    for number in range(count):
        entry = head[start + 24 + table + 40 * number:][:40]
        if len(entry) == 40 and entry[:8].rstrip(b"\0") == b".rsrc":
            size, offset = struct.unpack_from("<II", entry, 16)
            return read(offset, min(size, _MAX_RESOURCES))
    return b""


def quick_format(read: Read) -> Optional[Format]:
    """The format of an Inno Setup installer, or None when the file is none.

    Reads only a small part of the file, so it suits a scan of a network share.
    """
    resources = _resources(read)
    table = resources[resources.find(_TABLE):][:64] if _TABLE in resources else b""
    if len(table) < 48:
        return None
    # Where the setup data begins. Since Inno Setup 6.5 the table has longer numbers.
    longer = struct.unpack_from("<I", table, 12)[0] >= 2
    offset = struct.unpack_from("<Q", table, 40)[0] if longer else struct.unpack_from("<I", table, 32)[0]
    data = read(offset, 64) if offset < 1 << 62 else b""
    return _format_in(data) if data.startswith(_MARK) else None


def quick_file_format(path: Path) -> Optional[Format]:
    """``quick_format`` for a file on this computer."""
    try:
        with open(path, "rb") as handle:
            def read(offset: int, size: int) -> bytes:
                handle.seek(offset)
                return handle.read(size)

            return quick_format(read)
    except OSError as exc:
        logger.warning("Could not look into %s: %s", path.name, exc)
        return None


def file_format(path: Path) -> Optional[Format]:
    """Like ``quick_format`` for a file on this computer. Looks through all of it if it must."""
    found = quick_file_format(path)
    if found:
        return found
    try:
        with open(path, "rb") as handle:
            before = b""
            while block := handle.read(_BLOCK):
                found = _format_in(before + block)
                if found:
                    return found
                before = block[-64:]
    except OSError as exc:
        logger.warning("Could not look into %s: %s", path.name, exc)
    return None


def is_readable(found: Format) -> bool:
    """Whether innoextract 1.9 can unpack an installer of this format."""
    return found[:2] <= NEWEST_FORMAT


def _fetch(url: str) -> bytes:
    headers = {"User-Agent": f"Furokuya/{get_version()} (+https://github.com/xjmac/Furokuya)"}
    with requests.get(url, headers=headers, timeout=_TIMEOUT, stream=True) as response:
        response.raise_for_status()
        data = b""
        for chunk in response.iter_content(chunk_size=65536):
            data += chunk
            if len(data) > ARCHIVE_SIZE:
                break
    if hashlib.sha256(data).hexdigest() != ARCHIVE_SHA256:
        raise ValueError("the file is not the official release")
    return data


def _put(folder: Path, name: str, data: bytes, mode: int) -> Path:
    """Write a file so that it is there complete or not at all."""
    handle, temporary = tempfile.mkstemp(prefix=f".{name}.", dir=folder)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, folder / name)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return folder / name


def download(folder: Path) -> str:
    """Put innoextract into ``folder`` and return its path."""
    if platform.machine().lower() not in ("x86_64", "amd64"):
        raise PatchExtractionError(
            "This patch needs innoextract. Furokuya can only download it for x86-64 computers: "
            "install it with your system's package manager, then try again."
        )
    archive, reason = b"", ""
    for url in URLS:
        try:
            archive = _fetch(url)
            break
        except (requests.RequestException, OSError, ValueError) as exc:
            logger.warning("innoextract could not be downloaded from %s: %s", url, exc)
            reason = "the download was damaged" if isinstance(exc, ValueError) and not isinstance(
                exc, requests.RequestException
            ) else "the download did not work"
    if not archive:
        raise PatchExtractionError(
            f"This patch needs innoextract, a small program that unpacks its installer, and {reason}. "
            "Check the internet connection and try again. Furokuya downloads it only once."
        )
    try:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:xz") as tar:
            program, terms = (
                member.read() if member else b""
                for member in map(tar.extractfile, (
                    f"{_FOLDER}/bin/amd64/innoextract", f"{_FOLDER}/license/innoextract.LICENSE",
                ))
            )
        if hashlib.sha256(program).hexdigest() != PROGRAM_SHA256:
            raise ValueError("the program is not the official one")
        folder.mkdir(parents=True, exist_ok=True)
        _put(folder, "innoextract.LICENSE", terms, 0o644)
        return str(_put(folder, "innoextract", program, 0o755))
    except (OSError, KeyError, ValueError, tarfile.TarError) as exc:
        raise PatchExtractionError(f"innoextract could not be installed: {exc}") from exc
