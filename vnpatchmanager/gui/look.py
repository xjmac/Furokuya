"""Gives customtkinter VNPM's colours and font, for everything a widget does not say itself."""

import filecmp
import logging
import shutil
from pathlib import Path
from tkinter import font as tkfont
from typing import Any, Dict

import customtkinter as ctk

from .theme import (
    COLOR_BORDER_2,
    COLOR_CANVAS,
    COLOR_ELEVATION_1,
    COLOR_ELEVATION_2,
    COLOR_ELEVATION_3,
    COLOR_PRIMARY,
    COLOR_SELECTED_HOVER,
    COLOR_TEXT_DISABLED,
    COLOR_TEXT_MUTED,
    COLOR_TEXT_PRIMARY,
    COLOR_TRACK,
    PLAIN_BUTTON,
)

logger = logging.getLogger(__name__)

# Medium is the normal weight here: Regular is too thin to read on a small dark screen.
FONT_FAMILY = "Zen Kaku Gothic New"
FONT_FOLDER = Path(__file__).resolve().parent / "fonts"

_TEXT = {"text_color": COLOR_TEXT_PRIMARY, "text_color_disabled": COLOR_TEXT_DISABLED}
_SCROLL = {"button_color": COLOR_ELEVATION_3, "button_hover_color": COLOR_TEXT_DISABLED}

_DEFAULTS: Dict[str, Dict[str, Any]] = {
    "CTk": {"fg_color": COLOR_CANVAS},
    "CTkToplevel": {"fg_color": COLOR_CANVAS},
    "CTkFrame": {"fg_color": COLOR_ELEVATION_1, "top_fg_color": COLOR_ELEVATION_1, "border_color": COLOR_BORDER_2},
    "CTkButton": {**PLAIN_BUTTON, "border_color": COLOR_BORDER_2, "corner_radius": 4},
    "CTkLabel": {"text_color": COLOR_TEXT_PRIMARY},
    "CTkEntry": {
        "fg_color": COLOR_ELEVATION_2,
        "border_color": COLOR_BORDER_2,
        "text_color": COLOR_TEXT_PRIMARY,
        "placeholder_text_color": COLOR_TEXT_MUTED,
        "corner_radius": 4,
    },
    "CTkSwitch": {
        "fg_color": COLOR_TRACK,
        "progress_color": COLOR_PRIMARY,
        "button_color": COLOR_TEXT_PRIMARY,
        "button_hover_color": COLOR_SELECTED_HOVER,
        **_TEXT,
    },
    "CTkProgressBar": {"fg_color": COLOR_ELEVATION_2, "progress_color": COLOR_PRIMARY, "border_color": COLOR_BORDER_2},
    "CTkOptionMenu": {
        "fg_color": COLOR_ELEVATION_2,
        "button_color": COLOR_ELEVATION_2,
        "button_hover_color": COLOR_ELEVATION_3,
        "corner_radius": 8,
        **_TEXT,
    },
    "CTkScrollbar": _SCROLL,
    "CTkSegmentedButton": {
        "fg_color": COLOR_ELEVATION_2,
        "selected_color": COLOR_TRACK,
        "selected_hover_color": COLOR_TRACK,
        "unselected_color": COLOR_ELEVATION_2,
        "unselected_hover_color": COLOR_ELEVATION_3,
        **_TEXT,
    },
    "CTkTextbox": {
        "fg_color": COLOR_ELEVATION_2,
        "border_color": COLOR_BORDER_2,
        "text_color": COLOR_TEXT_PRIMARY,
        "scrollbar_button_color": COLOR_ELEVATION_3,
        "scrollbar_button_hover_color": COLOR_TEXT_DISABLED,
    },
    "CTkScrollableFrame": {"label_fg_color": COLOR_ELEVATION_2},
    "DropdownMenu": {
        "fg_color": COLOR_ELEVATION_2,
        "hover_color": COLOR_ELEVATION_3,
        "text_color": COLOR_TEXT_PRIMARY,
    },
}


def set_defaults() -> None:
    """Before the window is made: the colours, and the font files where Tk finds them."""
    for widget, values in _DEFAULTS.items():
        ctk.ThemeManager.theme.setdefault(widget, {}).update(values)
    _install_font_files()


def use_font(window: Any) -> None:
    """Before the first text is drawn. Where Tk does not know the font, customtkinter's own stays."""
    if FONT_FAMILY in tkfont.families(window):
        ctk.ThemeManager.theme["CTkFont"]["family"] = FONT_FAMILY
    else:
        logger.warning("The font %s was not found; the window uses the standard one", FONT_FAMILY)


def _install_font_files() -> None:
    """Tk has no way to load a font from a file, so they go to the user's fonts, as customtkinter's do."""
    folder = Path(ctk.FontManager.linux_font_path).expanduser()
    for source in sorted(FONT_FOLDER.glob("*.ttf")):
        target = folder / f"vnpm-{source.name}"  # the name uninstall.sh deletes
        try:
            if not target.is_file() or not filecmp.cmp(source, target):
                folder.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
        except OSError as exc:
            logger.warning("Could not put the font %s into %s: %s", source.name, folder, exc)
