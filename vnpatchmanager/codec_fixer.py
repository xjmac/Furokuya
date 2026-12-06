import logging
import shutil
from pathlib import Path
from typing import Optional

from .install_lock import install_lock
from .safe_write import atomic_write_text
from .steam_scanner import SteamScanner

logger = logging.getLogger(__name__)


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
        """Locates the Steam Proton compatdata prefix for a given AppID."""
        steam_root = SteamScanner.get_steam_root()
        if not steam_root:
            return None

        # Check standard Steam compatdata paths across library folders
        candidates = [
            steam_root / "steamapps" / "compatdata" / str(app_id) / "pfx",
            Path.home() / ".local/share/Steam/steamapps/compatdata" / str(app_id) / "pfx"
        ]

        # Also search custom steam library folders from libraryfolders.vdf
        vdf_path = steam_root / "steamapps" / "libraryfolders.vdf"
        if vdf_path.exists():
            try:
                import vdf
                with open(vdf_path, "r", encoding="utf-8") as f:
                    data = vdf.load(f)
                    folders = data.get("libraryfolders", {})
                    for folder in folders.values():
                        if isinstance(folder, dict) and "path" in folder:
                            candidates.append(Path(folder["path"]) / "steamapps" / "compatdata" / str(app_id) / "pfx")
            except Exception as e:
                logger.debug(f"Error reading libraryfolders.vdf in CodecFixer: {e}")

        for pfx in candidates:
            if pfx.exists() and (pfx / "user.reg").exists():
                return pfx

        return None

    @staticmethod
    def _is_section_header(line: str, name: str) -> bool:
        """True for ``[name]`` with an optional Wine timestamp after it."""
        text = line.strip()
        header = f"[{name}]"
        if not text.startswith(header):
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

    @staticmethod
    def _merged_registry(content: str) -> str:
        """Return user.reg text with the DLL overrides set; unchanged if already set."""
        wanted = CodecFixer.DLL_OVERRIDES
        name = CodecFixer.SECTION_NAME
        lines = content.splitlines(keepends=True)
        start = next((i for i, ln in enumerate(lines) if CodecFixer._is_section_header(ln, name)), None)
        if start is None:
            base = content
            if base and not base.endswith("\n"):
                base += "\n"
            block = "".join(f'"{dll}"="{mode}"\n' for dll, mode in wanted.items())
            return f"{base}\n[{name}]\n{block}"

        end = len(lines)
        for i in range(start + 1, len(lines)):
            if lines[i].startswith("["):
                end = i
                break
        seen: set[str] = set()
        body: list[str] = []
        for line in lines[start + 1:end]:
            stripped = line.strip()
            matched = next((d for d in wanted if stripped.startswith(f'"{d}"=')), None)
            if matched is None:
                body.append(line)
                continue
            seen.add(matched)
            correct = f'"{matched}"="{wanted[matched]}"'
            body.append(line if stripped == correct else correct + "\n")
        # Keep blank separator lines after the new entries, not before them.
        tail: list[str] = []
        while body and not body[-1].strip():
            tail.insert(0, body.pop())
        if body and not body[-1].endswith("\n"):
            body[-1] += "\n"
        for dll, mode in wanted.items():
            if dll not in seen:
                body.append(f'"{dll}"="{mode}"\n')
        return "".join(lines[:start + 1] + body + tail + lines[end:])

    @staticmethod
    def apply_video_fixes(app_id: str) -> tuple[bool, str]:
        """
        Configures Media Foundation and DirectShow DLL overrides inside the game's Proton user.reg.
        Returns: (success: bool, message: str)
        """
        prefix = CodecFixer.find_game_prefix(app_id)
        if not prefix:
            return False, f"Proton prefix not found for App #{app_id}. Launch the game once through Steam first to generate its prefix."

        user_reg = prefix / "user.reg"
        if not user_reg.exists():
            return False, f"user.reg not found in {prefix}"

        try:
            # Lock the prefix itself, not just the game install.
            with install_lock(prefix):
                if CodecFixer.prefix_in_use(prefix):
                    return False, (
                        f"The game's Wine server is still running (App #{app_id}). "
                        "Close the game, wait a few seconds, then try again."
                    )
                content = user_reg.read_text(encoding="utf-8", errors="ignore")
                updated = CodecFixer._merged_registry(content)
                if updated == content:
                    return True, f"No change needed: the video overrides are already set (App #{app_id})."

                # Create safety backup of user.reg if one does not already exist
                bak_path = user_reg.with_suffix(".reg.vnpm_bak")
                if not bak_path.exists():
                    shutil.copy2(user_reg, bak_path)

                # Atomic replace through a unique, fsynced temp file (keeps the file's mode)
                atomic_write_text(user_reg, updated)
            return True, f"Successfully applied video playback and Media Foundation fixes to Proton prefix (App #{app_id})."

        except Exception as e:
            logger.error(f"Failed to apply video fixes to prefix {prefix}: {e}")
            return False, f"Failed to apply fixes: {e}"
