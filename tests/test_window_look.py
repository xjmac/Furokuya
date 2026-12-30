"""The colours, the font and the shared pieces of the window."""

import logging
import os
import re
import subprocess
import sys
from pathlib import Path

import customtkinter as ctk
import pytest

from tests._isolation import has_display
from furokuya.controller_manager import XBOX
from furokuya.gui import look, theme
from furokuya.gui.parts import ButtonHints, StatusStrip

GUI = Path(theme.__file__).parent
SURFACES = (theme.COLOR_HINT_BAR, theme.COLOR_CANVAS, theme.COLOR_ELEVATION_1, theme.COLOR_ELEVATION_2)


@pytest.fixture
def window():
    look.set_defaults()  # first: Tk looks for font files when the first window opens
    root = ctk.CTk()
    yield root
    root.destroy()


def _contrast(one, other):
    def light(color):
        parts = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b = (part / 12.92 if part <= 0.03928 else ((part + 0.055) / 1.055) ** 2.4 for part in parts)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    high, low = sorted((light(one), light(other)), reverse=True)
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize(
    "text",
    [
        theme.COLOR_TEXT_PRIMARY,
        theme.COLOR_TEXT_SECONDARY,
        theme.COLOR_TEXT_MUTED,
        theme.COLOR_SUCCESS,
        theme.COLOR_WARNING,
        theme.COLOR_ERROR,
        theme.COLOR_PRIMARY,
    ],
)
def test_text_is_readable_on_every_surface(text, surface):
    assert _contrast(text, surface) >= 4.5


@pytest.mark.parametrize(
    "style", [theme.PRIMARY_BUTTON, theme.PLAIN_BUTTON, theme.SELECTED_BUTTON, theme.DANGER_BUTTON]
)
def test_the_text_of_a_button_is_readable_also_under_the_pointer(style):
    for button in (style["fg_color"], style["hover_color"]):
        assert _contrast(style["text_color"], button) >= 4.5
    assert _contrast(style["text_color_disabled"], style["fg_color"]) >= 3


@pytest.mark.parametrize(
    "strip", [theme.STRIP_READY, theme.STRIP_PATCHED, theme.STRIP_MISSING, theme.STRIP_OTHER]
)
def test_the_text_on_a_status_strip_is_readable(strip):
    assert _contrast(*strip) >= 4.5


@pytest.mark.parametrize(
    "style", [theme.PRIMARY_BUTTON, theme.PLAIN_BUTTON, theme.SELECTED_BUTTON, theme.DANGER_BUTTON]
)
def test_the_focus_ring_shows_on_every_button(window, style):
    button = ctk.CTkButton(window, **style)
    assert _contrast(theme.focus_color(button), style["fg_color"]) >= 3


def test_only_the_theme_names_colours():
    named = re.compile(r"""["']#[0-9a-fA-F]{3,8}["']|color=["'](?!transparent)\w+["']""")
    found = {
        str(path.relative_to(GUI)): named.findall(path.read_text(encoding="utf-8"))
        for path in GUI.rglob("*.py")
        if path.name != "theme.py"
    }
    assert {name: colours for name, colours in found.items() if colours} == {}


def test_the_font_files_are_put_with_the_fonts_of_the_user_once(tmp_path, monkeypatch):
    monkeypatch.setattr(ctk.FontManager, "linux_font_path", str(tmp_path / "fonts"))
    look.set_defaults()
    copies = sorted((tmp_path / "fonts").iterdir())
    assert [path.name for path in copies] == ["furokuya-ZenKakuGothicNew-Bold.ttf", "furokuya-ZenKakuGothicNew-Medium.ttf"]
    before = [path.stat().st_mtime_ns for path in copies]
    look.set_defaults()
    assert [path.stat().st_mtime_ns for path in copies] == before
    copies[0].write_bytes(b"cut off")
    look.set_defaults()
    assert copies[0].read_bytes() == (look.FONT_FOLDER / "ZenKakuGothicNew-Bold.ttf").read_bytes()


def test_a_font_folder_that_cannot_be_written_does_not_stop_the_window(tmp_path, monkeypatch, caplog):
    blocked = tmp_path / "fonts"
    blocked.write_text("not a folder", encoding="utf-8")
    monkeypatch.setattr(ctk.FontManager, "linux_font_path", str(blocked))
    with caplog.at_level(logging.WARNING):
        look.set_defaults()
    assert "Could not put the font" in caplog.text


@pytest.mark.parametrize("known, family", [(True, look.FONT_FAMILY), (False, "Roboto")])
def test_the_standard_font_stays_where_tk_does_not_know_the_new_one(window, monkeypatch, known, family):
    monkeypatch.setitem(ctk.ThemeManager.theme["CTkFont"], "family", "Roboto")
    monkeypatch.setattr(look.tkfont, "families", lambda _window: ("Roboto",) + ((look.FONT_FAMILY,) if known else ()))
    look.use_font(window)
    assert ctk.CTkFont(size=15).cget("family") == family


def _texts(widget):
    return [child.cget("text") for child in widget.winfo_children() if isinstance(child, ctk.CTkLabel)]


@pytest.mark.parametrize(
    "info, rating, texts, colours",
    [
        ({"has_local_patch": True}, None, ["Ready to patch"], theme.STRIP_READY),
        ({"is_patched": True, "has_clean_backup": True}, 8.1, ["Patched", "8.1", "Backup"], theme.STRIP_PATCHED),
        ({"has_vndb_18_patch": True}, 7.25, ["Patch missing", "7.2"], theme.STRIP_MISSING),
        ({"has_clean_backup": True}, None, ["Backup saved"], theme.STRIP_OTHER),
    ],
)
def test_the_strip_shows_the_status_the_backup_and_the_rating(window, info, rating, texts, colours):
    strip = StatusStrip(window, info, rating=rating)
    assert _texts(strip) == texts
    assert (strip.cget("fg_color"), strip.winfo_children()[-1].cget("text_color")) == colours


def test_the_button_hints_are_redrawn_only_when_they_change(window):
    hints = ButtonHints(window, lambda: XBOX)
    hints.show([("A", "Select"), ("B", "Back")])
    assert hints.cget("text") == "A  Select     B  Back"
    drawn = [child for child in hints.winfo_children() if isinstance(child, ctk.CTkLabel)]
    hints.show([("A", "Select"), ("B", "Back")])
    assert [child for child in hints.winfo_children() if isinstance(child, ctk.CTkLabel)] == drawn
    hints.show([("A", "Dismiss")])
    assert _texts(hints) == ["A", "Dismiss"]


_MEASURE = f"""
import customtkinter as ctk
from tkinter import font
from furokuya.gui import look
look.set_defaults()
window = ctk.CTk()
look.use_font(window)
print(font.Font(window, family={look.FONT_FAMILY!r}, size=-400).measure("Furokuya"))
window.destroy()
"""


@pytest.mark.skipif(not has_display(), reason="opens a window in a process of its own")
def test_text_keeps_its_size_on_a_desktop_that_makes_text_larger(tmp_path):
    """The layout does not grow with it, and customtkinter's round corners are letters of a font: both were cut off."""
    widths = []
    for dpi in (100, 125, 200):
        settings = tmp_path / f"{dpi}.resources"
        settings.write_text(f"Xft.dpi: {dpi}\n", encoding="utf-8")
        run = subprocess.run(
            [sys.executable, "-c", _MEASURE], env={**os.environ, "XENVIRONMENT": str(settings)}, cwd=Path(look.__file__).parents[2],
            capture_output=True, text=True, timeout=60, check=True,
        )
        widths.append(int(run.stdout))
    assert max(widths) - min(widths) <= 0.02 * min(widths)
