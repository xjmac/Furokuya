"""
GUI constants for Visual Novel Patch Manager: display strings, window and picture sizes,
and the names some modules use for the theme's colours.
"""

from .theme import (
    COLOR_BORDER_2,
    COLOR_CANVAS,
    COLOR_ELEVATION_1,
    COLOR_PRIMARY,
    COLOR_TEXT_PRIMARY,
    GRID_CARD_BANNER_SIZE,
    POSTER_CARD_SIZE,
)

# Display Modes
MODE_LOCAL_DISPLAY = "Local"
MODE_SMB_DISPLAY = "Network"

FILTER_ORDER = ["all", "ready", "patched", "missing", "backup"]
FILTER_LABELS: dict[str, str] = {
    "all": "All",
    "ready": "Ready",
    "patched": "Patched",
    "missing": "Missing",
    "backup": "Backup",
}
SORT_ORDER = ["Ready first", "A-Z", "Z-A", "Rating"]

# Window Dimensions & Geometry
DEFAULT_GEOMETRY = "1060x680"
STEAM_DECK_GEOMETRY = "1280x800+0+0"
COMPACT_GEOMETRY = "1000x610"

MIN_WIDTH_DEFAULT = 800
MIN_HEIGHT_DEFAULT = 520
MIN_WIDTH_COMPACT = 760
MIN_HEIGHT_COMPACT = 480

# Palette & Surface Colors
COLOR_BG_BLACK = COLOR_CANVAS
COLOR_SURFACE_DARK = COLOR_ELEVATION_1
COLOR_SURFACE_BORDER = COLOR_BORDER_2
COLOR_MODAL_CANVAS = COLOR_CANVAS
COLOR_TEXT_WHITE = COLOR_TEXT_PRIMARY

# Artwork Thumbnail Dimensions
THUMB_SIZE_CAPSULE = POSTER_CARD_SIZE
THUMB_SIZE_HERO = (240, 78)
THUMB_SIZE_LOGO = (200, 112)
THUMB_SIZE_ICON = (80, 80)
THUMB_SIZE_WIDE = (230, 108)

__all__ = [
    "MODE_LOCAL_DISPLAY",
    "MODE_SMB_DISPLAY",
    "FILTER_ORDER",
    "FILTER_LABELS",
    "SORT_ORDER",
    "DEFAULT_GEOMETRY",
    "STEAM_DECK_GEOMETRY",
    "COMPACT_GEOMETRY",
    "MIN_WIDTH_DEFAULT",
    "MIN_HEIGHT_DEFAULT",
    "MIN_WIDTH_COMPACT",
    "MIN_HEIGHT_COMPACT",
    "THUMB_SIZE_CAPSULE",
    "THUMB_SIZE_HERO",
    "THUMB_SIZE_LOGO",
    "THUMB_SIZE_ICON",
    "THUMB_SIZE_WIDE",
    "COLOR_BG_BLACK",
    "COLOR_MODAL_CANVAS",
    "COLOR_PRIMARY",
    "COLOR_SURFACE_BORDER",
    "COLOR_SURFACE_DARK",
    "COLOR_TEXT_WHITE",
    "GRID_CARD_BANNER_SIZE",
]
