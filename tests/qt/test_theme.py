"""The theme object carries the same colours as the old window."""

import re
from pathlib import Path

import furokuya.gui.theme as old
import furokuya.qt.theme as new
from furokuya.qt.theme import Theme

_COLOURS = (
    "COLOR_HINT_BAR", "COLOR_CANVAS", "COLOR_ELEVATION_1", "COLOR_BORDER_1",
    "COLOR_ELEVATION_2", "COLOR_BORDER_2", "COLOR_ELEVATION_3",
    "COLOR_BORDER_FOCUSED", "COLOR_BORDER_FOCUSED_ON_LIGHT",
    "COLOR_PRIMARY", "COLOR_PRIMARY_HOVER", "COLOR_ON_PRIMARY", "COLOR_ON_PRIMARY_DISABLED",
    "COLOR_SELECTED", "COLOR_SELECTED_HOVER", "COLOR_ON_SELECTED",
    "COLOR_TRACK", "COLOR_PROGRESS_TRACK", "COLOR_DANGER", "COLOR_DANGER_HOVER",
    "COLOR_TEXT_PRIMARY", "COLOR_TEXT_SECONDARY", "COLOR_TEXT_MUTED", "COLOR_TEXT_DISABLED",
    "COLOR_SUCCESS", "COLOR_WARNING", "COLOR_ERROR",
)


def test_colours_match_the_old_theme():
    for name in _COLOURS:
        assert getattr(new, name) == getattr(old, name), name


def test_strips_and_buttons_match():
    for name in ("STRIP_READY", "STRIP_PATCHED", "STRIP_MISSING", "STRIP_OTHER", "STRIP_FAILED", "STRIP_NOTICE", "STRIP_PROBLEM"):
        assert getattr(new, name) == getattr(old, name), name
    for name in ("PRIMARY_BUTTON", "PLAIN_BUTTON", "SELECTED_BUTTON", "DANGER_BUTTON", "STRIP_BUTTON"):
        assert getattr(new, name) == getattr(old, name), name
    assert new.outline_button("#FFA9C9", "#2B1230") == old.outline_button("#FFA9C9", "#2B1230")
    assert new.mixed("#000000", "#FFFFFF", 0.5) == old.mixed("#000000", "#FFFFFF", 0.5)
    assert new.ink_of(new.STRIP_READY) == old.ink_of(old.STRIP_READY)
    assert new.focus_color(new.COLOR_PRIMARY) == old.COLOR_BORDER_FOCUSED_ON_LIGHT
    assert new.focus_color(new.COLOR_CANVAS) == old.COLOR_BORDER_FOCUSED
    assert new.MIN_TOUCH_TARGET == 44
    assert new.POSTER_CARD_SIZE == (180, 270)


def test_theme_object_exposes_the_colours():
    theme = Theme("Zen Kaku Gothic New", title="Furokuya - Steam Deck & Linux Native")
    assert theme.hintBar == new.COLOR_HINT_BAR
    assert theme.canvas == new.COLOR_CANVAS
    assert theme.primary == new.COLOR_PRIMARY
    assert theme.buttonGround("primary", "normal", "", "") == new.COLOR_PRIMARY
    assert theme.buttonInk("primary", True, "", "") == new.COLOR_ON_PRIMARY
    assert theme.buttonGround("danger", "normal", "", "") == new.COLOR_DANGER
    assert theme.stripNotice.ground == new.STRIP_NOTICE[0]
    assert theme.stripNotice.ink == new.STRIP_NOTICE[1]
    assert theme.buttonBorderWidth("outline", "#FFA9C9", "#2B1230") == 2
    assert theme.buttonBorder("outline", "#FFA9C9", "#2B1230") == "#2B1230"
    assert theme.buttonGround("primary", "hover", "", "") == new.COLOR_PRIMARY_HOVER
    assert theme.buttonGround("primary", "pressed", "", "") == new.COLOR_PRIMARY_HOVER
    assert theme.buttonInk("primary", False, "", "") == new.COLOR_ON_PRIMARY_DISABLED
    assert theme.isLight(new.COLOR_PRIMARY) is True
    assert theme.isLight(new.COLOR_CANVAS) is False
    assert theme.focusFor(new.COLOR_SELECTED) == new.COLOR_BORDER_FOCUSED_ON_LIGHT
    assert theme.minTouch == 44
    assert theme.fontBody == 16


def _contrast(one: str, other: str) -> float:
    def light(color):
        parts = [int(color[index : index + 2], 16) / 255 for index in (1, 3, 5)]
        red, green, blue = (part / 12.92 if part <= 0.03928 else ((part + 0.055) / 1.055) ** 2.4 for part in parts)
        return 0.2126 * red + 0.7152 * green + 0.0722 * blue

    high, low = sorted((light(one), light(other)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_every_text_can_be_read():
    surfaces = (new.COLOR_HINT_BAR, new.COLOR_CANVAS, new.COLOR_ELEVATION_1, new.COLOR_ELEVATION_2)
    texts = (new.COLOR_TEXT_PRIMARY, new.COLOR_TEXT_SECONDARY, new.COLOR_TEXT_MUTED, new.COLOR_SUCCESS,
             new.COLOR_WARNING, new.COLOR_ERROR, new.COLOR_PRIMARY)
    assert min(_contrast(text, surface) for text in texts for surface in surfaces) >= 4.5
    strips = (new.STRIP_READY, new.STRIP_PATCHED, new.STRIP_MISSING, new.STRIP_OTHER, new.STRIP_FAILED, new.STRIP_NOTICE)
    assert min(_contrast(*strip) for strip in strips) >= 4.5
    for style in (new.PRIMARY_BUTTON, new.PLAIN_BUTTON, new.SELECTED_BUTTON, new.DANGER_BUTTON):
        assert min(_contrast(style["text_color"], style[ground]) for ground in ("fg_color", "hover_color")) >= 4.5
        assert _contrast(style["text_color_disabled"], style["fg_color"]) >= 3
        assert _contrast(new.focus_color(style["fg_color"]), style["fg_color"]) >= 3


def test_only_the_theme_names_colours():
    named = re.compile(r"#[0-9a-fA-F]{6,8}\b|#[0-9a-fA-F]{3}\b")
    found = {}
    for path in Path(new.__file__).parent.rglob("*"):
        if path.suffix in (".py", ".qml") and path.name != "theme.py":
            colours = named.findall(path.read_text(encoding="utf-8"))
            if colours:
                found[path.name] = colours
    assert found == {}
