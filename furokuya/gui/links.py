"""Opening web links, also in Game Mode.

On a desktop the default browser opens the address. In Game Mode (gamescope)
the default browser may not open, may open behind Furokuya, or may not exist, and
there is no terminal to show an error. So Furokuya asks Steam to open the address
in its overlay browser (``steam://openurl/<url>``) and also shows the address
and a QR code in the window, so it can be read or scanned on another device.
On a desktop without a browser Furokuya shows the same.
"""

from __future__ import annotations

import logging
import webbrowser
from typing import Any, List, Optional

import customtkinter as ctk
from PIL import Image

from .. import qr
from ..steamos_helper import SteamOSHelper
from . import dialogs

logger = logging.getLogger(__name__)

QR_PIXELS = 220
_QUIET_MODULES = 4


def qr_image(url: str, pixels: int = QR_PIXELS) -> Optional[Image.Image]:
    """Black-on-white QR picture for ``url``, or None when it is too long to encode."""
    try:
        matrix = qr.encode(url)
    except ValueError:
        return None
    size = len(matrix) + 2 * _QUIET_MODULES
    image = Image.new("L", (size, size), 255)
    pixel_data: List[int] = [255] * (size * size)
    for y, row in enumerate(matrix):
        for x, dark in enumerate(row):
            if dark:
                pixel_data[(y + _QUIET_MODULES) * size + x + _QUIET_MODULES] = 0
    image.putdata(pixel_data)
    scale = max(1, pixels // size)
    return image.resize((size * scale, size * scale), Image.Resampling.NEAREST)


def show_link_dialog(app: Any, url: str, *, host: Any = None) -> dialogs.ButtonDialog:
    """In-window dialog with the address and its QR code (pad: A or B closes it)."""
    dialog = dialogs.notify(
        app,
        "Open this link",
        url,
        host=host,
        button_text="Close",
    )
    image = qr_image(url)
    if image is not None:
        try:
            picture = ctk.CTkImage(light_image=image, dark_image=image, size=image.size)
            label = ctk.CTkLabel(dialog.content, text="", image=picture)
            label.image = picture  # keep a reference
            label.pack(anchor="w", pady=(10, 0))
            dialog.qr_label = label
        except Exception:
            logger.debug("Could not draw the QR code", exc_info=True)
    return dialog


def open_link(app: Any, url: str, *, host: Any = None) -> bool:
    """Open ``url``. In Game Mode: Steam's overlay browser plus the address and QR code.

    On a desktop where no browser could be opened, the address is shown as well.
    Returns True when a browser (or Steam) was asked to open it.
    """
    if SteamOSHelper.is_game_mode():
        opened = SteamOSHelper.open_url_in_steam(url)
        show_link_dialog(app, url, host=host)
        return opened
    try:
        opened = bool(webbrowser.open(url))
    except Exception as ex:
        logger.warning("Could not open %s: %s", url, ex)
        opened = False
    if not opened:
        show_link_dialog(app, url, host=host)
    return opened
