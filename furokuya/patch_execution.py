import contextlib
import errno
import fnmatch
import functools
import os
import json
import posixpath
import re
import shutil
import signal
import stat
import tempfile
import threading
import time
import subprocess
import zlib
from collections import Counter
from pathlib import Path
import logging
from typing import Any, Callable, Dict, Iterator, List, Mapping, NamedTuple, Optional, Set, Tuple, Union

from . import inno_setup, patch_layout, proton_builds, steam_app_state, tool_output, wine_processes
from .archive_types import ARCHIVE_SUFFIXES, TAR_SUFFIXES
from .steam_scanner import SteamScanner
from .backup_manager import BackupManager
from .config_manager import config_snapshot
from .disk_space import SpaceCheck, can_hardlink, tree_size
from .exceptions import (
    BackupError, NetworkError, NotASteamGameError, PatchCopyError, PatchExtractionError, PatchSecurityError,
    PatchSourceError, ProtonExecutionError, FurokuyaError,
)
from .installed_names import InstalledNames
from .types import (
    BACKUP_FULL, BACKUP_LIGHT, BACKUP_NONE, PATCH_APPLY, PATCH_BACK_UP, PATCH_GET_READY, PATCH_PUT_IN_PLACE, GameData, HeldNotes,
    PatchData, Progress, UserNote, file_progress, tell_user,
)
from .utils import ensure_private_cache_dir

logger = logging.getLogger(__name__)

# Logged once Steam validation was started; callers use it to tell a restore
# that started with leftovers (a warning) from one that never reached Steam.
STEAM_VALIDATE_STARTED_MESSAGE = "Steam verification initiated! Steam will validate & restore original files."

# Patch sources are copied here so Proton does not mmap a NAS mount and so
# extraction does not fill the small /tmp tmpfs used on SteamOS. The game
# clone stays a sibling of the install; this directory is not that clone.
PATCH_SOURCE_ROOT = Path.home() / ".cache" / "furokuya" / "patch-sources"


# File names only patches use. An original game may have a plain ``patch.xp3``.
_PATCH_FILE_NAMES = frozenset({
    "patch0x.rpa", "r18.rpa", "patch.rpa", "adult.rpa", "adult.xp3", "adultsonly.xp3", "adult2.xp3",
    "adult_patch.xp3", "patch1.noa", "patch.noa",
})


# Archives of the Artemis engine that patches (but also some official updates) add.
_PATCH_PFS_PATTERNS = ("*.pfs.04*", "*.pfs.05*", "root.pfs.01*")


class _Guesses(NamedTuple):
    """What a patch without a recorded file list may have put into the game."""

    files: List[Path]
    proven: bool  # everything that can be compared with the patch folder is the patch's
    same: List[Path]  # files with the contents of a patch file
    unknown: List[str]  # steps whose files cannot be listed because the patch folder is not there
    unread: List[str]  # steps whose files cannot be listed for another reason


class _SteamPurge(NamedTuple):
    """Outcome of purging a Steam restore stage."""

    leftovers: List[str]  # files that could not be removed, or patch steps that could not be checked
    moved: List[str]  # files moved to the moved-aside folder
    aside_name: str  # dated folder under .furokuya-moved-aside


class _LocalPatchSource:
    """A patch folder on this machine (or a local mount), read for staging.

    A link inside the folder is followed when it leads to something else in the
    folder. One that leads out of it is refused: it could copy private files
    into the game.
    """

    def __init__(self, root: str) -> None:
        self.root = Path(root)

    def check(self, rel: str) -> None:
        # Links that lead out of the patch folder are refused here too, before
        # anything is copied.
        PatchExecutionEngine._resolve_action_source(rel, self.root)

    def check_tree(self, rel: str) -> None:
        """Look at every link in the folder ``rel``, before anything is copied."""
        for _entry, _path, _is_dir in self._tree(rel):
            pass

    def _real(self, entry: str) -> Path:
        """Where ``entry`` really is. Raises when that is outside the patch folder."""
        try:
            real = (self.root / entry).resolve()
        except (OSError, RuntimeError):  # links that go in a circle, before Python 3.13
            real = None
        if real is None or not real.is_relative_to(self.root.resolve()):
            raise PatchSecurityError(f"The patch holds a link that leads outside the patch folder: {entry}")
        return real

    def _tree(self, rel: str) -> Iterator[Tuple[str, Path, bool]]:
        """Everything below the folder ``rel``: its path in the patch folder, its real path, and if it is a folder."""
        waiting: List[Tuple[str, Tuple[Path, ...]]] = [(rel, ())]
        while waiting:
            folder, above = waiting.pop()
            real_folder = self._real(folder)
            if real_folder in above:
                raise PatchSecurityError(f"The patch holds a link that leads back to its own folder: {folder}")
            try:
                names = sorted(os.listdir(real_folder))
            except OSError as exc:
                raise PatchExtractionError(
                    f"Cannot read the folder {folder or '.'} of the patch: {exc.strerror}"
                ) from exc
            for name in names:
                entry = posixpath.join(folder, name)
                path = real_folder / name
                if path.is_symlink():
                    path = self._real(entry)
                    if not path.exists():
                        raise PatchExtractionError(f"The patch holds a link to something that is not there: {entry}")
                is_dir = path.is_dir()
                yield entry, path, is_dir
                if is_dir:
                    waiting.append((entry, (*above, real_folder)))

    def kind(self, rel: str) -> Optional[str]:
        path = self.root / rel if rel else self.root
        if path.is_dir():
            return "dir"
        if path.is_file():
            return "file"
        return None

    def listdir(self, rel: str) -> List[str]:
        path = self.root / rel if rel else self.root
        try:
            return sorted(os.listdir(path))
        except OSError:
            return []

    def size(self, rel: str, kind: str) -> int:
        """Bytes of a file, or of everything in a folder, as it will be copied."""
        if kind == "dir":
            return sum(path.stat().st_size for _entry, path, is_dir in self._tree(rel) if not is_dir)
        return self._real(rel).stat().st_size

    def copy_file(self, rel: str, dest: Path) -> None:
        shutil.copy2(self._real(rel), dest)

    def copy_tree(self, rel: str, dest: Path) -> None:
        dest.mkdir(parents=True, exist_ok=True)
        for entry, path, is_dir in self._tree(rel):
            target = dest / (posixpath.relpath(entry, rel) if rel else entry)
            if is_dir:
                target.mkdir(exist_ok=True)
            else:
                shutil.copy2(path, target)


class _SmbStalled(Exception):
    """Ends a copy that was given up while it still ran."""


class _SmbPatchSource:
    """A patch folder on an SMB share (UNC path), read through smbclient.

    A copy is given up when no more data arrives (``call_smb``). How long it takes
    in all does not matter.
    """

    def __init__(self, root: str) -> None:
        import smbclient

        self.root = root
        self._client = smbclient
        self._server = root.replace("/", "\\").strip("\\").split("\\")[0]
        self._gave_up = False
        self._files = 0
        self._copying: Optional[str] = None

    def _progress(self) -> Tuple[int, int]:
        """Changes as long as data arrives: files begun, and the size of the one being copied."""
        try:
            return self._files, os.lstat(self._copying).st_size if self._copying else 0
        except OSError:
            return self._files, 0

    def _call(self, func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        from .patch_repository import call_smb

        try:
            return call_smb(self._server, func, *args, progress=self._progress, **kwargs)
        except NetworkError:
            self._gave_up = True
            raise

    def _copy_one(self, src: str, dst: str, **kwargs: Any) -> Any:
        """Copy function for ``copytree`` that keeps track of the progress."""
        import smbclient.shutil

        if self._gave_up:
            raise _SmbStalled()
        self._copying = str(dst)
        self._files += 1
        return smbclient.shutil.copy2(src, dst, **kwargs)

    def _unc(self, rel: str) -> str:
        if not rel:
            return self.root
        return self.root.rstrip("\\/") + "\\" + rel.replace("/", "\\")

    def check(self, rel: str) -> None:
        # Paths are already checked lexically; SMB links cannot be resolved here.
        # The server follows them, so they never lead to a file on this machine.
        return None

    def check_tree(self, rel: str) -> None:
        return None

    def kind(self, rel: str) -> Optional[str]:
        try:
            st = self._call(self._client.stat, self._unc(rel))
        except OSError as exc:
            if isinstance(exc, (FileNotFoundError, NotADirectoryError)) or getattr(
                exc, "errno", None
            ) in (errno.ENOENT, errno.ENOTDIR):
                return None
            raise
        return "dir" if stat.S_ISDIR(st.st_mode) else "file"

    def listdir(self, rel: str) -> List[str]:
        return sorted(self._call(self._client.listdir, self._unc(rel)))

    def size(self, rel: str, kind: str) -> int:
        """Bytes of a file, or of everything in a folder. One listing holds the sizes of a whole folder."""
        if kind == "file":
            return int(self._call(self._client.stat, self._unc(rel)).st_size)
        total = 0
        for entry in self._call(lambda: list(self._client.scandir(self._unc(rel)))):
            if entry.is_dir():
                total += self.size(posixpath.join(rel, entry.name), "dir")
            else:
                total += int(entry.stat().st_size)
        return total

    def copy_file(self, rel: str, dest: Path) -> None:
        import smbclient.shutil

        self._copying = str(dest)
        self._files += 1
        self._call(smbclient.shutil.copyfile, self._unc(rel), str(dest))

    def copy_tree(self, rel: str, dest: Path) -> None:
        import smbclient.shutil

        if rel:
            self._call(smbclient.shutil.copytree, self._unc(rel), str(dest), copy_function=self._copy_one)
            return
        # The working folder already exists; copy the share folder item by item.
        for item in self.listdir(""):
            if self.kind(item) == "dir":
                self.copy_tree(item, dest / item)
            else:
                self.copy_file(item, dest / item)


# What an archive may hold beside an installer without being more than that installer.
_BESIDE_INSTALLER = frozenset(
    ".bin .txt .md .nfo .rtf .pdf .doc .docx .htm .html .url .jpg .jpeg .png .gif .bmp .webp .ico .md5 .sfv .sha256".split()
)
_NO_PATCH_NAMES = frozenset({".ds_store", "thumbs.db", "desktop.ini"})
# How many programs of one archive Furokuya looks into.
MAX_PROGRAMS = 10


def tool_bin_dir() -> Path:
    """Directory that holds ``7z`` and ``innoextract`` beside the furokuya launcher.

    ``FUROKUYA_TOOL_BIN`` overrides the install path for tests. The launcher does
    not change ``PATH``, so a daemon started from Decky only sees these tools
    when lookup checks this directory first.
    """
    override = os.environ.get("FUROKUYA_TOOL_BIN")
    if override:
        return Path(override)
    return Path.home() / ".local" / "share" / "furokuya" / "bin"


def resolve_tool(name: str) -> Optional[str]:
    """Return the Furokuya copy of ``name``, or the first executable on ``PATH``."""
    candidate = tool_bin_dir() / name
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return str(candidate)
    return shutil.which(name)


def missing_tool_message(name: str) -> str:
    return (
        f"{name} was not found in {tool_bin_dir()}. "
        f"Run the Furokuya installer again to fetch {name}."
    )


class PatchExecutionEngine:
    """Handles the actual copying of files and execution of Proton patches."""

    _SEVEN_ZIP_LIST_TIMEOUT = 300
    _EXTRACT_TIMEOUT = 900  # 7z and innoextract
    _PROTON_TIMEOUT = 900
    _WINESERVER_KILL_TIMEOUT = 30
    _PROTON_REAP_TIMEOUT = 10
    _PREFIX_IDLE_WAIT = 10

    @staticmethod
    def _reject_slip_name(name: str, extract_dir: Path, label: str) -> None:
        """Name check for zip and tar. Keeps the slip wording existing tests expect."""
        try:
            PatchExecutionEngine._reject_archive_member(name, extract_dir)
        except PatchSecurityError as exc:
            raise PatchSecurityError(
                f"{label} slip detected: {name} attempts to escape target directory"
            ) from exc

    @staticmethod
    def _member_destination(extract_dir: Path, name: str, is_dir: bool) -> Path:
        """Create real parent directories and return the member path.

        Each parent is ``lstat``-ed. A symlink anywhere on the way aborts before
        the member is opened, so a link created earlier in the archive cannot
        receive the next file.
        """
        parts = [part for part in name.replace("\\", "/").split("/") if part not in ("", ".")]
        if not parts or any(part == ".." for part in parts):
            raise PatchSecurityError(f"Archive member escapes the extract directory: {name}")
        current = Path(extract_dir)
        last = len(parts) if is_dir else len(parts) - 1
        for part in parts[:last]:
            current = current / part
            if current.is_symlink():
                raise PatchSecurityError(
                    f"Symlink traversal detected: {part} leads out of the folder it is unpacked to"
                )
            if current.exists():
                if not current.is_dir():
                    raise PatchSecurityError(
                        f"Archive member escapes the extract directory: {name}"
                    )
            else:
                current.mkdir()
        if is_dir:
            return current
        return current / parts[-1]

    # Archive members are copied to disk in pieces of this size, never read whole.
    _MEMBER_CHUNK_BYTES = 1024 * 1024

    @staticmethod
    def _write_new_file(dest: Path, data: Union[bytes, Any], executable: bool = False) -> None:
        """Write ``data`` to a new regular file. Do not follow a symlink at ``dest``.

        ``data`` is bytes or a readable binary stream. A stream is copied in
        ``_MEMBER_CHUNK_BYTES`` pieces, so a multi-GB member is not held in memory.
        ``executable`` is all that is taken over from the archive's permissions.
        """
        if dest.is_symlink():
            raise PatchSecurityError(f"Symlink traversal detected: {dest.name}")
        if dest.exists():
            if not dest.is_file():
                raise PatchSecurityError(f"Archive member escapes the extract directory: {dest.name}")
            dest.unlink()
        fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o755 if executable else 0o644)
        try:
            if isinstance(data, (bytes, bytearray, memoryview)):
                chunks: Any = (data,)
            else:
                chunks = iter(lambda: data.read(PatchExecutionEngine._MEMBER_CHUNK_BYTES), b"")
            for chunk in chunks:
                view = memoryview(chunk)
                while view:
                    written = os.write(fd, view)
                    if written <= 0:
                        raise PatchExtractionError(f"Failed to write archive member: {dest.name}")
                    view = view[written:]
        finally:
            os.close(fd)

    @staticmethod
    def _zip_member_name(info: Any) -> str:
        """Return a zip member's name, decoded the way the archive's author wrote it.

        Members with the UTF-8 flag (bit 11) are used as Python decoded them.
        Others were decoded as cp437; zips made on Japanese Windows store
        Shift-JIS (cp932) names there, so the raw bytes are decoded again:
        as UTF-8 when they are valid UTF-8 (tools that omit the flag), else as
        cp932, else the cp437 name is kept.
        """
        name = info.filename
        if getattr(info, "flag_bits", 0) & 0x800:
            return name
        try:
            raw = name.encode("cp437")
        except UnicodeEncodeError:
            return name
        if raw.isascii():
            return name
        for encoding in ("utf-8", "cp932"):
            try:
                return raw.decode(encoding)
            except UnicodeDecodeError:
                continue
        return name

    @staticmethod
    def _zip_member_is_dir(info: Any, name: str) -> bool:
        return bool(info.is_dir() or name.endswith("/") or name.endswith("\\"))

    @staticmethod
    def _safe_extract_zip(zf: Any, extract_tmp: Path, on_size: Optional[Callable[[int], None]] = None) -> None:
        """Unpack a zip. ``on_size`` gets the unpacked size first, and may raise to stop."""
        infos = zf.infolist()
        names = [PatchExecutionEngine._zip_member_name(info) for info in infos]
        for info, name in zip(infos, names):
            PatchExecutionEngine._reject_slip_name(name, extract_tmp, "Zip")
            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode):
                raise PatchSecurityError(f"Archive member is a link: {name}")
            if getattr(info, "flag_bits", 0) & 0x1:
                raise PatchExecutionEngine._password_error(Path(getattr(zf, "filename", None) or "The zip file").name)
        file_count = 0
        total_bytes = 0
        for info, name in zip(infos, names):
            if PatchExecutionEngine._zip_member_is_dir(info, name):
                continue
            file_count += 1
            total_bytes += info.file_size
        PatchExecutionEngine._reject_declared_bounds(file_count, total_bytes, "Archive")
        if on_size is not None:
            on_size(total_bytes)
        for info, name in zip(infos, names):
            if PatchExecutionEngine._zip_member_is_dir(info, name):
                PatchExecutionEngine._member_destination(extract_tmp, name, True)
                continue
            dest = PatchExecutionEngine._member_destination(extract_tmp, name, False)
            with zf.open(info) as source:
                # A native Linux launcher needs it. Zips from Windows have no Unix permissions here.
                executable = bool((info.external_attr >> 16) & stat.S_IXUSR)
                PatchExecutionEngine._write_new_file(dest, source, executable)

    @staticmethod
    def _extract_tar_manually(tar: Any, extract_tmp: Path) -> None:
        """Write regular tar members without ``extractall``. Used when ``filter`` is absent."""
        for member in tar.getmembers():
            if member.isdir():
                PatchExecutionEngine._member_destination(extract_tmp, member.name, True)
                continue
            if not member.isfile():
                raise PatchSecurityError(f"Archive member is a special file: {member.name}")
            dest = PatchExecutionEngine._member_destination(extract_tmp, member.name, False)
            source = tar.extractfile(member)
            try:
                PatchExecutionEngine._write_new_file(
                    dest, b"" if source is None else source, bool(member.mode & stat.S_IXUSR)
                )
            finally:
                if source is not None:
                    source.close()

    @staticmethod
    def _safe_extract_tar(tar: Any, extract_tmp: Path, on_size: Optional[Callable[[int], None]] = None) -> None:
        """Unpack a tar. ``on_size`` gets the unpacked size first, and may raise to stop."""
        for member in tar.getmembers():
            PatchExecutionEngine._reject_slip_name(member.name, extract_tmp, "Tar")
            if member.issym() or member.islnk():
                raise PatchSecurityError(f"Archive member is a link: {member.name}")
            if not member.isdir() and not member.isfile():
                raise PatchSecurityError(f"Archive member is a special file: {member.name}")
        file_count = 0
        total_bytes = 0
        for member in tar.getmembers():
            if not member.isfile():
                continue
            file_count += 1
            total_bytes += member.size
        PatchExecutionEngine._reject_declared_bounds(file_count, total_bytes, "Archive")
        if on_size is not None:
            on_size(total_bytes)
        try:
            tar.extractall(extract_tmp, filter="data")
        except TypeError as exc:
            if "filter" not in str(exc):
                raise
            PatchExecutionEngine._extract_tar_manually(tar, extract_tmp)

    @staticmethod
    def _validate_extracted_tree(extract_dir: Path) -> None:
        """Validates that all extracted files and symlinks stay strictly within extract_dir."""
        base_resolved = extract_dir.resolve()
        base_str = str(base_resolved)
        for root, dirs, files in BackupManager.walk_tree(extract_dir):
            root_path = Path(root)
            if os.path.commonpath([base_str, str(root_path.resolve())]) != base_str:
                raise PatchSecurityError(f"Directory traversal detected: {root_path.name} leads out of the unpacked files")
            for item in dirs + files:
                item_path = root_path / item
                if item_path.is_symlink():
                    target_resolved = item_path.resolve()
                    if os.path.commonpath([base_str, str(target_resolved)]) != base_str:
                        raise PatchSecurityError(
                            f"Symlink traversal detected: the link {item_path.name} leads out of the unpacked files"
                        )
                else:
                    item_resolved = item_path.resolve()
                    if os.path.commonpath([base_str, str(item_resolved)]) != base_str:
                        raise PatchSecurityError(
                            f"Path traversal detected: {item_path.name} leads out of the unpacked files"
                        )

    @staticmethod
    def _forward_slashes(path: Any) -> str:
        """``path`` from a patch.json with ``/`` between folders. Patches are often written on Windows."""
        return path.replace("\\", "/") if isinstance(path, str) else ""

    @staticmethod
    def _inner_path(path: str) -> Optional[str]:
        """``path`` without ``.`` and ``..`` (``""`` for the folder itself).

        None for an absolute, drive or UNC path and for one that leaves its folder.
        """
        if path.startswith("/") or re.match(r"[A-Za-z]:", path):
            return None
        normal = posixpath.normpath(path)
        if normal == ".." or normal.startswith("../"):
            return None
        return "" if normal == "." else normal

    @staticmethod
    def _destination_rel(destination: Optional[str]) -> str:
        """``destination`` of an action as a path below the game folder (``""`` = that folder)."""
        path = PatchExecutionEngine._forward_slashes(destination)
        marker = "{game_dir}"
        if path == marker or path.startswith(marker + "/"):
            path = path[len(marker):].lstrip("/")
        inner = PatchExecutionEngine._inner_path(path)
        if inner is None or marker in inner:
            raise PatchSecurityError(f"Destination escapes the install directory: {destination}")
        return inner

    @staticmethod
    def _spelled(root: Path, rel: str, owner: str) -> Path:
        """``root/rel`` with each name spelled as it is on disk (see ``InstalledNames``)."""
        names = InstalledNames(owner)
        path = root
        for part in rel.split("/") if rel else []:
            path = path / names.find(path, part)
        return path

    @staticmethod
    def _resolve_action_destination(destination: Optional[str], root: Path, exact: bool = False) -> Path:
        """Resolve a patch destination and require it to stay inside ``root``.

        ``{game_dir}`` stands for ``root``. A relative path is anchored at
        ``root``. ``resolve()`` follows existing symlinks. Nothing is created.
        A folder or file the game spells in another case is found, unless
        ``exact`` asks for the name as the patch has it.
        """
        root_resolved = Path(root).resolve()
        rel = PatchExecutionEngine._destination_rel(destination)
        path = root_resolved / rel if exact else PatchExecutionEngine._spelled(root_resolved, rel, "The game folder")
        resolved = path.resolve()
        if not resolved.is_relative_to(root_resolved):
            raise PatchSecurityError(
                f"Destination escapes the install directory: {destination}"
            )
        return resolved

    @staticmethod
    def _resolve_action_source(source: Optional[str], root: Path) -> Path:
        """Resolve a patch ``source`` and require it to stay inside the patch folder ``root``.

        A relative path is anchored at ``root``; an empty source or ``.`` is
        ``root`` itself. ``..``, absolute paths, and symlinks that lead out of
        ``root`` are refused, so a ``patch.json`` cannot copy or unpack a file
        from elsewhere on the machine. A name in another case is found.
        """
        root_resolved = Path(root).resolve()
        rel = PatchExecutionEngine._source_rel(source)
        resolved = PatchExecutionEngine._spelled(root_resolved, rel, "The patch folder").resolve()
        if not resolved.is_relative_to(root_resolved):
            raise PatchSecurityError(f"Patch source is outside the patch folder: {source}")
        return resolved

    @staticmethod
    def _reject_archive_member(name: str, extract_dir: Path) -> None:
        """Reject a member name that would leave ``extract_dir``. Does not extract."""
        normalized = (name or "").replace("\\", "/").strip()
        if not normalized:
            raise PatchSecurityError("Archive member path is empty")
        drive_prefix = len(normalized) >= 2 and normalized[0].isalpha() and normalized[1] == ":"
        if normalized.startswith("/") or drive_prefix:
            raise PatchSecurityError(f"Archive member escapes the extract directory: {name}")
        if any(part == ".." for part in normalized.split("/")):
            raise PatchSecurityError(f"Archive member escapes the extract directory: {name}")
        extract_resolved = Path(extract_dir).resolve()
        candidate = (extract_resolved / normalized).resolve()
        if not candidate.is_relative_to(extract_resolved):
            raise PatchSecurityError(f"Archive member escapes the extract directory: {name}")

    @staticmethod
    def _run_tool(cmd: list, timeout: int) -> "subprocess.CompletedProcess[str]":
        """Run 7z or innoextract. It gets no input, so it cannot wait for an answer.

        It runs in its own session: Ctrl-C in a terminal, or closing that, reaches
        Furokuya only, which lets a running job finish.
        """
        with wine_processes.tracked_run() as marker:
            try:
                return subprocess.run(
                    cmd,
                    env={**os.environ, wine_processes.MARKER: marker},
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout,
                    start_new_session=True,
                )
            except BaseException:
                wine_processes.kill_marked(marker)  # subprocess.run ends the tool, but not what that started
                raise

    @staticmethod
    def _with_reason(message: str, result: "subprocess.CompletedProcess[str]") -> str:
        """``message`` with what the tool itself said, in one short line."""
        said = tool_output.reason(result.stdout, result.stderr)
        return f"{message}: {said}" if said else f"{message}."

    @staticmethod
    def _password_error(name: str) -> PatchExtractionError:
        return PatchExtractionError(
            f"{name} needs a password, and Furokuya cannot enter one. "
            "Unpack it yourself and put the unpacked files in the patch folder instead."
        )

    @staticmethod
    def _wants_password(result: "subprocess.CompletedProcess[str]") -> bool:
        """True when the output of 7z or innoextract says that a password is missing."""
        output = f"{result.stdout}\n{result.stderr}".lower()
        return any(
            hint in output for hint in ("enter password", "wrong password", "use the --password option")
        )

    @staticmethod
    def _run_archive_listing(cmd: list, archive_name: str) -> str:
        try:
            result = PatchExecutionEngine._run_tool(cmd, PatchExecutionEngine._SEVEN_ZIP_LIST_TIMEOUT)
        except subprocess.TimeoutExpired as exc:
            raise PatchExtractionError("7z timed out after 5 minutes.") from exc
        except OSError as exc:
            raise PatchExtractionError(f"Failed to list archive {archive_name}: {exc}") from exc
        if result.returncode != 0:
            if PatchExecutionEngine._wants_password(result):
                raise PatchExecutionEngine._password_error(archive_name)
            logger.error("7z output:\n%s\n%s", result.stdout, result.stderr)
            raise PatchExtractionError(PatchExecutionEngine._with_reason(
                f"Failed to list archive {archive_name} (code {result.returncode})", result
            ))
        return result.stdout or ""

    @staticmethod
    def _parse_7z_records(stdout: str) -> list:
        """Split ``7z l -ba -slt`` output into ``Key = value`` records.

        Only a line feed ends a line, and a ``Path`` keeps its outer spaces: a
        file name can hold any other character.
        """
        records = []
        current: Dict[str, str] = {}
        for line in stdout.split("\n"):
            if not line.strip():
                if current:
                    records.append(current)
                    current = {}
                continue
            if " = " not in line:
                continue
            key, value = line.split(" = ", 1)
            key = key.strip()
            current[key] = value if key == "Path" else value.strip()
        if current:
            records.append(current)
        return records

    @staticmethod
    def _record_is_link(record: Dict[str, str]) -> bool:
        """True when a 7z record is a symlink or a hard link.

        A Unix mode token such as ``lrwxrwxrwx`` counts. A Windows attribute
        such as ``A`` does not. For RAR5 archives 7z prints the link fields of
        every file, empty for one that is no link, so only a value counts.
        """
        for key, value in record.items():
            if key.lower() in {"symbolic link", "hard link"} and value:
                return True
        for token in record.get("Attributes", "").split():
            if len(token) == 10 and token[0] == "l" and set(token[1:]) <= set("rwxstST-"):
                return True
        return False

    @staticmethod
    def _list_7z_records(archive: Path, tool: str) -> list:
        stdout = PatchExecutionEngine._run_archive_listing(
            [tool, "l", "-ba", "-slt", str(archive)],
            archive.name,
        )
        return PatchExecutionEngine._parse_7z_records(stdout)

    @staticmethod
    def _ignored_7z_paths(archive: Path) -> set:
        return {archive.name, str(archive), str(archive.resolve())}

    @staticmethod
    def _record_is_directory(record: Dict[str, str]) -> bool:
        """True when a 7z record is a directory and should not count toward the file cap.

        A .7z made on Windows has neither a ``Folder`` line nor a Unix mode:
        only the ``D`` of its Windows attributes (``D``, ``DA``) marks a folder.
        A record with contents is a file whatever its attributes say.
        """
        if record.get("Folder", "") == "+":
            return True
        path = record.get("Path", "")
        if path.endswith("/") or path.endswith("\\"):
            return True
        for token in record.get("Attributes", "").split():
            if len(token) == 10 and token[0] == "d" and set(token[1:]) <= set("rwxstST-"):
                return True
        windows = record.get("Attributes", "").split(" ", 1)[0]
        if re.fullmatch(r"[A-Za-z_]*D[A-Za-z_]*", windows) and record.get("Size", "") in ("", "0"):
            return True
        return False

    @staticmethod
    def _reject_declared_bounds(file_count: int, total_bytes: int, label: str) -> None:
        """Refuse a listing or unpacked tree past the documented file or byte ceiling."""
        if file_count > BackupManager.MAX_BOUND_FILES:
            raise PatchExtractionError(
                f"{label} has {file_count} files, over the limit of {BackupManager.MAX_BOUND_FILES}."
            )
        if total_bytes > BackupManager.MAX_BOUND_BYTES:
            raise PatchExtractionError(
                f"{label} declares {total_bytes} bytes, over the limit of {BackupManager.MAX_BOUND_BYTES}."
            )

    @staticmethod
    def _reject_unpacked_tree(extract_dir: Path) -> int:
        """Refuse an unpacked archive or Inno tree before it is merged into the stage. Returns its size.

        Symlinks are not followed and are not counted. The caller deletes the
        temp tree when this raises.
        """
        file_count = 0
        total_bytes = 0
        for root, dirs, files in BackupManager.walk_tree(extract_dir):
            root_path = Path(root)
            dirs[:] = [directory for directory in dirs if not (root_path / directory).is_symlink()]
            for name in files:
                path = root_path / name
                try:
                    if path.is_symlink():
                        continue
                    file_count += 1
                    total_bytes += path.stat().st_size
                except OSError as exc:
                    raise PatchExtractionError(f"Cannot measure unpacked file {name}: {exc}") from exc
        PatchExecutionEngine._reject_declared_bounds(file_count, total_bytes, "The unpacked patch")
        return total_bytes

    @staticmethod
    def _reject_7z_records(records: list, archive: Path, extract_dir: Path) -> int:
        """Reject link members, escaping names, and oversized listings before ``7z x``. Returns the unpacked size.

        A file record with a missing or negative ``Size`` is refused. Directory
        records are checked for path safety and are not counted.
        """
        ignored = PatchExecutionEngine._ignored_7z_paths(archive)
        names = []
        file_count = 0
        total_bytes = 0
        for record in records:
            value = record.get("Path", "")
            if not value or value in ignored:
                continue
            if PatchExecutionEngine._record_is_link(record):
                raise PatchSecurityError(f"Archive member is a link: {value}")
            PatchExecutionEngine._reject_archive_member(value, extract_dir)
            names.append(value)
            if PatchExecutionEngine._record_is_directory(record):
                continue
            try:
                size = int(record.get("Size", ""))
            except (TypeError, ValueError):
                size = -1
            if size < 0:
                raise PatchExtractionError(
                    f"Archive {archive.name} has no declared size for {value}."
                )
            file_count += 1
            total_bytes += size
        if not names:
            raise PatchExtractionError(f"7z listing produced no members: {archive.name}")
        PatchExecutionEngine._reject_declared_bounds(file_count, total_bytes, archive.name)
        return total_bytes

    @staticmethod
    def _require_listed_files(records: list, archive: Path, extract_dir: Path) -> None:
        """Fail when 7z left out a file it listed.

        A few characters are listed differently than they are written (a line
        feed as ``_``). A listed file that is not found under its name therefore
        counts as unpacked when an unlisted file of the same size is there.
        """
        ignored = PatchExecutionEngine._ignored_7z_paths(archive)
        listed: Dict[str, int] = {}
        for record in records:
            path = record.get("Path", "")
            if not path or path in ignored or PatchExecutionEngine._record_is_directory(record):
                continue
            if record.get("Alternate Stream") == "+":
                continue  # extra data of an NTFS file; Linux has no place for it
            listed[posixpath.normpath(path)] = int(record["Size"])
        unlisted: Counter[int] = Counter()
        found: Set[str] = set()
        for root, _dirs, files in BackupManager.walk_tree(extract_dir):
            for name in files:
                path_on_disk = Path(root) / name
                rel = path_on_disk.relative_to(extract_dir).as_posix()
                if rel in listed:
                    found.add(rel)
                else:
                    unlisted[path_on_disk.lstat().st_size] += 1
        missing: List[str] = []
        for rel in sorted(set(listed) - found):
            if unlisted[listed[rel]] > 0:
                unlisted[listed[rel]] -= 1
            else:
                missing.append(rel)
        if missing:
            raise PatchExtractionError(
                f"7z did not unpack every file of {archive.name}. Missing: {BackupManager.name_some(missing)}."
            )

    @staticmethod
    def _snapshot_cache_files(cache_root: Path) -> set[str]:
        """Resolved paths of regular files already under the patch-source cache."""
        found: set[str] = set()
        if not cache_root.exists():
            return found
        for root, _dirs, files in os.walk(cache_root, followlinks=False):
            root_path = Path(root)
            for name in files:
                path = root_path / name
                if path.is_symlink():
                    continue
                try:
                    found.add(str(path.resolve()))
                except OSError:
                    continue
        return found

    @staticmethod
    def _path_is_within(root: Path, candidate: Path) -> bool:
        try:
            candidate.relative_to(root)
        except ValueError:
            return False
        return True

    @staticmethod
    def _reject_extract_escapes(extract_dir: Path, cache_root: Path, before: set) -> None:
        """Delete a new cache file written through an escaping symlink, then fail.

        Targets outside the patch-source cache are left in place. A pre-existing
        cache file is left in place. Directory targets are not removed.
        """
        cache_resolved = Path(cache_root).resolve()
        extract_resolved = Path(extract_dir).resolve()
        escaped = False
        for root, dirs, files in BackupManager.walk_tree(extract_dir):
            root_path = Path(root)
            for name in dirs + files:
                path = root_path / name
                if not path.is_symlink():
                    continue
                try:
                    target = path.resolve()
                except OSError:
                    escaped = True
                    continue
                if PatchExecutionEngine._path_is_within(extract_resolved, target):
                    continue
                escaped = True
                if (
                    not PatchExecutionEngine._path_is_within(cache_resolved, target)
                    or target == cache_resolved
                ):
                    continue
                if str(target) not in before and target.is_file() and not target.is_symlink():
                    target.unlink()
        if escaped:
            raise PatchSecurityError(
                "Symlink traversal detected: a link leads out of the unpacked files"
            )

    @staticmethod
    def _make_writable(folder: Path) -> None:
        """Let the owner read, change and delete everything in ``folder``. Links are not followed.

        A read-only folder of a patch would otherwise be left in the cache for
        good, and its read-only files would stay so in the game.
        """
        def allow(path: str, needed: int) -> None:
            with contextlib.suppress(OSError):
                mode = os.lstat(path).st_mode
                if not stat.S_ISLNK(mode) and mode & needed != needed:
                    os.chmod(path, stat.S_IMODE(mode) | needed)

        allow(str(folder), 0o700)
        for root, dirs, files in os.walk(folder, followlinks=False):
            for name in dirs:
                allow(os.path.join(root, name), 0o700)  # before os.walk goes into it
            for name in files:
                allow(os.path.join(root, name), 0o600)

    @staticmethod
    def _set_installed_modes(install_dir: Path, stage_root: Path, supplied: Set[str]) -> None:
        """Permissions of the files the steps brought: safe ones, and still executable where the game needs it.

        A patch never brings set-id or sticky bits, or write access for others.
        A file that replaces an executable one of the game stays executable: a
        patch made on Windows cannot know about that.
        """
        for rel in supplied:
            with contextlib.suppress(OSError):  # a drive without Unix permissions
                info = os.lstat(stage_root / rel)
                if not stat.S_ISREG(info.st_mode):
                    continue
                mode = stat.S_IMODE(info.st_mode) & ~0o7022 | 0o600
                with contextlib.suppress(OSError):
                    live = os.lstat(install_dir / rel)
                    if os.path.samestat(live, info):
                        continue  # the game's own file, shared with the stage
                    if stat.S_ISREG(live.st_mode):
                        mode |= live.st_mode & 0o111
                if mode != stat.S_IMODE(info.st_mode):
                    os.chmod(stage_root / rel, mode)

    @staticmethod
    def _remove_copy(folder: Union[str, Path]) -> None:
        """Delete a working folder in the cache, and say so in the log when that fails."""
        try:
            PatchExecutionEngine._make_writable(Path(folder))
            shutil.rmtree(folder)
        except FileNotFoundError:
            pass
        except OSError as exc:
            logger.warning("Could not delete the working folder %s: %s", Path(folder).name, exc)

    @staticmethod
    def _finish_extract(extract_dir: Path, before: set) -> None:
        PatchExecutionEngine._make_writable(extract_dir)
        PatchExecutionEngine._reject_extract_escapes(extract_dir, PATCH_SOURCE_ROOT, before)
        PatchExecutionEngine._validate_extracted_tree(extract_dir)

    @staticmethod
    def get_patch_status(
        game_install_path: Optional[Union[str, Path]],
        patch_data: Optional[PatchData] = None,
        vn_info: Optional[Mapping[str, Any]] = None,
    ) -> bool:
        """
        Checks if a patch is applied to the game directory.
        1. Any ``.patch_applied.json`` counts, including an older file that has
           no source hash. The file is not parsed.
        2. A copy whose source file is missing counts when the installed file
           exists and the name is not a stock archive. A same-size file, a
           directory copy, and a zip member do not.
        3. Well-known engine signature files count. ``ReadMe-Install Instruction.txt``
           does not.
        """
        if not game_install_path:
            return False

        game_path = Path(game_install_path)
        if not os.path.exists(game_path):  # raises nothing for a network drive that does not answer
            return False

        # 1. Furokuya Tracking File
        tracking_file = game_path / ".patch_applied.json"
        if tracking_file.exists():
            return True

        # 2. Check via patch_data actions if available
        # An empty source would become the working directory, and a UNC path
        # never exists locally. Both mean the source is unknown, so the
        # installed-file guess below would be unreliable: skip it.
        raw_source_dir = patch_data.get("patch_source_dir") if isinstance(patch_data, dict) else None
        source_known = (
            isinstance(raw_source_dir, str)
            and bool(raw_source_dir.strip())
            and not raw_source_dir.strip().startswith(("\\\\", "//"))
        )
        if patch_data and isinstance(patch_data, dict) and source_known:
            patch_src_dir = Path(str(raw_source_dir))
            actions = patch_data.get("actions", [])
            for action in actions if isinstance(actions, list) else []:
                if not isinstance(action, dict):
                    continue
                atype = action.get("type")
                raw_source = action.get("source", "")
                destination = action.get("destination", "{game_dir}/")
                if not isinstance(raw_source, str) or not isinstance(destination, str):
                    continue  # applying the patch says what is wrong with it
                source = PatchExecutionEngine._forward_slashes(raw_source)
                try:
                    PatchExecutionEngine._resolve_action_destination(destination, game_path, exact=True)
                    dest_clean = PatchExecutionEngine._destination_rel(destination)
                except PatchSecurityError as exc:
                    logger.warning("Skipping patch status check outside the install: %s", exc)
                    continue

                target_dir = game_path / dest_clean

                if atype not in ("copy_file", "copy_directory"):
                    continue
                src_check = (patch_src_dir / source) if patch_src_dir.exists() else None
                if source in [".", "patch_data"] or (src_check and src_check.is_dir()):
                    continue
                src_file = patch_src_dir / source if patch_src_dir.exists() else None
                if src_file and src_file.exists() and src_file.is_file():
                    continue
                if source.lower() in ["assets.rpa", "archive.rpa", "data.xp3"]:
                    continue
                installed_file = target_dir / source if (source.endswith(".rpa") or dest_clean) else (game_path / source)
                if not installed_file.exists():
                    installed_file = (game_path / "game" / source) if source.endswith(".rpa") else (game_path / source)
                if installed_file.exists() and installed_file.is_file():
                    return True

        # 3. Known Engine Patch Signature files
        game_sub = game_path / "game"
        if game_sub.exists():
            # Distinct 18+ Ren'Py patch additions
            for rpa_name in ["patch0x.rpa", "r18.rpa", "patch.rpa", "adult.rpa"]:
                if (game_sub / rpa_name).exists():
                    return True

        # Kirikiri / XP3
        for xp3_name in ["adult.xp3", "adultsonly.xp3", "adult2.xp3", "adult_patch.xp3"]:
            if (game_path / xp3_name).exists():
                return True

        # Artemis / PFS DLC & patch increments (.040, .041, .050, root.pfs.010)
        if any(True for pattern in _PATCH_PFS_PATTERNS for _path in game_path.glob(pattern)):
            return True

        # CatSystem2 / NOA patches
        if (game_path / "patch1.noa").exists() or (game_path / "patch.noa").exists():
            return True

        return False

    @staticmethod
    def _proton_library_root(raw: object) -> Path:
        """Absolute Steam library that contains ``steamapps/compatdata``.

        An empty string becomes ``Path(".")``, which is not absolute. Refuse
        that and any other relative value before Proton starts. Do not
        resolve a relative path against the current directory.
        """
        if isinstance(raw, Path):
            library = raw
        elif isinstance(raw, str) and raw.strip():
            library = Path(raw)
        else:
            library = None
        if library is None or not library.is_absolute():
            raise ProtonExecutionError(
                "Proton needs an absolute Steam library path. "
                "A missing or relative library_path is refused."
            )
        return library

    @staticmethod
    def _proton_location(
        game_data: GameData, app_id: Union[str, int], steam_root: Optional[Path]
    ) -> tuple[Path, str]:
        """``(library, id)`` that name the game's prefix: ``library/steamapps/compatdata/id``.

        Steam keeps the prefix of a non-Steam game in its own folder, under the
        id stored in the shortcut. The game's folder is no Steam library, and
        the patch may name the id of the same game on Steam.
        """
        if not game_data.get("is_non_steam"):
            return PatchExecutionEngine._proton_library_root(game_data.get("library_path")), str(app_id)
        if steam_root is None:
            raise ProtonExecutionError(PatchExecutionEngine._NO_STEAM_FOR_PROTON)
        prefix_id = str(game_data.get("shortcut_app_id") or game_data.get("steam_app_id") or "")
        if not prefix_id.isdigit():
            raise ProtonExecutionError(
                "This patch runs an installer with Proton, but it is not known which Proton prefix Steam "
                "uses for this non-Steam game. Refresh the library, then try again."
            )
        return Path(steam_root), prefix_id

    _NO_STEAM_FOR_PROTON = (
        "This patch runs an installer with Proton, but the Steam folder was not found. "
        "Start Steam once, then try again."
    )

    @staticmethod
    def _find_proton_executable(library_path: Optional[Union[str, Path]] = None) -> Optional[Path]:
        """
        The newest Proton installation across:
        1. The target game library path (if provided).
        2. The primary Steam root library (~/.local/share/Steam/steamapps/common).
        3. All library paths registered in libraryfolders.vdf (e.g. MicroSD cards on Steam Deck).
        4. Custom compatibility tools directories (compatibilitytools.d for GE-Proton).
        """
        build = proton_builds.newest(proton_builds.installed_builds(library_path, SteamScanner.get_steam_root()))
        return build.script if build is not None else None

    @staticmethod
    def _proton_for_game(
        steam_root: Optional[Path],
        library_path: Path,
        app_id: str,
        compatdata: Path,
        log_callback: Callable[[str], None],
    ) -> Path:
        """The Proton script to run an installer with (see ``proton_builds``). Says which one and why."""
        build, reason = None, ""
        if steam_root is not None:
            build, reason = proton_builds.choose(
                steam_root, library_path, app_id, compatdata, lambda text: log_callback(UserNote(text))
            )
        script = build.script if build is not None else PatchExecutionEngine._find_proton_executable(library_path)
        if script is None:
            raise ProtonExecutionError("Could not find a Proton installation in your Steam library.")
        if steam_root is None:
            raise ProtonExecutionError(PatchExecutionEngine._NO_STEAM_FOR_PROTON)
        name = build.name if build is not None else script.parent.name
        log_callback(f"Running installer via {name} ({reason or 'the newest one installed'})...")
        return script

    @staticmethod
    def rollback_patch(
        game_data: GameData,
        log_callback=None,
        allow_build_mismatch: bool = False,
        ignore_space: bool = False,
        ignore_update: bool = False,
    ):
        """Rolls back applied patches and restores original game files.

        A backup from an older Steam build is refused unless the user confirmed
        (``allow_build_mismatch``), and so is a restore that does not seem to fit
        on the drive (``ignore_space``); see ``BackupManager.restore_backup``.
        ``ignore_update`` is as for ``apply_patch``.
        """
        def steam_is_done() -> None:
            PatchExecutionEngine._require_steam_done(game_data, None, ignore_update)

        steam_is_done()
        install_dir = Path(game_data['path'])
        return BackupManager.restore_backup(
            install_dir,
            log_callback,
            allow_build_mismatch=allow_build_mismatch,
            ignore_space=ignore_space,
            before_swap=steam_is_done,
        )

    @staticmethod
    def _require_steam_done(
        game_data: GameData, app_id: object, ignore_update: bool = False, repairing: bool = False
    ) -> bool:
        """Raise when Steam is working on the game or has not finished it (``steam_app_state``).

        Returns True when an update is due.
        """
        if game_data.get("is_non_steam"):
            return False
        return steam_app_state.require_ready(
            game_data["path"],
            game_data.get("steam_app_id") or app_id,
            str(game_data.get("name") or "this game"),
            ignore_unfinished=ignore_update,
            repairing=repairing,
        )

    # How long a program that should open Steam is watched for an early failure.
    _STEAM_START_SECONDS = 3.0

    @staticmethod
    def _spawn_steam_validate(app_id: str) -> bool:
        """Open ``steam://validate/<app_id>``. Tries ``xdg-open`` when ``steam`` is missing or fails.

        A program that ends with an error within a few seconds did not open it.
        One that still runs did: ``steam`` stays in the foreground when it has to
        start the client. Only a failed one is followed by the next, so Steam is
        never started twice.
        """
        for program in ("steam", "xdg-open"):
            started = time.time()
            try:
                process = subprocess.Popen([program, f"steam://validate/{app_id}"])
            except OSError as exc:
                logger.warning("Could not start %s: %s", program, exc)
                continue
            try:
                code = process.wait(timeout=PatchExecutionEngine._STEAM_START_SECONDS)
            except subprocess.TimeoutExpired:
                # Collects its exit status later, so no dead process stays behind.
                threading.Thread(target=process.wait, name="FurokuyaSteamStart", daemon=True).start()
                code = 0
            if isinstance(code, int) and code != 0:
                logger.warning("%s could not open the Steam file check (code %s)", program, code)
                continue
            steam_app_state.remember_check(app_id, started)
            return True
        logger.error("Steam could not be asked to check the files of app %s", app_id)
        return False

    @staticmethod
    def _source_file_paths(source_root: Optional[Path]) -> Optional[List[str]]:
        """Relative paths of the files under a patch source folder, or None if unreadable."""
        if source_root is None or source_root.is_symlink() or not source_root.is_dir():
            return None
        paths: List[str] = []
        try:
            for root, dirs, files in BackupManager.walk_tree(source_root):
                root_path = Path(root)
                dirs[:] = [directory for directory in dirs if not (root_path / directory).is_symlink()]
                for name in files:
                    paths.append((root_path / name).relative_to(source_root).as_posix())
        except BackupError as exc:
            logger.warning("Could not list the patch folder: %s", exc)
            return None
        return paths

    @staticmethod
    def _archive_members(arc_path: Path) -> Optional[List[Tuple[str, int, Optional[int]]]]:
        """Path, size and CRC-32 of the regular files in a zip, tar, 7z or rar archive.

        The checksum is None where the archive has none (always in a tar).

        Zip names are decoded as on apply (Shift-JIS names included). A 7z or rar
        archive is listed with 7z. Returns None when 7z is not available or the
        archive cannot be read: its members cannot be listed here.
        """
        import tarfile
        import zipfile
        name = arc_path.name.lower()
        try:
            if name.endswith(".zip"):
                with zipfile.ZipFile(arc_path, "r") as zf:
                    members: List[Tuple[str, int, Optional[int]]] = []
                    for info in zf.infolist():
                        member = PatchExecutionEngine._zip_member_name(info)
                        if not PatchExecutionEngine._zip_member_is_dir(info, member):
                            members.append((member.replace("\\", "/"), info.file_size, info.CRC))
                    return members
            if name.endswith(TAR_SUFFIXES):
                with tarfile.open(arc_path, "r:*") as tf:
                    return [(member.name, member.size, None) for member in tf.getmembers() if member.isfile()]
            if name.endswith((".7z", ".rar")):
                seven_zip = resolve_tool("7z")
                if not seven_zip:
                    return None
                ignored = PatchExecutionEngine._ignored_7z_paths(arc_path)
                records = PatchExecutionEngine._list_7z_records(arc_path, seven_zip)
                listed = [
                    (record.get("Path", "").replace("\\", "/"), *PatchExecutionEngine._size_and_crc(record))
                    for record in records
                    if record.get("Path")
                    and record.get("Path") not in ignored
                    and not PatchExecutionEngine._record_is_directory(record)
                    and not PatchExecutionEngine._record_is_link(record)
                ]
                # An empty listing proves nothing about what the archive held.
                return listed or None
        except Exception as exc:
            logger.warning("Error inspecting archive %s for cleanup: %s", arc_path.name, exc)
        return None

    @staticmethod
    def _size_and_crc(record: Dict[str, str]) -> Tuple[int, Optional[int]]:
        """Size (-1 when it is not listed) and CRC-32 of a file in a 7z listing."""
        try:
            size = int(record.get("Size", ""))
        except ValueError:
            size = -1
        try:
            return size, int(record.get("CRC", ""), 16)
        except ValueError:
            return size, None

    @staticmethod
    def _holds_member(installed: Path, size: int, crc: int) -> bool:
        """True when ``installed`` has the contents of an archive member. An empty file proves nothing."""
        try:
            info = installed.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_size != size or not size:
                return False
            value = 0
            with open(installed, "rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    value = zlib.crc32(chunk, value)
            return value == crc
        except OSError:
            return False

    @staticmethod
    def _same_contents(installed: Path, source: Path) -> bool:
        """True when both are files with the same contents. An empty file proves nothing."""
        try:
            info = installed.lstat()
            if not stat.S_ISREG(info.st_mode) or not info.st_size or info.st_size != source.stat().st_size:
                return False
            return BackupManager.compute_sha256(installed) == BackupManager.compute_sha256(source)
        except OSError:
            return False

    @staticmethod
    def _legacy_patch_candidates(stage_root: Path, patch_data: Optional[PatchData]) -> "_Guesses":
        """Guess the files a patch without a recorded file list put in the stage.

        They come from the patch actions and known patch file names. Whether the
        game was patched at all is another question: what can be compared with the
        patch folder is, except saves, which change when the game is played.
        """
        stage_resolved = Path(stage_root).resolve()
        candidates: List[Path] = []
        same: List[Path] = []
        compared: List[bool] = []

        def compare(target: Path, is_same: Callable[[], bool]) -> None:
            if BackupManager.is_protected_save_path(target.relative_to(stage_resolved)):
                return
            compared.append(is_same())
            if compared[-1]:
                same.append(target)

        unread: List[str] = []
        unknown: List[str] = []
        raw_source = (patch_data or {}).get("patch_source_dir") or ""
        patch_src_dir = Path(raw_source) if raw_source else None
        if patch_src_dir is not None and (patch_src_dir.is_symlink() or not patch_src_dir.is_dir()):
            patch_src_dir = None
        notes = unread if patch_src_dir is not None else unknown

        def under(base: Path, relative: str) -> Optional[Path]:
            entry = BackupManager.confined_entry(base, relative)
            if entry is None:
                return None
            return entry if entry.is_relative_to(stage_resolved) else None

        for action in (patch_data or {}).get("actions", []):
            if not isinstance(action, dict):
                continue
            atype = action.get("type")
            source_name = PatchExecutionEngine._forward_slashes(action.get("source"))
            if atype in ("extract_inno_setup", "run_proton_executable"):
                notes.append(f"files written by {source_name or atype}")
                continue
            if atype not in ("copy_file", "copy_directory", "extract_archive"):
                continue
            try:
                # Such a patch never replaced a file spelled in another case: that
                # one is the game's own.
                dest_path = PatchExecutionEngine._resolve_action_destination(
                    action.get("destination", ""), stage_resolved, exact=True
                )
            except PatchSecurityError as exc:
                logger.warning("Skipping patch cleanup outside the install: %s", exc)
                continue
            source_root = None
            if patch_src_dir is not None:
                try:
                    source_root = PatchExecutionEngine._resolve_action_source(source_name, patch_src_dir)
                except PatchSecurityError as exc:
                    logger.warning("Skipping patch cleanup for a source outside the patch folder: %s", exc)
                    notes.append(f"files from {source_name}")
                    continue

            if atype == "extract_archive":
                if source_root is None or not source_root.is_file():
                    notes.append(f"files from {source_name or 'an archive'}")
                    continue
                members = PatchExecutionEngine._archive_members(source_root)
                if members is None:
                    notes.append(f"files from {source_name}")
                    continue
                for member, size, crc in members:
                    target = under(dest_path, member)
                    if target is None:
                        continue
                    candidates.append(target)
                    if crc is not None:
                        compare(target, functools.partial(PatchExecutionEngine._holds_member, target, size, crc))
                continue

            source_files = PatchExecutionEngine._source_file_paths(source_root)
            if source_files is not None:
                for rel in source_files:
                    target = under(dest_path, rel)
                    if target is not None:
                        candidates.append(target)
                        assert source_root is not None
                        compare(target, functools.partial(
                            PatchExecutionEngine._same_contents, target, source_root / rel
                        ))
                continue

            if atype == "copy_file":
                if source_root is not None and source_root.is_file():
                    into = dest_path.is_dir() and not dest_path.is_symlink()
                    target = dest_path / source_root.name if into else dest_path
                    if target != stage_resolved:
                        compare(target, functools.partial(PatchExecutionEngine._same_contents, target, source_root))
                if dest_path.is_dir() and not dest_path.is_symlink():
                    copied = dest_path / Path(source_name).name if source_name else None
                    if copied is not None and (copied.is_symlink() or copied.is_file()):
                        candidates.append(copied)
                    else:
                        notes.append(f"files copied into {dest_path.relative_to(stage_resolved).as_posix() or 'the game folder'}")
                elif dest_path != stage_resolved:
                    candidates.append(dest_path)
                continue

            # copy_directory whose source folder is not available. A folder of its
            # own is moved aside whole. The game root and game/ hold stock files too.
            relative_dest = dest_path.relative_to(stage_resolved).as_posix()
            if relative_dest in (".", "", "game"):
                notes.append(f"files copied into {relative_dest if relative_dest == 'game' else 'the game folder'}")
                continue
            candidates.append(dest_path)

        # Steam depot validation never removes non-depot files dropped into the game folder.
        stage_root = stage_resolved
        sig_files = [
            stage_root / "game" / "patch0x.rpa",
            stage_root / "game" / "r18.rpa",
            stage_root / "game" / "patch.rpa",
            stage_root / "game" / "adult.rpa",
            stage_root / "adult.xp3",
            stage_root / "adultsonly.xp3",
            stage_root / "adult2.xp3",
            stage_root / "adult_patch.xp3",
            stage_root / "patch.xp3",
            stage_root / "patch1.noa",
            stage_root / "patch.noa",
            stage_root / "ReadMe-Install Instruction.txt",
            stage_root / "HPatch.exe",
            stage_root / "patch.exe",
            stage_root / "r18_patch.exe",
            stage_root / "hpatchz.exe",
        ]
        for pfs_pattern in _PATCH_PFS_PATTERNS:
            for pfs_file in stage_root.glob(pfs_pattern):
                if pfs_file.is_file():
                    sig_files.append(pfs_file)
        for sfile in sig_files:
            if sfile.is_symlink() or sfile.is_file():
                candidates.append(sfile)
        return _Guesses(candidates, bool(compared) and all(compared), same, unknown, unread)

    @staticmethod
    def _move_guessed_files(
        stage_root: Path,
        patch_data: Optional[PatchData],
        tracked: bool,
        originals: Set[str],
        move: Callable[[str], None],
    ) -> List[str]:
        """Move the files aside that a patch without a file list probably brought.

        Only when there is a sign that the game was patched: Furokuya's own record
        (``tracked``, an older Furokuya wrote no list), a file with a name that only
        patches use, or a patch folder whose files are all in the game. A file that
        a clean backup lists as an original stays in any case.
        Returns what may still be left, for the user.
        """
        guesses = PatchExecutionEngine._legacy_patch_candidates(stage_root, patch_data)

        def in_game(files: List[Path]) -> List[str]:
            found: Set[str] = set()
            for path in files:
                rel = path.relative_to(stage_root).as_posix()
                if rel == "." or rel in originals or not os.path.lexists(path):
                    continue
                if BackupManager.is_protected_save_path(rel) or BackupManager.is_furokuya_entry(rel):
                    continue
                found.add(rel)
            return sorted(found)  # a folder comes before the files in it

        files = in_game(guesses.files)
        named = any(posixpath.basename(rel).lower() in _PATCH_FILE_NAMES for rel in files)
        if not (tracked or named or guesses.proven):
            # Furokuya shows a game with such an archive as patched, so it is worth a look.
            archives = [rel for rel in files if any(fnmatch.fnmatch(rel, name) for name in _PATCH_PFS_PATTERNS)]
            return guesses.unknown + in_game(guesses.same) + archives
        for rel in files:
            if os.path.lexists(stage_root / rel):
                move(rel)
        return guesses.unknown + guesses.unread

    @staticmethod
    def _purge_steam_stage(
        stage_root: Path, patch_data: Optional[PatchData], backup_is_current: bool = True
    ) -> "_SteamPurge":
        """Remove patch files from a staging clone. The live install is not modified.

        With a file list recorded at apply time, exactly the files the patch added
        are deleted. Files it replaced stay for Steam to repair. Without a list the
        files are guessed (``_move_guessed_files``). With a clean backup, any other
        file that is not an original game file is moved aside too, unless Steam
        updated the game since (``backup_is_current`` False): the update brought
        files the backup cannot know. Saves stay in place. Returns what could not
        be removed.
        """
        stage_root = Path(stage_root).resolve()
        record = BackupManager.read_file_record(stage_root)
        added: Set[str] = set(record["added"]) if record else set()
        leftovers: List[str] = []
        moved: List[str] = []
        aside = BackupManager.new_moved_aside_dir(stage_root)

        tracking_file = stage_root / BackupManager.TRACKING_FILE_NAME
        tracked = tracking_file.exists() or tracking_file.is_symlink()
        if tracked:
            try:
                tracking_file.unlink()
            except OSError as exc:
                logger.warning(f"Failed to unlink tracking file: {exc}")

        def move(rel: str) -> None:
            if BackupManager.move_aside(stage_root, rel, aside):
                moved.append(rel)
            else:
                leftovers.append(rel)

        for rel in sorted(added):
            if BackupManager.is_protected_save_path(rel) or BackupManager.is_furokuya_entry(rel):
                continue
            target = BackupManager.confined_entry(stage_root, rel)
            if target is None:
                leftovers.append(rel)
                continue
            if not target.is_symlink() and (not target.exists() or target.is_dir()):
                continue
            try:
                target.unlink()
            except OSError as exc:
                logger.warning(f"Failed to unlink {target}: {exc}")
                leftovers.append(rel)
                continue
            BackupManager.prune_empty_parents(stage_root, target)

        orig_files: Set[str] = set()
        if BackupManager.has_clean_backup(stage_root):
            _, latest = BackupManager.get_latest_backup(stage_root)
            manifest: Dict[str, Any] = latest or {}
            if not BackupManager.is_light(manifest):  # that one does not know the game's other files
                orig_files = BackupManager.recorded_paths(manifest)
        if orig_files and backup_is_current:
            unknown: List[str] = []
            for root, dirs, files in BackupManager.walk_tree(stage_root):
                root_path = Path(root)
                if root_path == stage_root:
                    dirs[:] = [d for d in dirs if not BackupManager.is_furokuya_entry(d)]
                linked_dirs = [d for d in dirs if (root_path / d).is_symlink()]
                for name in list(files) + linked_dirs:
                    rel = (root_path / name).relative_to(stage_root).as_posix()
                    if rel in orig_files or BackupManager.is_furokuya_entry(rel):
                        continue
                    if BackupManager.is_protected_save_path(rel):
                        continue
                    # A game's own nested .backup is not listed by older backups.
                    if BackupManager.is_nested_backup_path(rel):
                        continue
                    if BackupManager.is_unrecorded_link(manifest, root_path / name):
                        continue
                    unknown.append(rel)
            for rel in unknown:
                move(rel)

        if record is None or not record["complete"]:
            leftovers += PatchExecutionEngine._move_guessed_files(stage_root, patch_data, tracked, orig_files, move)

        # Not a backup of Furokuya's.
        if (stage_root / BackupManager.BACKUP_DIR_NAME).is_symlink():
            move(BackupManager.BACKUP_DIR_NAME)

        return _SteamPurge(leftovers=leftovers, moved=moved, aside_name=aside.name)

    @staticmethod
    def _retire_unclean_backups(install_dir: Path, aside: Path) -> str:
        """Move the backups aside that do not hold the original game. Returns a sentence for the user.

        Called when Steam has started to restore the game: until then such a
        backup may be the only thing a user can go back to. Only Furokuya's own
        folders in ``.backup`` go, the rest is the game's or the user's. Light
        backups are deleted: Steam brings the files in them.
        """
        backup_root = install_dir / BackupManager.BACKUP_DIR_NAME
        try:
            BackupManager.delete_light_backups(install_dir)
            if not backup_root.is_dir() or BackupManager.has_clean_backup(install_dir):
                return ""
            moved = 0
            for entry in sorted(backup_root.iterdir()):
                if BackupManager.is_backup_dir(entry):
                    rel = f"{BackupManager.BACKUP_DIR_NAME}/{entry.name}"
                    os.rename(entry, BackupManager._prepare_moved_aside_parent(aside, rel))
                    moved += 1
            with contextlib.suppress(OSError):  # not empty
                backup_root.rmdir()
        except (OSError, BackupError) as exc:
            logger.warning("Could not move the old backup of %s aside: %s", install_dir.name, exc)
            return ""
        if not moved:
            return ""
        return (
            "The backup of this game did not hold the original files, so it is not used any more. It is in "
            f"{BackupManager.MOVED_ASIDE_DIR_NAME}/{aside.name} in the game folder; delete it when the game works."
        )

    @staticmethod
    def not_a_steam_game(game_data: GameData) -> NotASteamGameError:
        return NotASteamGameError(
            f"{game_data.get('name') or 'This game'} is not a Steam game, so Steam cannot restore its files. "
            "Nothing was changed. Restore the backup, or install the game again."
        )

    @staticmethod
    def restore_via_steam(
        game_data: GameData,
        patch_data: Optional[PatchData] = None,
        log_callback: Optional[Callable[[str], None]] = None,
        ignore_space: bool = False,
    ) -> bool:
        """
        Purge patch files on a sibling of the install, swap that sibling into
        place, then start Steam file validation.

        The swap comes first so Steam's repair writes land in the final tree, not
        in the old one that the swap deletes. If Steam cannot be started after
        the swap, the purge stays committed and the user is told to verify the
        files in Steam.

        Only for Steam games: ``NotASteamGameError`` otherwise, because nothing
        would bring back what this takes away.
        """
        if game_data.get("is_non_steam"):
            raise PatchExecutionEngine.not_a_steam_game(game_data)
        install_dir = BackupManager.real_install_dir(game_data["path"])
        app_id = str(game_data.get("steam_app_id") or "")
        if not app_id and patch_data:
            app_id = str(patch_data.get("steam_app_id", ""))

        def emit(message: str) -> None:
            if log_callback is not None:
                log_callback(message)

        if not app_id:
            logger.warning(
                "Cannot initiate Steam restore: Steam AppID could not be determined for %s.",
                game_data.get("name"),
            )
            emit(f"Failed to initiate Steam verification: AppID not found for {game_data.get('name')}.")
            return False

        BackupManager.require_game_closed(install_dir)
        PatchExecutionEngine._require_steam_done(game_data, app_id, repairing=True)
        tell_user(emit, BackupManager.recover_interrupted_swap(install_dir))
        tell_user(emit, BackupManager.sweep_abandoned_stages(install_dir))
        if not install_dir.exists():
            emit(f"Launching Steam verification (AppID {app_id})...")
            if not PatchExecutionEngine._spawn_steam_validate(app_id):
                emit(f"Please verify {game_data['name']} files in the Steam client properties.")
                return False
            emit(STEAM_VALIDATE_STARTED_MESSAGE)
            return True

        stage = None
        swapped = False
        after: List[str] = []  # about copies of the game that were kept or are left
        try:
            emit(f"Purging patch artifacts for {game_data['name']}...")
            live_baseline = PatchExecutionEngine._fingerprint_install(install_dir)
            stage = BackupManager.make_staging_dir(install_dir)
            if not can_hardlink(stage):
                SpaceCheck(install_dir.parent, ignore=ignore_space).require(tree_size(install_dir))
            BackupManager._clone_tree(install_dir, stage)
            _folder, manifest = BackupManager.get_latest_backup(install_dir)
            purge = PatchExecutionEngine._purge_steam_stage(
                stage, patch_data, BackupManager.stale_build(manifest, game_data["path"]) is None
            )

            def last_checks() -> None:
                PatchExecutionEngine._require_live_unchanged(install_dir, live_baseline)
                BackupManager.require_game_closed(install_dir)
                PatchExecutionEngine._require_steam_done(game_data, app_id, repairing=True)

            last_checks()
            after += BackupManager.commit_directory_swap(stage, install_dir, last_checks) or []
            swapped = True
        finally:
            if stage is not None and not swapped:
                after += BackupManager.remove_stage(stage)
            tell_user(emit, after)

        if purge.moved:
            emit(UserNote(
                f"Moved {len(purge.moved)} file(s) that are not part of the original game: "
                f"{BackupManager.name_some(purge.moved)}. They are in "
                f"{BackupManager.MOVED_ASIDE_DIR_NAME}/{purge.aside_name} in the game folder."
            ))
        leftover_message = ""
        if purge.leftovers:
            shown = ", ".join(purge.leftovers[:5])
            more = len(purge.leftovers) - 5
            if more > 0:
                shown += f" and {more} more"
            leftover_message = (
                f"Some patch files may still be in the game folder of {game_data['name']}: "
                f"{shown}. Steam does not remove extra files; check the folder by hand."
            )

        emit(f"Launching Steam verification (AppID {app_id})...")
        if not PatchExecutionEngine._spawn_steam_validate(app_id):
            if leftover_message:
                emit(leftover_message)
            emit(
                f"Patch files were removed, but Steam could not be started. "
                f"Verify the files of {game_data['name']} in Steam (Properties > Installed Files) "
                f"to restore the original files."
            )
            return False
        emit(STEAM_VALIDATE_STARTED_MESSAGE)
        retired = PatchExecutionEngine._retire_unclean_backups(
            install_dir, install_dir / BackupManager.MOVED_ASIDE_DIR_NAME / purge.aside_name
        )
        if retired:
            emit(UserNote(retired))
        if leftover_message:
            # The last line is what the failure notice shows.
            emit(leftover_message)
            return False
        return True

    @staticmethod
    def steam_restore_space(install_dir: Union[str, Path]) -> Tuple[int, Optional[int]]:
        """Return (install size, free bytes on its drive) for the Steam restore confirm.

        The restore stages a clone of the whole install next to it. Where the drive
        cannot hardlink (exFAT, FAT) that clone is a full copy, so the install size
        is the most free space the restore can need. Free space is ``None`` when it
        cannot be read. Symlinks are not followed.
        """
        install_dir = BackupManager.real_install_dir(install_dir)
        free: Optional[int]
        try:
            free = shutil.disk_usage(install_dir.parent).free
        except OSError:
            free = None
        return tree_size(install_dir), free

    @staticmethod
    def _fingerprint_install(install_dir: Path) -> Dict[str, tuple]:
        """Stat fingerprint of the live install, excluding the backup store and the swap marker.

        Only ``<install>/.backup`` is Furokuya's; a game's own nested ``.backup``
        folder is part of the game and is fingerprinted.
        """
        install_dir = Path(install_dir)
        if not install_dir.exists():
            return {}
        return BackupManager.fingerprint_tree(install_dir)

    @staticmethod
    def _require_live_unchanged(install_dir: Path, baseline: Dict[str, tuple]) -> None:
        current = PatchExecutionEngine._fingerprint_install(install_dir)
        if current != baseline:
            raise PatchExtractionError(
                "The game folder changed while Furokuya was preparing its new copy, for example by a new save. "
                "Nothing was changed by Furokuya. Close the game and try again."
            )

    @staticmethod
    def _stage_entry_differs(live_path: Path, stage_path: Path, base: tuple) -> bool:
        """True when the staged file is not the live file it was cloned from.

        A shared inode, or a copy with the same size and mtime, is unchanged.
        Otherwise the contents are compared.
        """
        try:
            st = stage_path.lstat()
        except OSError:
            return True
        dev, ino, size, mtime = base
        if (st.st_dev, st.st_ino) == (dev, ino):
            return False
        if st.st_size != size:
            return True
        if getattr(st, "st_mtime_ns", st.st_mtime) == mtime:
            return False
        try:
            return BackupManager.compute_sha256(live_path) != BackupManager.compute_sha256(stage_path)
        except OSError:
            return True

    @staticmethod
    def _keep_live_saves(install_dir: Path, stage_root: Path, baseline: Dict[str, tuple]) -> List[str]:
        """Put the player's own saves back where the patch changed them in the stage.

        This covers every kind of patch step, installers included. A save the
        player does not have stays as the patch installed it. Returns the saves
        that were put back.
        """
        kept: List[str] = []
        for root, dirs, files in BackupManager.walk_tree(install_dir):
            root_path = Path(root)
            if root_path == install_dir:
                dirs[:] = [d for d in dirs if not BackupManager.is_furokuya_entry(d)]
            for name in files + [d for d in dirs if (root_path / d).is_symlink()]:
                live = root_path / name
                relative = live.relative_to(install_dir)
                if not BackupManager.is_protected_save_path(relative):
                    continue
                staged = stage_root / relative
                if live.is_symlink():
                    unchanged = staged.is_symlink() and os.readlink(staged) == os.readlink(live)
                else:
                    base = baseline.get(str(relative))
                    unchanged = (
                        base is not None
                        and staged.is_file()
                        and not staged.is_symlink()
                        and not PatchExecutionEngine._stage_entry_differs(live, staged, base)
                    )
                if unchanged:
                    continue
                BackupManager._put_live_entry(live, stage_root, relative)
                kept.append(relative.as_posix())
        return kept

    @staticmethod
    def _stage_changes(
        install_dir: Path,
        stage_root: Path,
        baseline: Dict[str, tuple],
    ) -> Tuple[Set[str], Set[str]]:
        """Return (added, replaced) relative paths: what the patch actions changed.

        ``baseline`` is ``_fingerprint_install`` of the live install taken before
        the stage was cloned. Furokuya's own top-level entries are ignored.
        """
        install_dir = Path(install_dir)
        stage_root = Path(stage_root)
        added: Set[str] = set()
        replaced: Set[str] = set()
        for root, dirs, files in BackupManager.walk_tree(stage_root):
            root_path = Path(root)
            if root_path == stage_root:
                dirs[:] = [d for d in dirs if not BackupManager.is_furokuya_entry(d)]
            linked_dirs = [d for d in dirs if (root_path / d).is_symlink()]
            for name in list(files) + linked_dirs:
                path = root_path / name
                rel = path.relative_to(stage_root).as_posix()
                if BackupManager.is_furokuya_entry(rel):
                    continue
                live = install_dir / rel
                if path.is_symlink():
                    if live.is_symlink():
                        if os.readlink(live) != os.readlink(path):
                            replaced.add(rel)
                    elif live.exists():
                        replaced.add(rel)
                    else:
                        added.add(rel)
                    continue
                base = baseline.get(rel)
                if base is None:
                    added.add(rel)
                elif PatchExecutionEngine._stage_entry_differs(live, path, base):
                    replaced.add(rel)
        return added, replaced

    @staticmethod
    def _already_there(install_dir: Path, supplied: Set[str], changed: Set[str]) -> List[str]:
        """The patch's files that were in the game before, when that means it was patched already.

        A patch often ships files it did not change, so a file that is the same
        proves nothing while others differ or are new. It does when all of them
        are the same, or when it has a name only patches use. Empty files and
        saves say nothing.
        """
        files = {
            rel for rel in supplied
            if not BackupManager.is_protected_save_path(rel) and not BackupManager.is_furokuya_entry(rel)
        }
        same = []
        for rel in sorted(files - changed):
            live = install_dir / rel
            if live.is_file() and not live.is_symlink() and live.stat().st_size:
                same.append(rel)
        if files & changed:
            same = [rel for rel in same if posixpath.basename(rel).lower() in _PATCH_FILE_NAMES]
        return same

    @staticmethod
    def _merge_tree(src_dir: Path, dest_dir: Path, confine_root: Optional[Path] = None) -> List[Path]:
        """Copy ``src_dir`` into ``dest_dir`` without writing through hardlinked files.

        Returns the files and links it put there.

        A directory in ``dest_dir`` that is a symlink (the game's own, cloned into
        the stage) is not written through when its target leaves ``confine_root``
        (or when no ``confine_root`` is given): the merge stops with
        ``PatchSecurityError`` before any file lands outside the stage.

        A name goes to the entry that has it, else to the one that differs only in
        case (``InstalledNames``). Folders of ``src_dir`` that differ only in case
        become one, as on Windows. Files that do, in one folder, are all kept under
        their own names; it is an error when two of them would replace the same file.
        """
        src_dir = Path(src_dir)
        dest_dir = Path(dest_dir)
        names = InstalledNames("The game folder")
        targets = {src_dir: dest_dir}
        written: Dict[Path, Path] = {}
        if dest_dir.is_symlink() or (dest_dir.exists() and not dest_dir.is_dir()):
            dest_dir.unlink()
        dest_dir.mkdir(parents=True, exist_ok=True)
        confine = Path(confine_root).resolve() if confine_root is not None else None
        for root, dirs, files in BackupManager.walk_tree(src_dir):
            root_path = Path(root)
            target_root = targets[root_path]
            target_root.mkdir(parents=True, exist_ok=True)
            kept_dirs = []
            for directory in sorted(dirs):
                dir_path = root_path / directory
                installed = names.find(target_root, directory)
                names.add(target_root, installed)
                target_dir = targets[dir_path] = target_root / installed
                if target_dir.is_symlink() and not dir_path.is_symlink():
                    try:
                        target_resolved = target_dir.resolve()
                    except OSError:
                        target_resolved = None
                    if (
                        confine is None
                        or target_resolved is None
                        or not target_resolved.is_relative_to(confine)
                        or not target_resolved.is_dir()
                    ):
                        rel = target_dir.relative_to(dest_dir).as_posix()
                        raise PatchSecurityError(
                            f"Symlink traversal detected: {rel} in the game folder is a link "
                            f"that leads outside the install; the patch would write through it"
                        )
                if dir_path.is_symlink():
                    link_dest = target_dir
                    if link_dest.is_dir() and not link_dest.is_symlink():
                        shutil.rmtree(link_dest)
                    elif link_dest.exists() or link_dest.is_symlink():
                        link_dest.unlink()
                    link_dest.symlink_to(os.readlink(dir_path))
                    written[link_dest] = dir_path
                    continue
                kept_dirs.append(directory)
            dirs[:] = kept_dirs
            siblings = set(files)
            for name in sorted(files):
                src_file = root_path / name
                matches = names.matches(target_root, name)
                if matches != [name]:
                    # An entry another file of this folder has the exact name of is taken.
                    matches = [match for match in matches if match not in siblings]
                installed = names.choose(name, matches)
                names.add(target_root, installed)
                dest_file = target_root / installed
                if dest_file in written:
                    raise PatchExtractionError(
                        f"The patch holds both {written[dest_file].relative_to(src_dir)} and "
                        f"{src_file.relative_to(src_dir)}, which are the same file for a Windows game. "
                        "It is not clear which one to install. Nothing was changed."
                    )
                written[dest_file] = src_file
                if src_file.is_symlink():
                    if dest_file.is_dir() and not dest_file.is_symlink():
                        shutil.rmtree(dest_file)
                    elif dest_file.exists() or dest_file.is_symlink():
                        dest_file.unlink()
                    dest_file.symlink_to(os.readlink(src_file))
                    continue
                BackupManager._place_file(src_file, dest_file)
        return list(written)

    @staticmethod
    def _names_in_stage(stage_root: Path, paths: List[Path]) -> Set[str]:
        """``paths`` relative to the stage, as a walk of it names them (not through a linked folder)."""
        root = stage_root.resolve()
        real_parents = {parent: parent.resolve() for parent in {path.parent for path in paths}}
        return {(real_parents[path.parent] / path.name).relative_to(root).as_posix() for path in paths}

    @staticmethod
    def _hash_source_files(root: Path) -> Dict[str, str]:
        """Sha256 of each regular file under ``root``. Symlinks are skipped."""
        hashes: Dict[str, str] = {}
        root = Path(root)
        for dirpath, dirnames, filenames in BackupManager.walk_tree(root):
            current = Path(dirpath)
            dirnames[:] = [
                directory for directory in dirnames if not (current / directory).is_symlink()
            ]
            for name in filenames:
                path = current / name
                if path.is_symlink():
                    continue
                hashes[path.relative_to(root).as_posix()] = BackupManager.compute_sha256(path)
        return hashes

    @staticmethod
    def _format_timeout(seconds: int) -> str:
        if seconds >= 60 and seconds % 60 == 0:
            minutes = seconds // 60
            return f"{minutes} minute{'s' if minutes != 1 else ''}"
        return f"{seconds} second{'s' if seconds != 1 else ''}"

    @staticmethod
    def _proton_wineserver(proton_bin: Path) -> Optional[Path]:
        """Return the ``wineserver`` shipped with this Proton build, if any.

        Only Proton's own copy is used: a system wineserver of another version
        cannot talk to Proton's server. Newer builds without ``files/bin/wine``
        use the copy in ``files/bin-wow64``.
        """
        folders = ["files/bin", "dist/bin", "files/bin-wow64"]
        if not (proton_bin.parent / "files" / "bin" / "wine").exists():
            folders.sort(key="files/bin-wow64".__ne__)
        for folder in folders:
            candidate = proton_bin.parent / folder / "wineserver"
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return candidate
        return None

    @staticmethod
    def _require_idle_prefix(compatdata: Path) -> None:
        """Raise when another program runs in the prefix an installer is about to use.

        Furokuya waits for the prefix after the installer and stops what is left in it,
        so nothing of the player's may be there. Wine itself needs a few seconds to
        end after a game was closed.
        """
        deadline = time.monotonic() + PatchExecutionEngine._PREFIX_IDLE_WAIT
        while True:
            others = wine_processes.others_in_prefix(compatdata)
            if not others:
                return
            if time.monotonic() >= deadline:
                raise ProtonExecutionError(
                    "This patch runs an installer with Proton, and other programs are still running in the Proton "
                    f"prefix of this game: {', '.join(wine_processes.names(others))}. Close them and try again."
                )
            time.sleep(0.2)

    @staticmethod
    def _wait_for_handed_over_work(
        process: "subprocess.Popen[str]", env: Dict[str, str], proton_bin: Path, deadline: float
    ) -> bool:
        """Wait until all programs an installer started have ended. False when ``deadline`` comes first.

        An installer often starts a second program that does the work, and ends at
        once. ``wineserver -w`` waits for all of them. Without a wineserver Furokuya
        looks for programs of this run that left its process group.
        """
        wineserver = PatchExecutionEngine._proton_wineserver(proton_bin)
        if wineserver is not None:
            try:
                waited = subprocess.run(
                    [str(wineserver), "-w"],
                    env=env,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    timeout=max(0.1, deadline - time.monotonic()),
                    start_new_session=True,
                )
                if waited.returncode == 0:
                    return True
                logger.warning("wineserver -w ended with code %s", waited.returncode)
            except subprocess.TimeoutExpired:
                return False
            except OSError as exc:
                logger.warning("wineserver -w failed: %s", exc)
        else:
            logger.warning("No wineserver found next to %s", proton_bin)
        while any(item.group != process.pid for item in wine_processes.with_marker(env[wine_processes.MARKER])):
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.2)
        return True

    @staticmethod
    def _stop_proton(
        process: "subprocess.Popen[str]",
        env: Dict[str, str],
        proton_bin: Path,
    ) -> None:
        """Stop what is left of an installer run, and nothing else.

        ``wineserver -k`` ends every program in the prefix. It is not used when one
        is there that the installer did not start, such as the game. The programs of
        the run are found by its marker and by its process group.
        """
        marker = env[wine_processes.MARKER]
        others = wine_processes.others_in_prefix(Path(env["STEAM_COMPAT_DATA_PATH"]), marker)
        wineserver = PatchExecutionEngine._proton_wineserver(proton_bin)
        if others:
            logger.warning("Not stopping the whole prefix, others use it: %s", wine_processes.names(others))
        elif wineserver is not None:
            try:
                subprocess.run(
                    [str(wineserver), "-k"],
                    env=env,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    start_new_session=True,
                    timeout=PatchExecutionEngine._WINESERVER_KILL_TIMEOUT,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                logger.warning("wineserver -k failed: %s", exc)
        else:
            logger.warning("No wineserver found next to %s; killing the run's own processes only", proton_bin)
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        wine_processes.kill_marked(marker)
        try:
            process.wait(timeout=PatchExecutionEngine._PROTON_REAP_TIMEOUT)
        except subprocess.TimeoutExpired:
            logger.error("Proton process %s did not exit after SIGKILL", process.pid)

    @staticmethod
    def _run_proton(
        cmd: list,
        env: Dict[str, str],
        cwd: Path,
        proton_bin: Path,
    ) -> "subprocess.CompletedProcess[str]":
        """Run a Proton command in its own session, and wait for everything it starts.

        The time limit covers the whole run; when it is reached, the run is
        stopped. Output goes to temp files, not pipes, so a leftover process that
        keeps a pipe open cannot block the wait.
        """
        timeout = PatchExecutionEngine._PROTON_TIMEOUT
        deadline = time.monotonic() + timeout
        with wine_processes.tracked_run() as marker, \
                tempfile.TemporaryFile("w+") as out, tempfile.TemporaryFile("w+") as err:
            env = {**env, wine_processes.MARKER: marker}
            process = subprocess.Popen(
                cmd,
                env=env,
                cwd=cwd,
                stdout=out,
                stderr=err,
                text=True,
                start_new_session=True,
            )
            try:
                try:
                    returncode = process.wait(timeout=timeout)
                    finished = returncode != 0 or PatchExecutionEngine._wait_for_handed_over_work(
                        process, env, proton_bin, deadline
                    )
                except subprocess.TimeoutExpired:
                    finished = False
                if not finished:
                    running = wine_processes.names(wine_processes.with_marker(marker))
                    raise ProtonExecutionError(
                        "Proton executable timed out after "
                        f"{PatchExecutionEngine._format_timeout(timeout)}; the installer was stopped."
                        + (f" Still running: {', '.join(running)}." if running else "")
                    )
            finally:
                # Nothing the installer left behind may go on writing into the
                # stage after it is swapped in.
                PatchExecutionEngine._stop_proton(process, env, proton_bin)
            out.seek(0)
            err.seek(0)
            return subprocess.CompletedProcess(cmd, returncode, out.read(), err.read())

    @staticmethod
    @contextlib.contextmanager
    def _unpack_folder(job_dir: Union[str, Path]) -> Iterator[Path]:
        """A new, empty folder for one step's unpacked files. Deleted when the step ends."""
        folder = Path(tempfile.mkdtemp(prefix="unpacked_", dir=job_dir))
        try:
            yield folder
        finally:
            PatchExecutionEngine._remove_copy(folder)

    @staticmethod
    def _innoextract_for(exe_file: Path, log_callback: Callable[[str], None]) -> str:
        """The innoextract that can unpack this installer. Downloads it when it is not there yet."""
        found = inno_setup.file_format(exe_file)
        tool = resolve_tool("innoextract")
        other = tool is not None and Path(tool).parent != tool_bin_dir()  # maybe a newer one
        if found is not None and not inno_setup.is_readable(found) and not other:
            raise PatchExtractionError(
                f"{exe_file.name} was made with a version of Inno Setup that innoextract {inno_setup.VERSION} "
                "cannot read. Use a run_proton_executable step in patch.json to run it instead."
            )
        if tool is not None:
            return tool
        if found is None:
            raise PatchExtractionError(
                f"{exe_file.name} is not an installer made with Inno Setup, so Furokuya cannot unpack it. "
                "Use a run_proton_executable step in patch.json to run it instead."
            )
        log_callback("Downloading innoextract, which unpacks this installer (1 MB, only this once)...")
        return inno_setup.download(tool_bin_dir())

    @staticmethod
    def _unpack_inno(innoextract: str, exe_file: Path, extract_dir: Path) -> None:
        """Unpack an Inno Setup installer into ``extract_dir`` and check what it wrote."""
        cmd = [innoextract, "-s", "-d", str(extract_dir), str(exe_file)]
        logger.debug(f"Running innoextract command: {cmd}")
        before = PatchExecutionEngine._snapshot_cache_files(PATCH_SOURCE_ROOT)
        try:
            process = PatchExecutionEngine._run_tool(cmd, PatchExecutionEngine._EXTRACT_TIMEOUT)
        except subprocess.TimeoutExpired:
            raise PatchExtractionError("innoextract timed out after 15 minutes.")
        # innoextract only warns that it skipped encrypted files.
        if PatchExecutionEngine._wants_password(process):
            raise PatchExecutionEngine._password_error(exe_file.name)
        if process.returncode != 0:
            logger.error(f"innoextract Error Output:\n{process.stderr}\n{process.stdout}")
            raise PatchExtractionError(
                PatchExecutionEngine._with_reason(f"innoextract failed with code {process.returncode}", process)
            )
        # A link in the tool output must fail before app/ is followed or merged.
        PatchExecutionEngine._finish_extract(extract_dir, before)

    @staticmethod
    def _installer_in(folder: Path, archive_name: str) -> Tuple[Optional[Path], bool]:
        """The Inno Setup installer in an unpacked archive, and whether the archive holds more than that.

        A readme, a picture or the installer's own ``.bin`` files are nothing more.
        """
        files = [
            path for path in sorted(folder.rglob("*"))
            if path.is_file() and "__MACOSX" not in path.parts and path.name.lower() not in _NO_PATCH_NAMES
        ]
        programs = [path for path in files if path.suffix.lower() == ".exe"]
        installers = [path for path in programs[:MAX_PROGRAMS] if inno_setup.quick_file_format(path) is not None]
        if not installers:
            return None, True
        others = any(path not in installers and path.suffix.lower() not in _BESIDE_INSTALLER for path in files)
        if len(installers) > 1 and not others:
            raise PatchExtractionError(
                f"{archive_name} holds several installers: {BackupManager.name_some([p.name for p in installers])}. "
                "Unpack it yourself and keep only the one you want in the patch folder."
            )
        return installers[0], others

    @staticmethod
    def _unshare_files(folder: Path) -> None:
        """Make every file in ``folder`` a copy of its own, not one the installed game shares."""
        for path in [path for path in folder.rglob("*") if path.is_file() and not path.is_symlink()]:
            if path.stat().st_nlink > 1:
                BackupManager._place_file(path, path)

    @staticmethod
    def _unpack_archive(arc_file: Path, extract_dir: Path, on_size: Optional[Callable[[int], None]] = None) -> None:
        """Unpack a zip, tar, 7z or rar archive into ``extract_dir`` and check the result.

        ``on_size`` gets the unpacked size before anything is written, and may raise to stop.
        """
        import tarfile
        import zipfile

        arc_name = arc_file.name.lower()
        before = PatchExecutionEngine._snapshot_cache_files(PATCH_SOURCE_ROOT)
        records = None
        if arc_name.endswith('.zip'):
            with zipfile.ZipFile(arc_file, 'r') as zf:
                PatchExecutionEngine._safe_extract_zip(zf, extract_dir, on_size)
        elif arc_name.endswith(TAR_SUFFIXES):
            with tarfile.open(arc_file, 'r') as tar:
                PatchExecutionEngine._safe_extract_tar(tar, extract_dir, on_size)
        elif arc_file.suffix.lower() in {".7z", ".rar"}:
            seven_zip = resolve_tool("7z")
            if not seven_zip:
                raise PatchExtractionError(missing_tool_message("7z"))
            records = PatchExecutionEngine._list_7z_records(arc_file, seven_zip)
            unpacked_size = PatchExecutionEngine._reject_7z_records(records, arc_file, extract_dir)
            if any(record.get("Encrypted") == "+" for record in records):
                raise PatchExecutionEngine._password_error(arc_file.name)
            if on_size is not None:
                on_size(unpacked_size)
            try:
                result = PatchExecutionEngine._run_tool(
                    [seven_zip, "x", "-y", f"-o{extract_dir}", str(arc_file)],
                    PatchExecutionEngine._EXTRACT_TIMEOUT,
                )
            except subprocess.TimeoutExpired as exc:
                raise PatchExtractionError("7z timed out after 15 minutes.") from exc
            if result.returncode != 0:
                logger.error("7z output:\n%s\n%s", result.stdout, result.stderr)
                raise PatchExtractionError(PatchExecutionEngine._with_reason(
                    f"7z could not unpack {arc_file.name} (code {result.returncode})", result
                ))
        else:
            raise PatchExtractionError(
                f"Unsupported archive type '{arc_file.name}'. "
                f"Supported suffixes: {', '.join(ARCHIVE_SUFFIXES)}."
            )
        PatchExecutionEngine._finish_extract(extract_dir, before)
        if records is not None:
            PatchExecutionEngine._require_listed_files(records, arc_file, extract_dir)

    # Actions that run a Windows installer. It may read any file beside it
    # (split .bin volumes, data folders), so its whole folder is staged.
    _INSTALLER_ACTIONS = frozenset({"extract_inno_setup", "run_proton_executable"})

    @staticmethod
    def _source_rel(source: Any) -> str:
        """``source`` as a clean relative path (``""`` = the patch folder itself).

        Absolute paths and ``..`` that leave the folder are refused before
        anything is copied.
        """
        path = PatchExecutionEngine._forward_slashes(source)
        rel = PatchExecutionEngine._inner_path("" if path.strip() in ("", ".") else path)
        if rel is None:
            raise PatchSecurityError(f"Patch source is outside the patch folder: {source}")
        return rel

    @staticmethod
    def _archive_volume_prefix(name: str) -> Optional[str]:
        """Lower-case name prefix shared by the volumes of a split 7z or rar archive."""
        lower = name.lower()
        match = re.match(r"^(.+?)(?:\.part\d+)?\.rar$", lower) or re.match(r"^(.+)\.7z$", lower)
        return f"{match.group(1)}." if match else None

    @staticmethod
    def _source_spelling(source: Any, rel: str) -> str:
        """``rel`` as the patch folder spells it, when it differs only in case."""
        if not rel or source.kind(rel) is not None:
            return rel
        names = InstalledNames("The patch folder", source.listdir)
        found = ""
        for part in rel.split("/"):
            found = posixpath.join(found, names.find(found, part))
        return found

    @staticmethod
    def _plan_source_copy(actions: Any, source: Any) -> List[Tuple[str, str]]:
        """Files and folders of the patch folder the actions need, as ``(rel, kind)``.

        ``kind`` is ``"file"`` or ``"dir"``; ``("", "dir")`` is the whole folder.
        A copy or archive action needs only its own source; a 7z or rar archive
        also needs its other volumes; an installer needs its own folder, or only its
        ``.bin`` files when the step says ``alone``. Sources
        that do not exist are left out (the action reports them). Entries inside
        a planned folder are dropped.
        """
        picked: Dict[str, str] = {}
        for action in actions if isinstance(actions, list) else []:
            action_type = action.get("type") if isinstance(action, dict) else None
            if action_type not in (
                "copy_file", "extract_archive", *PatchExecutionEngine._INSTALLER_ACTIONS
            ):
                continue  # an unknown step fails when it runs; it needs no source
            rel = PatchExecutionEngine._source_rel(action.get("source", ""))
            source.check(rel)
            rel = PatchExecutionEngine._source_spelling(source, rel)
            source.check(rel)
            kind = source.kind(rel)
            if kind is None:
                continue
            if action_type in PatchExecutionEngine._INSTALLER_ACTIONS and kind == "file":
                parent = posixpath.dirname(rel)
                if not action.get("alone"):
                    picked[parent] = "dir"
                    continue
                picked[rel] = kind
                volume = re.compile(re.escape(posixpath.basename(rel)[:-len(".exe")]) + r"-\d+[a-z]?\.bin", re.IGNORECASE)
                for name in filter(volume.fullmatch, source.listdir(parent)):
                    sibling = posixpath.join(parent, name)
                    source.check(sibling)
                    picked[sibling] = "file"
                continue
            picked[rel] = kind
            if action_type == "extract_archive" and kind == "file":
                prefix = PatchExecutionEngine._archive_volume_prefix(posixpath.basename(rel))
                if prefix is None:
                    continue
                parent = posixpath.dirname(rel)
                for name in source.listdir(parent):
                    if not name.lower().startswith(prefix):
                        continue
                    sibling = posixpath.join(parent, name) if parent else name
                    if sibling in picked:
                        continue
                    if source.kind(sibling) == "file":
                        source.check(sibling)
                        picked[sibling] = "file"
        if picked.get("") == "dir":
            source.check_tree("")
            return [("", "dir")]
        folders = {rel for rel, kind in picked.items() if kind == "dir"}
        for rel in folders:
            source.check_tree(rel)

        def covered(rel: str) -> bool:
            parts = rel.split("/")
            return any("/".join(parts[:i]) in folders for i in range(1, len(parts)))

        return [(rel, kind) for rel, kind in sorted(picked.items()) if not covered(rel)]

    @staticmethod
    def _source_sizes(actions: Any, source: Any, plan: List[Tuple[str, str]]) -> Tuple[int, int]:
        """Bytes the planned copy takes, and how many of them ``copy_file`` steps put into the game as they are.

        Only what is known for sure: a source whose size cannot be read counts as nothing.
        """
        sizes: Dict[str, int] = {}
        for rel, kind in plan:
            try:
                sizes[rel] = source.size(rel, kind)
            except (FurokuyaError, _SmbStalled):
                raise
            except Exception as exc:
                logger.debug("The size of %s in the patch source is not known: %s", rel or ".", exc)
        as_they_are = 0
        for action in actions:
            if action.get("type") == "copy_file":
                rel = PatchExecutionEngine._source_rel(action.get("source", ""))
                as_they_are += sizes.get(PatchExecutionEngine._source_spelling(source, rel), 0)
        return sum(sizes.values()), as_they_are

    @staticmethod
    def _stage_patch_sources(
        actions: Any, source: Any, working: Path, fits: Optional[Callable[[int, int], None]] = None
    ) -> List[Tuple[str, str]]:
        """Copy only what the actions need from ``source`` into ``working``.

        ``fits(game, cache)`` gets the bytes this will need on the two drives and may raise to stop.
        """
        reading = "the patch folder"
        try:
            plan = PatchExecutionEngine._plan_source_copy(actions, source)
            if fits is not None:
                copied, as_they_are = PatchExecutionEngine._source_sizes(actions, source, plan)
                fits(as_they_are, copied)
            for rel, kind in plan:
                reading = rel or reading
                dest = working / rel if rel else working
                if rel:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                if kind == "dir":
                    source.copy_tree(rel, dest)
                else:
                    source.copy_file(rel, dest)
            return plan
        except FurokuyaError:
            raise
        except Exception as exc:  # smbclient has errors of its own beside OSError
            logger.error("Copying %s failed: %s", reading, exc)
            why: object = getattr(exc, "strerror", None) or exc
            if isinstance(exc, shutil.Error) and exc.args and isinstance(exc.args[0], list) and exc.args[0]:
                why = exc.args[0][0][-1]  # copytree lists (from, to, reason) for each file
            raise PatchCopyError(
                f"Could not copy {reading} from the patch source: {tool_output.reason('', str(why))}"
            ) from exc

    # A patch source copy older than this was left by a crashed or killed run.
    STALE_SOURCE_COPY_SECONDS = 6 * 60 * 60

    @staticmethod
    def sweep_stale_source_copies(root: Optional[Path] = None, now: Optional[float] = None) -> None:
        """Remove ``furokuya_*`` source copies a crashed run left in the cache.

        Copies for every game are swept, not only the one being patched. Only
        copies older than ``STALE_SOURCE_COPY_SECONDS`` go, so a run still in
        progress keeps its copy. Symlinks are unlinked and not followed.
        """
        root = PATCH_SOURCE_ROOT if root is None else Path(root)
        current = time.time() if now is None else now
        try:
            entries = list(root.iterdir())
        except OSError:
            return
        for entry in entries:
            if not entry.name.startswith("furokuya_"):
                continue
            try:
                age = current - entry.lstat().st_mtime
            except OSError:
                continue
            if age < PatchExecutionEngine.STALE_SOURCE_COPY_SECONDS:
                continue
            try:
                if entry.is_symlink() or not entry.is_dir():
                    entry.unlink()
                else:
                    PatchExecutionEngine._make_writable(entry)
                    shutil.rmtree(entry)
                logger.info("Removed stale patch source copy %s", entry.name)
            except OSError as exc:
                logger.warning("Failed to remove stale patch source copy %s: %s", entry.name, exc)

    @staticmethod
    def apply_patch(
        game_data: GameData,
        patch_data: PatchData,
        config_manager: Any,
        log_callback: Callable[[str], None],
        ignore_space: bool = False,
        ignore_update: bool = False,
        backup: str = BACKUP_FULL,
    ) -> bool:
        """Applies the patch logic based on the 'actions' from patch.json.

        Stops with ``NotEnoughSpaceError`` when a drive is too full for what has
        to be copied, and with ``SteamUpdateUnfinishedError`` when Steam has not
        finished the game. ``ignore_space=True`` and ``ignore_update=True`` go on
        anyway; pass them only after the user confirmed. ``backup`` is
        what to save first (``BACKUP_KINDS``). A backup that is there and fits stays in use.
        """
        raw_app_id = patch_data.get('steam_app_id')
        if isinstance(raw_app_id, (str, int)):
            app_id: Union[str, int] = raw_app_id
        else:
            app_id = str(game_data.get('steam_app_id') or "")
        # The stage, swap and recovery work beside the real folder when the
        # install is reached through a link. steam_path finds the app manifest.
        steam_path = Path(game_data['path'])
        install_dir = BackupManager.real_install_dir(steam_path)
        source_dir = patch_data.get('patch_source_dir')
        if not isinstance(source_dir, str) or not source_dir:
            raise BackupError("Patch source directory is missing")
        settings = config_snapshot(config_manager)
        mode = settings.get('mode')
        actions = patch_data.get('actions', [])

        temp_dir = None
        game_staging = None
        swapped = False
        after: List[str] = []  # about copies of the game that were kept or are left
        held = HeldNotes(log_callback)
        working_source = Path(source_dir)

        try:
            log_callback(Progress(f"Starting patch for {game_data['name']}...", PATCH_GET_READY))
            if not isinstance(actions, list) or not actions:
                raise PatchExtractionError("This patch has no steps, so there is nothing to install.")
            BackupManager.require_game_closed(install_dir)
            PatchExecutionEngine._require_steam_done(game_data, app_id, ignore_update)
            tell_user(log_callback, BackupManager.recover_interrupted_swap(install_dir))
            if not install_dir.exists():
                raise BackupError(f"Game directory does not exist: {install_dir}")
            tell_user(log_callback, BackupManager.sweep_abandoned_stages(install_dir))
            # Stops here, not after all the work, when the backup is damaged.
            has_backup = BackupManager.backup_to_reuse(steam_path) is not None
            if backup == BACKUP_LIGHT and not has_backup and BackupManager.has_patch_record(install_dir):
                log_callback("A patch is in the game already, so its original files cannot be saved any more.")
                backup = BACKUP_NONE

            # Fingerprint the live tree before any staging so a leaked write aborts the commit.
            live_baseline = PatchExecutionEngine._fingerprint_install(install_dir)
            game_staging = BackupManager.make_staging_dir(install_dir)
            # A Proton installer may rewrite files in place. Give it real copies,
            # never hardlinks shared with the live install.
            runs_proton = any(
                isinstance(action, dict) and action.get("type") == "run_proton_executable"
                for action in actions
            )
            links = can_hardlink(game_staging)
            live_size = sum(entry[2] for entry in live_baseline.values())
            backup_size = live_size
            if has_backup or backup != BACKUP_FULL:
                backup_size = 0 if links else tree_size(install_dir / BackupManager.BACKUP_DIR_NAME)
            space = SpaceCheck(install_dir.parent, PATCH_SOURCE_ROOT, ignore_space)

            def fits(game: int, cache: int = 0) -> None:
                space.require(game + backup_size, cache)  # the backup comes last

            fits(0 if links and not runs_proton else live_size)
            if runs_proton:
                log_callback("Copying the game to a staging folder for the installer...")
            BackupManager._clone_tree(
                install_dir,
                game_staging,
                skip_dir_names={BackupManager.BACKUP_DIR_NAME},
                link_files=not runs_proton,
                on_file=None if links and not runs_proton else file_progress(
                    log_callback, "Copying the game", len(live_baseline)
                ),
            )
            stage_root = game_staging
            PatchExecutionEngine._require_live_unchanged(install_dir, live_baseline)

            # Stage patch sources on the home cache disk. Proton must not mmap a NAS
            # mount, and the default temp directory is a small tmpfs on SteamOS.
            # The game shadow above stays a sibling of the install so the final
            # rename stays on one filesystem.
            log_callback(Progress("Staging patch files to a local temporary folder...", PATCH_GET_READY))
            ensure_private_cache_dir(PATCH_SOURCE_ROOT.parent)
            PATCH_SOURCE_ROOT.mkdir(parents=True, exist_ok=True)
            os.chmod(PATCH_SOURCE_ROOT, 0o700)
            PatchExecutionEngine.sweep_stale_source_copies(PATCH_SOURCE_ROOT)
            temp_dir = tempfile.mkdtemp(prefix=f"furokuya_{app_id}_", dir=PATCH_SOURCE_ROOT)
            # Archives are unpacked beside this copy, never in it: a later step
            # may copy the whole patch folder into the game.
            working_source = Path(temp_dir) / "source"
            working_source.mkdir()

            # Only the files the actions use are copied (and hashed below), not
            # the whole folder: a flat folder of archives may hold many games.
            if mode == 'smb':
                from .patch_repository import SMB_CONNECT_TIMEOUT, redact_secret, share_settings, smb_session
                smb_config = share_settings(settings)
                # Do not rely on a session an earlier scan may have opened. A
                # failed copy makes the next session start on fresh connections.
                with contextlib.ExitStack() as session:
                    if smb_config.get('smb_server') and smb_config.get('smb_share'):
                        try:
                            # Same short connect wait as the library scan. The
                            # transfers have a limit of their own.
                            session.enter_context(
                                smb_session(smb_config, connect_timeout=SMB_CONNECT_TIMEOUT)
                            )
                        except PatchSourceError:
                            raise
                        except Exception as exc:
                            raise PatchSourceError(
                                f"Could not connect to the SMB share (no answer within "
                                f"{SMB_CONNECT_TIMEOUT} seconds, or it refused the login): "
                                + redact_secret(exc, smb_config.get('smb_password')),
                                "server_unreachable",
                            ) from None
                    PatchExecutionEngine._stage_patch_sources(
                        actions, _SmbPatchSource(source_dir), working_source, fits
                    )
            else:
                # Local mode (which is often an fstab NAS mount).
                # We copy to local disk to avoid Wine mmap/locking crashes.
                PatchExecutionEngine._stage_patch_sources(
                    actions, _LocalPatchSource(source_dir), working_source, fits
                )

            PatchExecutionEngine._make_writable(working_source)
            source_files = PatchExecutionEngine._hash_source_files(working_source)

            supplied: Set[str] = set()  # every file the steps brought, changed or not
            misplaced: Set[str] = set()  # files an earlier Furokuya put one folder too deep, gone now
            record = BackupManager.read_file_record(install_dir)
            earlier: Set[str] = record["added"] if record is not None else set()

            def copy_unpacked(unpacked: Path, dest_path: Path, archive_name: str) -> List[Path]:
                """Put what Furokuya itself unpacked from an archive where it belongs in the game."""
                contents = patch_layout.contents_for_game(unpacked, dest_path, stage_root, earlier)
                if contents != unpacked:
                    log_callback(f"Leaving out the folder {contents.relative_to(unpacked)}, which only holds the patch.")
                    moved = patch_layout.remove_misplaced(unpacked, dest_path, stage_root, earlier)
                    misplaced.update(moved)
                    if moved:
                        log_callback(f"Removed {len(moved)} file(s) that were in the wrong folder of the game.")
                else:
                    strange = patch_layout.only_new_folders(contents, dest_path, stage_root, earlier)
                    if strange:
                        held(UserNote(
                            f"Everything in {archive_name} went into folders that the game did not have: "
                            f"{BackupManager.name_some(strange)}. Check in the game whether the patch works. "
                            "If it does not, its files may belong somewhere else in the game folder."
                        ))
                return PatchExecutionEngine._merge_tree(contents, dest_path, confine_root=stage_root)

            def unpack_installer(exe_file: Path, dest_path: Path, recognized: bool) -> List[Path]:
                """Put the files of an Inno Setup installer into the game, without running it."""
                innoextract = PatchExecutionEngine._innoextract_for(exe_file, log_callback)
                log_callback("Extracting natively using innoextract...")

                with PatchExecutionEngine._unpack_folder(temp_dir) as unpacked:
                    PatchExecutionEngine._unpack_inno(innoextract, exe_file, unpacked)
                    # Inno Setup packages usually hide the actual game files
                    # inside an internal 'app/' folder. That is what we want then.
                    app_dir = unpacked / "app"
                    if recognized and not app_dir.is_dir():
                        raise PatchExtractionError(
                            f"{exe_file.name} does not say plainly where its files belong, so Furokuya changed "
                            "nothing. A run_proton_executable step in a patch.json can run the installer instead."
                        )
                    source_copy_dir = app_dir if app_dir.exists() else unpacked
                    if recognized:
                        for name, own_files in inno_setup.KEEP_OF_GAME.items():
                            for own in own_files if (app_dir / name).is_file() else ():
                                if (dest_path / own).is_file():
                                    (app_dir / own).unlink(missing_ok=True)
                        for name, wanted in inno_setup.RENAMES.items():
                            if (app_dir / name).is_file() and not (app_dir / wanted).exists():
                                (app_dir / name).rename(app_dir / wanted)

                    log_callback("Copying extracted files to game directory...")
                    fits(PatchExecutionEngine._reject_unpacked_tree(source_copy_dir))
                    installed = PatchExecutionEngine._merge_tree(
                        source_copy_dir, dest_path, confine_root=stage_root
                    )
                if recognized:
                    # What the installer does beside copying files, such as renaming one, is left out.
                    held(UserNote(
                        f"Furokuya unpacked {exe_file.name} instead of running it. "
                        "Check in the game whether the patch works."
                    ))
                return installed

            def run_installer(exe_file: Path, given_args: List[str]) -> None:
                """Run a Windows installer with the game's Proton."""
                steam_root = SteamScanner.get_steam_root()
                library_path, prefix_id = PatchExecutionEngine._proton_location(game_data, app_id, steam_root)

                # Proton/Wine maps the Linux root (/) to the Windows Z: drive.
                # We must convert the path for Windows installers to understand it.
                # Wine itself quotes an argument that has spaces. Quotes put in here
                # would become part of the path.
                win_install_dir = "Z:" + str(stage_root).replace('/', '\\')

                args = []
                for arg in given_args:
                    arg_str = arg.replace("{game_dir}", str(stage_root))
                    arg_str = arg_str.replace("{game_dir_win}", win_install_dir)
                    args.append(arg_str)

                compatdata_path = library_path / "steamapps" / "compatdata" / prefix_id
                PatchExecutionEngine._require_idle_prefix(compatdata_path)
                proton_bin = PatchExecutionEngine._proton_for_game(
                    steam_root, library_path, prefix_id, compatdata_path, log_callback
                )

                # Set up environment variables required by Proton
                env = os.environ.copy()
                env["STEAM_COMPAT_DATA_PATH"] = str(compatdata_path)
                env["STEAM_COMPAT_CLIENT_INSTALL_PATH"] = str(steam_root)
                env["STEAM_COMPAT_APP_ID"] = prefix_id
                # Explicitly set WINEPREFIX for better stability
                env["WINEPREFIX"] = str(compatdata_path / "pfx")

                cmd = [str(proton_bin), "run", str(exe_file)] + args
                logger.debug(f"Running command: {cmd}")

                exe_cwd = exe_file.parent
                # Proton makes the prefix itself, but fails without the folder it goes into.
                if not compatdata_path.exists() and (library_path / "steamapps").is_dir():
                    log_callback("This game has not been started yet; Proton sets up its prefix first...")
                    compatdata_path.mkdir(parents=True, exist_ok=True)
                before_installer = PatchExecutionEngine._fingerprint_install(stage_root)
                process = PatchExecutionEngine._run_proton(cmd, env, exe_cwd, proton_bin)
                if process.returncode != 0:
                    logger.error(f"Proton Error Output:\n{process.stderr}")
                    raise ProtonExecutionError(PatchExecutionEngine._with_reason(
                        f"Proton executable failed with code {process.returncode}", process
                    ))
                after_installer = PatchExecutionEngine._fingerprint_install(stage_root)
                supplied.update({
                    rel for rel, entry in after_installer.items() if before_installer.get(rel) != entry
                })
                if after_installer == before_installer:
                    # Not an error: it may only have changed the registry.
                    log_callback(UserNote(
                        f"The installer {exe_file.name} finished without changing a file in the game folder. "
                        "Check in the game whether the patch works."
                    ))

            # 2. Execute Actions
            for i, action in enumerate(actions):
                action_type = action.get('type')
                log_callback(Progress(f"Executing step {i+1}/{len(actions)}: {action_type}...", PATCH_APPLY))
                installed: List[Path] = []
                # Messages name the path in the patch folder, not in the working copy.
                shown_source = PatchExecutionEngine._source_rel(action.get('source', '')) or "."

                if action_type == 'copy_file':
                    src_file = PatchExecutionEngine._resolve_action_source(
                        action.get('source', ''), working_source
                    )
                    raw_dest = PatchExecutionEngine._forward_slashes(action.get('destination', ''))
                    dest_path = PatchExecutionEngine._resolve_action_destination(raw_dest, stage_root)

                    logger.debug(f"Attempting to copy from '{src_file}' to '{dest_path}'")

                    if not src_file.exists():
                        raise PatchExtractionError(f"Source file/folder does not exist: {shown_source}")

                    if src_file.is_dir():
                        installed = PatchExecutionEngine._merge_tree(src_file, dest_path, confine_root=stage_root)
                    else:
                        # If destination ends in a slash, treat it as a directory to copy into
                        if raw_dest.endswith('/') or dest_path.is_dir():
                            dest_path.mkdir(parents=True, exist_ok=True)
                            dest_path = PatchExecutionEngine._spelled(dest_path, src_file.name, "The game folder")
                        BackupManager._place_file(src_file, dest_path)
                        installed = [dest_path]

                elif action_type == 'extract_inno_setup':
                    exe_file = PatchExecutionEngine._resolve_action_source(
                        action.get('source', ''), working_source
                    )
                    raw_dest = action.get('destination', '{game_dir}')
                    dest_path = PatchExecutionEngine._resolve_action_destination(raw_dest, stage_root)

                    logger.debug(f"Checking for executable at: {exe_file}")

                    # 1. Check if the file actually exists
                    if not exe_file.exists():
                        files_present = [f.name for f in working_source.iterdir()]
                        raise PatchExtractionError(f"File not found: '{exe_file.name}'\nCheck patch.json for typos.\nFiles actually in folder: {files_present}")

                    # 2. Check if we have read permissions (NAS copies can sometimes be strict)
                    if not os.access(exe_file, os.R_OK):
                        logger.debug(f"Missing read permissions on {exe_file}. Attempting to fix...")
                        exe_file.chmod(0o644)

                    installed = unpack_installer(exe_file, dest_path, bool(action.get("recognized")))

                elif action_type == 'extract_archive':
                    arc_file = PatchExecutionEngine._resolve_action_source(
                        action.get('source', ''), working_source
                    )
                    raw_dest = action.get('destination', '{game_dir}')
                    dest_path = PatchExecutionEngine._resolve_action_destination(raw_dest, stage_root)

                    if not arc_file.exists():
                        raise PatchExtractionError(f"Archive file not found: {shown_source}")

                    log_callback(f"Extracting {arc_file.name} to game directory...")
                    with PatchExecutionEngine._unpack_folder(temp_dir) as unpacked:
                        # Unpacked in the cache first, then copied into the game.
                        PatchExecutionEngine._unpack_archive(arc_file, unpacked, lambda size: fits(size, size))
                        PatchExecutionEngine._reject_unpacked_tree(unpacked)
                        installer, others = (
                            PatchExecutionEngine._installer_in(unpacked, arc_file.name)
                            if action.get("recognized") else (None, False)
                        )
                        if installer is None or others:
                            installed = (
                                copy_unpacked(unpacked, dest_path, arc_file.name) if action.get("recognized")
                                else PatchExecutionEngine._merge_tree(unpacked, dest_path, confine_root=stage_root)
                            )
                            if installer is not None:
                                held(UserNote(
                                    f"{arc_file.name} also holds an installer, {installer.name}. "
                                    "Furokuya put it into the game folder and did not run it."
                                ))
                        elif inno_setup.is_readable(inno_setup.file_format(installer) or ()):
                            installed = unpack_installer(installer, dest_path, True)
                        else:
                            if not runs_proton:
                                fits(live_size)
                                log_callback("Copying the game to a staging folder for the installer...")
                                PatchExecutionEngine._unshare_files(stage_root)
                                runs_proton = True
                            run_installer(installer, list(inno_setup.SILENT_ARGS))
                            action_type = "run_proton_executable"  # it may change no file

                elif action_type == 'run_proton_executable':
                    exe_file = PatchExecutionEngine._resolve_action_source(
                        action.get('source', ''), working_source
                    )

                    # 1. Safety Check: Verify the file actually exists before letting Wine crash
                    if not exe_file.exists():
                        files_present = [f.name for f in exe_file.parent.iterdir()] if exe_file.parent.exists() else []
                        raise ProtonExecutionError(f"Proton Error: File not found at '{shown_source}'.\nFiles in that folder: {files_present}")

                    run_installer(exe_file, action.get('args', []))
                else:
                    raise PatchExtractionError(f"Unknown patch action type: '{action_type}'. Check patch.json for errors.")

                if not installed and action_type != 'run_proton_executable':
                    raise PatchExtractionError(
                        f"Step {i+1} of the patch has nothing to install: "
                        f"{action.get('source') or 'the patch folder'} holds no files."
                    )
                supplied |= PatchExecutionEngine._names_in_stage(stage_root, installed)

            PatchExecutionEngine._set_installed_modes(install_dir, stage_root, supplied)
            PatchExecutionEngine._require_live_unchanged(install_dir, live_baseline)

            kept_saves = PatchExecutionEngine._keep_live_saves(install_dir, stage_root, live_baseline)
            if kept_saves:
                log_callback(
                    f"Kept your own save files and skipped the patch's: {BackupManager.name_some(kept_saves)}."
                )

            # Record what this patch added and replaced, so a restore deletes only
            # files the patch put there. Lists from an earlier Furokuya patch carry over.
            added_files, replaced_files = PatchExecutionEngine._stage_changes(
                install_dir, stage_root, live_baseline
            )
            already_there = PatchExecutionEngine._already_there(
                install_dir, supplied, added_files | replaced_files
            )
            misplaced = {rel for rel in misplaced if not os.path.lexists(stage_root / rel)}
            lost_files = BackupManager.files_lost(stage_root, live_baseline, replaced_files) - misplaced
            previous = BackupManager.read_file_record(install_dir)
            user_files, aside_name = BackupManager.keep_files_missing_from_backup(
                steam_path,
                stage_root,
                replaced_files,
                previous["added"] | previous["replaced"] if previous is not None else set(),
            )
            if user_files:
                held(UserNote(
                    f"This patch replaced {len(user_files)} file(s) that changed after the backup was "
                    f"made: {BackupManager.name_some(user_files)}. The versions you had are in "
                    f"{aside_name} in the game folder."
                ))
            if previous is not None:
                # Patches go on top of each other, so nothing is removed here.
                staying = sorted(
                    rel for rel in (previous["added"] | previous["replaced"]) - supplied - added_files - replaced_files
                    if not BackupManager.is_protected_save_path(rel) and os.path.lexists(stage_root / rel)
                )
                if staying:
                    held(UserNote(
                        f"{len(staying)} file(s) of an earlier patch stay in the game, because this patch does not "
                        f"bring them: {BackupManager.name_some(staying)}. If they do not go together, restore the "
                        "original files first and then apply this patch again."
                    ))
                added_files |= previous["added"] - misplaced
                replaced_files |= previous["replaced"]
                file_list_complete = bool(previous["complete"])
            else:
                tracking_live = install_dir / BackupManager.TRACKING_FILE_NAME
                file_list_complete = not (tracking_live.exists() or tracking_live.is_symlink())
            replaced_files -= added_files

            # A patch action may have written .backup into the stage. Replace that
            # tree from the live backup, or create the backup only after it is gone.
            if not links and backup == BACKUP_LIGHT:
                fits(sum(live_baseline[rel][2] for rel in lost_files if rel in live_baseline))
            if has_backup or backup != BACKUP_NONE:
                log_callback(Progress("Saving the backup...", PATCH_BACK_UP))
            BackupManager.replace_stage_backup(
                stage_root,
                steam_path,
                app_id,
                game_data['name'],
                log_callback=held,
                already_there=already_there,
                kind=backup,
                lost=lost_files,
                added=added_files,
            )
            PatchExecutionEngine._require_live_unchanged(install_dir, live_baseline)

            # The staged file is a hardlink of the live one after an earlier patch
            # (or something the patch put there), so it is never written in place.
            tracking_file = stage_root / BackupManager.TRACKING_FILE_NAME
            if tracking_file.is_dir() and not tracking_file.is_symlink():
                shutil.rmtree(tracking_file)
            elif os.path.lexists(tracking_file):
                tracking_file.unlink()
            metadata = {
                "steam_app_id": app_id,
                "game_name": game_data['name'],
                "applied_timestamp": time.time(),
                "status": "success",
                "actions_applied": len(actions),
                "proton_action_ran": runs_proton,
                "source_path": str(source_dir) if source_dir else "",
                "actions": actions,
                "source_files": source_files,
                "added_files": sorted(added_files),
                "replaced_files": sorted(replaced_files),
                "file_list_complete": file_list_complete,
            }
            with open(tracking_file, 'w') as f:
                json.dump(metadata, f)

            update_is_due = False

            def last_checks() -> None:
                nonlocal update_is_due
                PatchExecutionEngine._require_live_unchanged(install_dir, live_baseline)
                BackupManager.require_game_closed(install_dir)
                update_is_due = PatchExecutionEngine._require_steam_done(game_data, app_id, ignore_update)

            last_checks()
            log_callback(Progress("Putting the patched game in place...", PATCH_PUT_IN_PLACE))
            after += BackupManager.commit_directory_swap(stage_root, install_dir, last_checks) or []
            swapped = True
            held.release()
            if update_is_due:
                after.append(
                    f"Steam has an update waiting for {game_data['name']}. It can replace files of the patch when "
                    "it is installed. Then apply the patch again."
                )
            log_callback(f"Patch successfully applied to {game_data['name']}!")
            return True

        except Exception as e:
            logger.error(f"CRITICAL ERROR: {str(e)}")
            log_callback(f"Error applying patch: {str(e)}")
            raise e
        finally:
            if temp_dir:
                PatchExecutionEngine._remove_copy(temp_dir)
            if game_staging is not None and not swapped:
                after += BackupManager.remove_stage(game_staging)
            if install_dir.exists():
                BackupManager.recover_interrupted_swap(install_dir)
            tell_user(log_callback, after)
