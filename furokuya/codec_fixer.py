import logging
import re
import stat
from pathlib import Path
from typing import Callable, Optional

from .install_lock import InstallLockCancelled, InstallLockTimeout, install_lock
from .safe_write import atomic_write_bytes, atomic_write_text
from .steam_paths import library_folders
from .steam_scanner import SteamScanner

logger = logging.getLogger(__name__)

# How long to wait for another Furokuya that changes the same prefix. That takes seconds.
PREFIX_LOCK_WAIT_SECONDS = 60.0
WAITING_FOR_PREFIX_MESSAGE = "Waiting for another Furokuya that changes this Proton prefix to finish..."


class CodecFixer:
    """
    Automates fixing broken video cutscenes / opening movies for Visual Novels
    running under Steam Proton prefixes (Media Foundation, Quartz, DirectShow, WMP).
    """

    # Common registry overrides for Japanese VN engines (KiriKiri, CatSystem2, Siglus, Unity)
    DLL_OVERRIDES = {
        "mfplay": "native,builtin",
        "quartz": "native,builtin",
        "amstream": "native,builtin",
        "devenum": "native,builtin",
        "wmp": "native,builtin"
    }

    # Registry section name as written in user.reg (doubled backslashes).
    SECTION_NAME = "Software\\\\Wine\\\\DllOverrides"

    @staticmethod
    def find_game_prefix(app_id: str) -> Optional[Path]:
        """Locates the Steam Proton compatdata prefix for a given AppID.

        The one in the library that holds the game comes first: a game that
        was moved can leave an old prefix behind in another library.
        """
        libraries = CodecFixer._libraries()
        home = CodecFixer._game_library(app_id, libraries)
        for library in ([home] if home is not None else []) + libraries:
            pfx = library / "steamapps" / "compatdata" / str(app_id) / "pfx"
            if pfx.exists() and (pfx / "user.reg").exists():
                return pfx

        return None

    @staticmethod
    def _libraries() -> list[Path]:
        steam_root = SteamScanner.get_steam_root()
        return library_folders(steam_root) if steam_root else []

    @staticmethod
    def _game_library(app_id: str, libraries: list[Path]) -> Optional[Path]:
        """The library Steam has the game in. None for a non-Steam game."""
        manifest = Path("steamapps", f"appmanifest_{app_id}.acf")
        return next((library for library in libraries if (library / manifest).is_file()), None)

    @staticmethod
    def _other_library_note(app_id: str, prefix: Path) -> str:
        """Said with a result when the only prefix is not in the game's own library, else empty."""
        home = CodecFixer._game_library(app_id, CodecFixer._libraries())
        if home is None or prefix == home / "steamapps" / "compatdata" / str(app_id) / "pfx":
            return ""
        return (
            f" The game has no Proton prefix in its own Steam library, so the one in {prefix.parent} was used. "
            "If videos still do not play, start the game once through Steam and apply the fix again."
        )

    @staticmethod
    def _is_section_header(line: str, name: str) -> bool:
        """True for ``[name]``, in any case, with an optional Wine timestamp after it."""
        text = line.strip()
        header = f"[{name}]"
        if not text.lower().startswith(header.lower()):
            return False
        rest = text[len(header):].strip()
        return rest == "" or rest.isdigit()

    @staticmethod
    def prefix_in_use(prefix: Path, proc_root: Path = Path("/proc")) -> bool:
        """True when a wineserver is running for this prefix.

        A running wineserver rewrites user.reg when it exits, so an edit made
        meanwhile would be lost.
        """
        try:
            target = str(Path(prefix).resolve())
        except OSError:
            target = str(prefix)
        try:
            entries = list(proc_root.iterdir())
        except OSError:
            return False
        for entry in entries:
            if not entry.name.isdigit():
                continue
            try:
                if (entry / "comm").read_text(errors="ignore").strip() != "wineserver":
                    continue
                environ = (entry / "environ").read_bytes()
            except OSError:
                continue
            for item in environ.split(b"\0"):
                if not item.startswith(b"WINEPREFIX="):
                    continue
                value = item[len(b"WINEPREFIX="):].decode(errors="ignore")
                try:
                    value = str(Path(value).resolve())
                except OSError:
                    pass
                if value == target:
                    return True
        return False

    # ``"name"=`` or ``"*name"=``. Wine looks at the second form for a DLL that is loaded by its full path.
    _ENTRY = re.compile(r'\s*"(\*?)([^"\\]+)"\s*=')

    @staticmethod
    def _merged_registry(content: str) -> str:
        """Return user.reg text with the DLL overrides set; unchanged if already set.

        Wine ignores case in the names of sections and DLLs, so an entry is
        corrected however it is spelled, and a second one is never added.
        """
        wanted = CodecFixer.DLL_OVERRIDES
        name = CodecFixer.SECTION_NAME
        lines = content.splitlines(keepends=True)
        inside = False
        end = 0  # just behind the last line of the (last) section
        seen: set[str] = set()
        for i, line in enumerate(lines):
            if line.startswith("["):
                inside = CodecFixer._is_section_header(line, name)
            if not inside:
                continue
            if line.strip():
                end = i + 1
            entry = CodecFixer._ENTRY.match(line)
            dll = entry.group(2).lower() if entry else ""
            if entry is None or dll not in wanted:
                continue
            if not entry.group(1):
                seen.add(dll)
            correct = f'"{entry.group(1)}{entry.group(2)}"="{wanted[dll]}"'
            if line.strip() != correct:
                lines[i] = correct + line[len(line.rstrip("\r\n")):]

        missing = [f'"{dll}"="{mode}"\n' for dll, mode in wanted.items() if dll not in seen]
        if not missing:
            return "".join(lines)
        if not end:
            end = len(lines)
            missing = ["\n", f"[{name}]\n", *missing]
        if lines and not lines[end - 1].endswith("\n"):
            lines[end - 1] += "\n"
        return "".join(lines[:end] + missing + lines[end:])

    @staticmethod
    def apply_video_fixes(
        app_id: str,
        should_cancel: Optional[Callable[[], bool]] = None,
        log_callback: Optional[Callable[[str], None]] = None,
    ) -> tuple[bool, str]:
        """
        Configures Media Foundation and DirectShow DLL overrides inside the game's Proton user.reg.
        Returns: (success: bool, message: str)

        Raises ``InstallLockTimeout`` when another Furokuya keeps the prefix busy, and
        ``InstallLockCancelled`` when ``should_cancel()`` turns true meanwhile.
        """
        prefix = CodecFixer.find_game_prefix(app_id)
        if not prefix:
            return False, f"Proton prefix not found for App #{app_id}. Launch the game once through Steam first to generate its prefix."

        user_reg = prefix / "user.reg"
        if not user_reg.exists():
            return False, f"user.reg not found in {prefix}"

        try:
            # Lock the prefix itself, not just the game install.
            with install_lock(
                prefix,
                timeout=PREFIX_LOCK_WAIT_SECONDS,
                on_wait=lambda: log_callback(WAITING_FOR_PREFIX_MESSAGE) if log_callback else None,
                should_cancel=should_cancel,
            ):
                if CodecFixer.prefix_in_use(prefix):
                    return False, (
                        f"The game's Wine server is still running (App #{app_id}). "
                        "Close the game, wait a few seconds, then try again."
                    )
                # Bytes that are no UTF-8 are kept as they are.
                original = user_reg.read_bytes()
                content = original.decode("utf-8", errors="surrogateescape")
                updated = CodecFixer._merged_registry(content)
                if updated == content:
                    return True, (
                        f"No change needed: the video overrides are already set (App #{app_id})."
                        + CodecFixer._other_library_note(app_id, prefix)
                    )

                # Create safety backup of user.reg if one does not already exist. It is never
                # written again, so it gets its name only when it is complete.
                bak_path = user_reg.with_suffix(".reg.furokuya_bak")
                if not bak_path.exists():
                    atomic_write_bytes(bak_path, original, mode=stat.S_IMODE(user_reg.stat().st_mode))

                # Atomic replace through a unique, fsynced temp file (keeps the file's mode)
                atomic_write_text(user_reg, updated, errors="surrogateescape")
            return True, (
                f"Successfully applied video playback and Media Foundation fixes to Proton prefix (App #{app_id})."
                + CodecFixer._other_library_note(app_id, prefix)
            )

        except (InstallLockCancelled, InstallLockTimeout):
            raise
        except Exception as e:
            logger.error(f"Failed to apply video fixes to prefix {prefix}: {e}")
            return False, f"Failed to apply fixes: {e}"
