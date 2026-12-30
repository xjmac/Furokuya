"""
GUI constants for Furokuya: display strings, window and picture sizes,
and the names some modules use for the theme's colours.
"""

from .theme import (
    COLOR_CANVAS,
    COLOR_ELEVATION_1,
    COLOR_PRIMARY,
    COLOR_TEXT_PRIMARY,
    GRID_CARD_BANNER_SIZE,
    POSTER_CARD_SIZE,
)

FILTER_ORDER = ["all", "ready", "patched", "missing", "backup", "hidden"]
FILTER_LABELS: dict[str, str] = {
    "all": "All",
    "ready": "Ready",
    "patched": "Patched",
    "missing": "Missing",
    "backup": "Backup",
    "hidden": "Hidden",  # only there while a game is hidden
}

HIDE = "Hide from library"
SHOW_AGAIN = "Show in library"

MARK = "mark"  # the button for both
MARK_PATCHED = "Mark as patched"
MARK_NOT_PATCHED = "Mark as not patched"

# The next step for a game, in the words of its button
APPLY = "Apply patch"
GET_PATCH = "Get the patch"
PLAY = "Play"
OPEN = "Open"  # its page

SORT_ORDER = ["A-Z", "Z-A", "Rating", "Ready first"]  # the first one until another is chosen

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
COLOR_TEXT_WHITE = COLOR_TEXT_PRIMARY

# Artwork Thumbnail Dimensions
THUMB_SIZE_CAPSULE = POSTER_CARD_SIZE

__all__ = [
    "FILTER_ORDER",
    "FILTER_LABELS",
    "HIDE",
    "SHOW_AGAIN",
    "MARK",
    "MARK_PATCHED",
    "MARK_NOT_PATCHED",
    "SORT_ORDER",
    "APPLY",
    "GET_PATCH",
    "PLAY",
    "OPEN",
    "DEFAULT_GEOMETRY",
    "STEAM_DECK_GEOMETRY",
    "COMPACT_GEOMETRY",
    "MIN_WIDTH_DEFAULT",
    "MIN_HEIGHT_DEFAULT",
    "MIN_WIDTH_COMPACT",
    "MIN_HEIGHT_COMPACT",
    "THUMB_SIZE_CAPSULE",
    "COLOR_BG_BLACK",
    "COLOR_PRIMARY",
    "COLOR_SURFACE_DARK",
    "COLOR_TEXT_WHITE",
    "GRID_CARD_BANNER_SIZE",
]
