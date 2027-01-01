"""The look of the window: colours, button styles and sizes.

Plum surfaces, light text, and one pink that marks what can be done now. No other
module of the window names a colour of its own. QML reads the ``Theme`` object.
"""

from typing import Any, Dict, Optional, Tuple

from PySide6.QtCore import Property, QObject, Slot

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

# Button styles. QML reads the objects further down; the dicts stay for the same callers as before.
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

# Medium is the normal weight: Regular is too thin to read on a small dark screen.
FONT_FAMILY = "Zen Kaku Gothic New"
FONT_BODY = 16
FONT_BUTTON = 15
FONT_SMALL = 13
FOCUS_WIDTH = 2
CORNER_RADIUS = 4

# Dimensions
POSTER_CARD_SIZE: Tuple[int, int] = (180, 270)      # 2:3 Visual Novel Portrait Poster
GRID_CARD_BANNER_SIZE: Tuple[int, int] = (180, 270)  # 2:3 Portrait Capsule Poster
MIN_TOUCH_TARGET: int = 44                          # Handheld touch target minimum height


def ink_of(strip: Tuple[str, str]) -> str:
    """The colour of a status strip that shows as text on a dark ground."""
    return next((color for color in strip if color in _LIGHT), strip[1])


def mixed(color: str, other: str, share: float) -> str:
    """``color`` with this share of ``other`` in it, from 0 to 1."""
    pairs = ((int(color[at:at + 2], 16), int(other[at:at + 2], 16)) for at in (1, 3, 5))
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


def focus_color(ground: str) -> str:
    """The focus ring on a control whose ground is this colour."""
    return COLOR_BORDER_FOCUSED_ON_LIGHT if ground in _LIGHT else COLOR_BORDER_FOCUSED


class ButtonStyle(QObject):
    """One button dict, as properties QML can read."""

    def __init__(
        self,
        ground: str,
        hover: str,
        ink: str,
        ink_disabled: str,
        border_width: int = 0,
        border: str = "transparent",
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self._ground = ground
        self._hover = hover
        self._ink = ink
        self._ink_disabled = ink_disabled
        self._border_width = border_width
        self._border = border

    ground = Property(str, lambda self: self._ground, constant=True)
    hover = Property(str, lambda self: self._hover, constant=True)
    ink = Property(str, lambda self: self._ink, constant=True)
    border = Property(str, lambda self: self._border, constant=True)


def _style(spec: Dict[str, Any], parent: QObject) -> ButtonStyle:
    return ButtonStyle(
        spec["fg_color"],
        spec["hover_color"],
        spec["text_color"],
        spec["text_color_disabled"],
        int(spec.get("border_width", 0)),
        str(spec.get("border_color", "transparent")),
        parent,
    )


class ColorPair(QObject):
    def __init__(self, ground: str, ink: str, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._ground = ground
        self._ink = ink

    ground = Property(str, lambda self: self._ground, constant=True)
    ink = Property(str, lambda self: self._ink, constant=True)


class Theme(QObject):
    """Every colour, size and font the window draws with."""

    def __init__(self, family: str, *, title: str = "") -> None:
        super().__init__()
        self._family = family
        self._title = title
        self._primary_button = _style(PRIMARY_BUTTON, self)
        self._plain_button = _style(PLAIN_BUTTON, self)
        self._selected_button = _style(SELECTED_BUTTON, self)
        self._danger_button = _style(DANGER_BUTTON, self)
        self._strip_button = _style(STRIP_BUTTON, self)
        self._strip_ready = ColorPair(*STRIP_READY, self)
        self._strip_patched = ColorPair(*STRIP_PATCHED, self)
        self._strip_missing = ColorPair(*STRIP_MISSING, self)
        self._strip_other = ColorPair(*STRIP_OTHER, self)
        self._strip_notice = ColorPair(*STRIP_NOTICE, self)
        self._outlines: Dict[Tuple[str, str], ButtonStyle] = {}

    def _hint_bar(self) -> str:
        return COLOR_HINT_BAR

    def _canvas(self) -> str:
        return COLOR_CANVAS

    def _elevation1(self) -> str:
        return COLOR_ELEVATION_1

    def _elevation2(self) -> str:
        return COLOR_ELEVATION_2

    def _elevation3(self) -> str:
        return COLOR_ELEVATION_3

    def _focus(self) -> str:
        return COLOR_BORDER_FOCUSED

    def _focus_on_light(self) -> str:
        return COLOR_BORDER_FOCUSED_ON_LIGHT

    def _primary(self) -> str:
        return COLOR_PRIMARY

    def _on_primary(self) -> str:
        return COLOR_ON_PRIMARY

    def _selected(self) -> str:
        return COLOR_SELECTED

    def _on_selected(self) -> str:
        return COLOR_ON_SELECTED

    def _track(self) -> str:
        return COLOR_TRACK

    def _progress_track(self) -> str:
        return COLOR_PROGRESS_TRACK

    def _text_primary(self) -> str:
        return COLOR_TEXT_PRIMARY

    def _text_secondary(self) -> str:
        return COLOR_TEXT_SECONDARY

    def _text_muted(self) -> str:
        return COLOR_TEXT_MUTED

    def _text_disabled(self) -> str:
        return COLOR_TEXT_DISABLED

    hintBar = Property(str, _hint_bar, constant=True)
    canvas = Property(str, _canvas, constant=True)
    elevation1 = Property(str, _elevation1, constant=True)
    elevation2 = Property(str, _elevation2, constant=True)
    elevation3 = Property(str, _elevation3, constant=True)
    focus = Property(str, _focus, constant=True)
    focusOnLight = Property(str, _focus_on_light, constant=True)
    primary = Property(str, _primary, constant=True)
    onPrimary = Property(str, _on_primary, constant=True)
    selected = Property(str, _selected, constant=True)
    onSelected = Property(str, _on_selected, constant=True)
    track = Property(str, _track, constant=True)
    progressTrack = Property(str, _progress_track, constant=True)
    textPrimary = Property(str, _text_primary, constant=True)
    textSecondary = Property(str, _text_secondary, constant=True)
    textMuted = Property(str, _text_muted, constant=True)
    textDisabled = Property(str, _text_disabled, constant=True)

    stripReady = Property(QObject, lambda self: self._strip_ready, constant=True)
    stripPatched = Property(QObject, lambda self: self._strip_patched, constant=True)
    stripMissing = Property(QObject, lambda self: self._strip_missing, constant=True)
    stripOther = Property(QObject, lambda self: self._strip_other, constant=True)
    stripNotice = Property(QObject, lambda self: self._strip_notice, constant=True)

    fontFamily = Property(str, lambda self: self._family, constant=True)
    fontBody = Property(int, lambda self: FONT_BODY, constant=True)
    fontButton = Property(int, lambda self: FONT_BUTTON, constant=True)
    focusWidth = Property(int, lambda self: FOCUS_WIDTH, constant=True)
    radius = Property(int, lambda self: CORNER_RADIUS, constant=True)
    minTouch = Property(int, lambda self: MIN_TOUCH_TARGET, constant=True)
    windowTitle = Property(str, lambda self: self._title, constant=True)

    def _named_style(self, name: str, ground: str, ink: str) -> ButtonStyle:
        if name == "primary":
            return self._primary_button
        if name == "selected":
            return self._selected_button
        if name == "danger":
            return self._danger_button
        if name == "strip":
            return self._strip_button
        if name == "outline":
            return self.outline(ground, ink)
        return self._plain_button

    @Slot(str, str, str, str, result=str)
    def buttonGround(self, name: str, state: str, ground: str, ink: str) -> str:
        style = self._named_style(name, ground, ink)
        return style._hover if state in ("hover", "pressed") else style._ground

    @Slot(str, bool, str, str, result=str)
    def buttonInk(self, name: str, enabled: bool, ground: str, ink: str) -> str:
        style = self._named_style(name, ground, ink)
        return style._ink if enabled else style._ink_disabled

    @Slot(str, str, str, result=int)
    def buttonBorderWidth(self, name: str, ground: str, ink: str) -> int:
        return self._named_style(name, ground, ink)._border_width

    @Slot(str, str, str, result=str)
    def buttonBorder(self, name: str, ground: str, ink: str) -> str:
        return self._named_style(name, ground, ink)._border

    @Slot(str, result=bool)
    def isLight(self, color: str) -> bool:
        return color.upper() in {item.upper() for item in _LIGHT}

    @Slot(str, result=str)
    def focusFor(self, ground: str) -> str:
        return focus_color(ground)

    @Slot(str, str, result=QObject)
    def outline(self, ground: str, ink: str) -> ButtonStyle:
        key = (ground, ink)
        style = self._outlines.get(key)
        if style is None:
            style = _style(outline_button(ground, ink), self)
            self._outlines[key] = style
        return style
