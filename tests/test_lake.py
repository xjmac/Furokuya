"""The lake behind the pages without a picture of their own, and the closed shop during an update."""

import tkinter

import customtkinter as ctk
import pytest
from PIL import Image

from tests._window import add_page, open_window, pump
from furokuya import update_window
from furokuya.gui import lake, opening
from furokuya.gui.scroll_focus import FittedScrollFrame
from furokuya.gui.theme import COLOR_CANVAS, COLOR_ELEVATION_1, COLOR_ELEVATION_2


@pytest.fixture
def app(temp_config_dir):
    with open_window() as window:
        yield window


def settled(app, page):
    app.update()
    pump(app, lambda: page.lake._job is None)
    app.update()


def below(widget):
    for child in widget.children.values():
        yield child
        yield from below(child)


def flat(page):
    """The canvases and labels in sight that still have the plain colour, by the kind of their widget."""
    keep = [str(page.strip), str(getattr(page, "bar", "-"))]
    found = []
    for widget in below(page._frame):
        if any(str(widget).startswith(name) for name in keep) or not widget.winfo_viewable():
            continue
        if type(widget) is tkinter.Label and str(widget.cget("bg")) in (COLOR_CANVAS, COLOR_ELEVATION_1):
            covered = any(isinstance(one, lake._Words) and one._label is widget for one in widget.master.children.values())
            if not covered and str(widget.cget("text")):
                found.append(widget)
        elif isinstance(widget, ctk.CTkFrame) and str(widget._canvas) not in page.lake._parts:
            found.append(widget)
        elif isinstance(widget, FittedScrollFrame) and "lake" not in widget.children:
            found.append(widget)
    return found


def shown_on(page, canvas):
    return page.lake._colors[str(canvas)]


@pytest.mark.parametrize("section", ["patches", "games", "library", "backups", "artwork", "steam", "luna", "updates", "advanced"])
def test_every_section_of_the_settings_shows_the_lake(app, section):
    app._open_settings(section)
    page = app._settings_page
    settled(app, page)
    assert flat(page) == []


def test_other_sections_and_back_keep_it(app):
    app._open_settings("patches")
    page = app._settings_page
    for section in ("backups", "library", "patches"):
        page.open_section(section)
        settled(app, page)
        assert flat(page) == []
    assert [item.name for item in page.column][:3] == ["Patches", "Game folders", "Library"]
    rows = [row for row in page._left.winfo_children() if row.winfo_class() == "Frame"]
    assert [row.name for row in sorted(rows, key=lambda row: row.winfo_y())] == [item.name for item in page.column]


def test_the_page_that_adds_a_game_shows_it(app, tmp_path):
    (tmp_path / "game.exe").write_bytes(b"MZ")
    page = add_page(app, tmp_path / "game.exe")
    settled(app, page)
    assert flat(page) == []


def test_a_box_without_a_tick_has_its_border(app, tmp_path):
    (tmp_path / "game.exe").write_bytes(b"MZ")
    page = add_page(app, tmp_path / "game.exe")
    settled(app, page)
    box = page._no_patch_row._box._canvas
    assert box.find_withtag("ring")
    page.tick_no_patch()
    assert not box.find_withtag("ring")


def test_every_part_shows_what_is_behind_it_also_after_scrolling(app):
    app._open_settings("library")
    app.geometry("1000x420")
    page = app._settings_page
    pump(app, lambda: page._built[1] < 500)
    settled(app, page)
    for to in (0.0, 0.3, 1.0):
        page.list._parent_canvas.yview_moveto(to)
        app.update()
        for canvas, item, _scrolls in page.lake._parts.values():
            top = canvas.winfo_rooty() - app.winfo_rooty()
            if canvas.winfo_viewable() and 0 <= top < 400:
                # CustomTkinter 5.2.0 moves items with its own coords, but does not say where they are.
                assert tkinter.Canvas.coords(canvas, item) == [app.winfo_rootx() - canvas.winfo_rootx(), -top]


def test_a_tap_on_a_text_reaches_its_row_and_a_row_under_the_pointer_has_its_own_colour(app):
    app._open_settings("patches")
    page = app._settings_page
    settled(app, page)
    row = page.column[2].widget
    words = next(one for one in below(row) if isinstance(one, lake._Words) and one._label.cget("text") == "Library")
    words.event_generate("<ButtonPress-1>", x=2, y=2)
    words.event_generate("<ButtonRelease-1>", x=2, y=2)
    app.update()
    assert app._settings_page.section == "library"
    settled(app, page)
    row = page.column[1].widget
    assert shown_on(page, row.surface._canvas) == COLOR_CANVAS
    row.surface.configure(fg_color=COLOR_ELEVATION_2)
    assert row.surface._canvas.itemcget("inner_parts", "state") == "normal"
    assert row.surface._canvas.itemcget("inner_parts", "fill") == COLOR_ELEVATION_2


def test_another_text_is_shown(app):
    app._open_settings("artwork")
    page = app._settings_page
    page.key_problem = "It is too short."
    page._show_key_problem()
    settled(app, page)
    words = next(one for one in below(page.lbl_problem) if isinstance(one, lake._Words))
    assert "too short" in " ".join(words.itemcget(item, "text") for item in words.find_withtag("drawn"))


def test_without_the_picture_the_pages_work_as_before(app, monkeypatch, tmp_path):
    monkeypatch.setattr(lake, "PICTURE", tmp_path / "none.jpg")
    lake.pictures.cache_clear()
    app._open_settings("patches")
    settled(app, app._settings_page)
    assert app._settings_page.lake._parts == {}


def test_closing_a_page_forgets_its_parts(app, tmp_path):
    (tmp_path / "game.exe").write_bytes(b"MZ")
    page = add_page(app, tmp_path / "game.exe")
    settled(app, page)
    assert page.lake._parts
    page.close()
    app.update()
    assert page.lake._parts == {} and page.lake._known == {}


@pytest.mark.parametrize("size", [(1280, 800), (1000, 610), (1920, 1080)])
def test_the_bar_of_the_update_is_inside_the_picture(size):
    picture, (left, top, width) = opening.closed_picture(size, "9.9.9")
    assert picture.size == size
    assert 0 < left < left + width < size[0] and 0 < top < size[1] - 6


@pytest.mark.parametrize("broken", [False, True])
def test_the_window_of_the_update_shows_the_picture_or_its_own_words(app, tmp_path, monkeypatch, broken):
    file = tmp_path / "update.png"
    if broken:
        file.write_bytes(b"no picture")
    else:
        Image.new("RGB", (300, 200), "#123456").save(file)
    labels = []
    make = tkinter.Label
    monkeypatch.setattr(tkinter, "Label", lambda *args, **look: labels.append(look) or make(*args, **look))
    monkeypatch.setattr(tkinter.Misc, "mainloop", lambda *_args: None)  # it waits for every window, also for the one of ``app``
    update_window.show_until(lambda: True, "9.9.9", "300x200+0+0", str(file), [10, 180, 100])
    assert ["image" in look for look in labels] == ([False, False] if broken else [True])


def test_no_canvas_is_as_high_as_a_long_list(app, tmp_path):
    """Tk makes a pixmap of the size of a canvas to paint it, and the X server ends the program when that is too large."""
    page = add_page(app, tmp_path / "game.exe")
    for _ in range(60):
        ctk.CTkFrame(page.list, height=600, width=200).pack(anchor="w", pady=2)
    page._stretch()
    settled(app, page)
    view, under = page.list._parent_canvas, page.list.children["lake"]
    assert page.list.winfo_height() > 32767
    for to in (0.0, 0.5, 1.0):
        view.yview_moveto(to)
        settled(app, page)
        assert (under.winfo_rooty(), under.winfo_height()) == (view.winfo_rooty(), view.winfo_height())
        assert all(one.canvas.winfo_height() <= app.winfo_height() for one in page.lake._parts.values())
