"""The look of the window: colours, button styles and sizes.

Plum surfaces, light text, and one pink that marks what can be done now. No other
module of the window names a colour of its own.
"""

from typing import Any, Dict, Tuple

# Surfaces, from the back to the front
COLOR_HINT_BAR = "#1B1323"             # Row of button hints at the bottom
COLOR_CANVAS = "#241A2E"               # Behind the library
COLOR_ELEVATION_1 = "#2D213A"          # Panels, dialogs, toolbars
COLOR_BORDER_1 = "#3A2C48"             # Border of a panel
COLOR_ELEVATION_2 = "#3A2C48"          # Cards, buttons, fields
COLOR_BORDER_2 = "#4B3A5C"             # Border of a card
COLOR_ELEVATION_3 = "#4B3A5C"          # Under the pointer or the focus

# The focus ring: light on the surfaces above, violet on a light button, where white would not show
COLOR_BORDER_FOCUSED = "#FFFFFF"
COLOR_BORDER_FOCUSED_ON_LIGHT = "#8A3FD1"

# Buttons
COLOR_PRIMARY = "#FFA9C9"              # The main action
COLOR_PRIMARY_HOVER = "#FFC4DA"
COLOR_ON_PRIMARY = "#2B1230"
COLOR_ON_PRIMARY_DISABLED = "#74425F"
COLOR_SELECTED = "#F6EFFA"             # The chosen one of several, such as a filter
COLOR_SELECTED_HOVER = "#FFFFFF"
COLOR_ON_SELECTED = "#241A2E"
COLOR_TRACK = "#75618A"                # A switch that is off, and the chosen tab where all tabs share a text colour
COLOR_PROGRESS_TRACK = "#FFDCE9"       # What is left to do, on the pink strip
COLOR_DANGER = "#B8324F"
COLOR_DANGER_HOVER = "#9C2841"

# Status strips: (strip, text on it)
STRIP_READY = (COLOR_PRIMARY, COLOR_ON_PRIMARY)
STRIP_PATCHED = ("#EDE4F5", "#241A2E")
STRIP_MISSING = ("#58466B", "#FFFFFF")
STRIP_OTHER = ("#31243E", "#D3C5DE")
STRIP_FAILED = ("#FF9A8F", "#2B1230")   # a patch that did not work
STRIP_NOTICE = ("#FFD58A", "#2B1230")  # across the window: something needs attention

# Text
COLOR_TEXT_PRIMARY = "#F6EFFA"
COLOR_TEXT_SECONDARY = "#D3C5DE"
COLOR_TEXT_MUTED = "#B9A9C7"
COLOR_TEXT_DISABLED = "#A594B4"

# Messages
COLOR_SUCCESS = "#9CE5C3"
COLOR_WARNING = "#FFD58A"
COLOR_ERROR = "#FFA3A3"

# Button styles, for CTkButton(**PRIMARY_BUTTON) and button.configure(**PRIMARY_BUTTON)
PRIMARY_BUTTON: Dict[str, Any] = {
    "fg_color": COLOR_PRIMARY,
    "hover_color": COLOR_PRIMARY_HOVER,
    "text_color": COLOR_ON_PRIMARY,
    "text_color_disabled": COLOR_ON_PRIMARY_DISABLED,
}
PLAIN_BUTTON: Dict[str, Any] = {
    "fg_color": COLOR_ELEVATION_2,
    "hover_color": COLOR_ELEVATION_3,
    "text_color": COLOR_TEXT_PRIMARY,
    "text_color_disabled": COLOR_TEXT_DISABLED,
}
SELECTED_BUTTON: Dict[str, Any] = {
    "fg_color": COLOR_SELECTED,
    "hover_color": COLOR_SELECTED_HOVER,
    "text_color": COLOR_ON_SELECTED,
    "text_color_disabled": COLOR_ON_PRIMARY_DISABLED,
}
STRIP_PROBLEM = (COLOR_DANGER, COLOR_BORDER_FOCUSED)
DANGER_BUTTON: Dict[str, Any] = {
    "fg_color": COLOR_DANGER,
    "hover_color": COLOR_DANGER_HOVER,
    "text_color": COLOR_BORDER_FOCUSED,
    "text_color_disabled": COLOR_TEXT_SECONDARY,
}

# On a pink or yellow strip
STRIP_BUTTON: Dict[str, Any] = {
    "fg_color": COLOR_ON_PRIMARY,
    "hover_color": "#4A2352",
    "text_color": COLOR_BORDER_FOCUSED,
    "text_color_disabled": COLOR_TEXT_DISABLED,
}

_LIGHT = (COLOR_PRIMARY, COLOR_SELECTED, STRIP_PATCHED[0], STRIP_FAILED[0], STRIP_NOTICE[0])


def ink_of(strip: Tuple[str, str]) -> str:
    """The colour of a status strip that shows as text on a dark ground."""
    return next((color for color in strip if color in _LIGHT), strip[1])


def mixed(color: str, other: str, share: float) -> str:
    """``color`` with this share of ``other`` in it, from 0 to 1."""
    pairs = ((int(color[at : at + 2], 16), int(other[at : at + 2], 16)) for at in (1, 3, 5))
    return "#" + "".join(f"{round(one + (two - one) * share):02X}" for one, two in pairs)


def outline_button(ground: str, ink: str) -> Dict[str, Any]:
    """A button that is only a line, on a strip of the colour ``ground``."""
    return {
        "fg_color": ground,
        "hover_color": mixed(ground, ink, 0.12),
        "border_width": 2,
        "border_color": ink,
        "text_color": ink,
        "text_color_disabled": mixed(ink, ground, 0.4),
    }


def focus_color(widget: Any) -> str:
    """The colour of the focus ring that shows on ``widget`` as it is painted now."""
    return COLOR_BORDER_FOCUSED_ON_LIGHT if widget.cget("fg_color") in _LIGHT else COLOR_BORDER_FOCUSED


# Dimensions & Responsive Layout
POSTER_CARD_SIZE: Tuple[int, int] = (180, 270)      # 2:3 Visual Novel Portrait Poster
GRID_CARD_BANNER_SIZE: Tuple[int, int] = (180, 270) # 2:3 Portrait Capsule Poster
MIN_TOUCH_TARGET: int = 44                          # Handheld touch target minimum height
