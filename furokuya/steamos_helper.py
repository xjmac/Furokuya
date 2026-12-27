import logging
import os
import shutil
import subprocess
import time
from typing import Dict
from urllib.parse import urlparse

logger = logging.getLogger(__name__)


def _os_release_fields(text: str) -> Dict[str, str]:
    """KEY=value lines of an os-release file (lower-cased keys, unquoted values)."""
    fields: Dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _sep, value = line.partition("=")
        fields[key.strip().lower()] = value.strip().strip('"').strip("'").lower()
    return fields


class SteamOSHelper:
    """Helper utilities for SteamOS / Steam Deck Game Mode integration."""

    # Moves through a form can ask for the keyboard several times a second.
    OSK_DEBOUNCE_S = 0.5

    # True while a keyboard that Furokuya asked for may still be open. Only then
    # does ``hide_onscreen_keyboard`` close anything.
    _osk_requested = False
    _osk_last_call = 0.0

    @staticmethod
    def is_steam_deck(
        os_release_path: str = "/etc/os-release",
        dmi_product_path: str = "/sys/devices/virtual/dmi/id/product_name"
    ) -> bool:
        """True on Steam Deck hardware (Jupiter/Galileo) or SteamOS itself (ID=steamos)."""
        if os.environ.get("STEAM_DECK") in ("1", "true", "True") or os.environ.get("SteamDeck") == "1":
            return True

        # Check DMI Product Name (Steam Deck LCD: Jupiter, Steam Deck OLED: Galileo)
        if os.path.exists(dmi_product_path):
            try:
                with open(dmi_product_path, "r", encoding="utf-8") as f:
                    prod = f.read().strip().lower()
                    if prod in ("jupiter", "galileo"):
                        return True
            except Exception:
                pass

        # /etc/os-release: the distribution id, not any mention of "steamos"
        # (another distro can name SteamOS in its home URL or description).
        if os.path.exists(os_release_path):
            try:
                with open(os_release_path, "r", encoding="utf-8") as f:
                    fields = _os_release_fields(f.read())
                if fields.get("id") == "steamos" or fields.get("variant_id") == "steamdeck":
                    return True
            except Exception:
                pass

        return False

    @staticmethod
    def is_game_mode() -> bool:
        """Returns True if running inside Steam Game Mode (gamescope session)."""
        desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
        if desktop == "gamescope" or os.environ.get("SteamGamepadUI") == "1":
            return True
        return False

    @classmethod
    def _debounced(cls) -> bool:
        """True (and the call is dropped) when the last keyboard request was moments ago."""
        now = time.monotonic()
        if now - cls._osk_last_call < cls.OSK_DEBOUNCE_S:
            return True
        cls._osk_last_call = now
        return False

    @classmethod
    def show_onscreen_keyboard(cls, only_if_deck: bool = True) -> bool:
        """
        Triggers the SteamOS Game Mode On-Screen Keyboard (OSK).
        Non-blocking invocation via Steam URL protocol.
        If only_if_deck is True, skips invocation on non-Steam Deck desktop environments.
        Repeated requests within OSK_DEBOUNCE_S are dropped.
        """
        if only_if_deck and not (cls.is_steam_deck() or cls.is_game_mode()):
            logger.debug("Skipping OSK invocation on standard desktop environment.")
            return False
        if cls._debounced():
            return False

        try:
            if shutil.which("steam"):
                subprocess.Popen(
                    ["steam", "-ifrunning", "steam://open/keyboard"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL
                )
                cls._osk_requested = True
                logger.info("Triggered SteamOS On-Screen Keyboard via steam://open/keyboard")
                return True
            elif shutil.which("xdg-open"):
                subprocess.Popen(
                    ["xdg-open", "steam://open/keyboard"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL
                )
                cls._osk_requested = True
                logger.info("Triggered SteamOS On-Screen Keyboard via xdg-open")
                return True
        except Exception as e:
            logger.debug(f"Could not trigger SteamOS On-Screen Keyboard: {e}")
        return False

    @classmethod
    def hide_onscreen_keyboard(cls) -> bool:
        """Dismisses the keyboard, but only one Furokuya asked for (never off a Deck)."""
        if not cls._osk_requested:
            return False
        cls._osk_requested = False
        try:
            if shutil.which("steam"):
                subprocess.Popen(
                    ["steam", "-ifrunning", "steam://close/keyboard"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL
                )
                # A close right after an open must not be swallowed by the
                # debounce of the next open.
                cls._osk_last_call = 0.0
                return True
        except Exception as e:
            logger.debug(f"Could not dismiss SteamOS On-Screen Keyboard: {e}")
        return False

    @classmethod
    def open_url_in_steam(cls, url: str) -> bool:
        """Open a web page in Steam's overlay browser (``steam://openurl/<url>``).

        Only http and https addresses are passed on. Returns False when Steam
        could not be asked.
        """
        parsed = urlparse(url or "")
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return False
        target = f"steam://openurl/{url}"
        try:
            if shutil.which("steam"):
                command = ["steam", target]
            elif shutil.which("xdg-open"):
                command = ["xdg-open", target]
            else:
                return False
            subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        except Exception as e:
            logger.debug(f"Could not open {url} through Steam: {e}")
            return False
