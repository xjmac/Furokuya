"""A page with a column: what its parts look like, and how it gives way to another page or a dialog."""

import pytest

from furokuya.controller_manager import ACTION_BACK, ACTION_DOWN, ACTION_NEXT_TAB, ACTION_SELECT
from furokuya.qt import dialogs, page_look
from furokuya.qt.column_page import ColumnPage, StripButton
from furokuya.qt.theme import STRIP_PATCHED
from tests.qt.helpers import click, find, resize, seek, wait_until


class _Page(ColumnPage):
    changes = "Change section"

    def __init__(self, app):
        super().__init__(app, "Sample page")
        self.section, self.on, self.pressed = 0, False, []
        self.open()

    def _build(self):
        self._show_strip(STRIP_PATCHED, "Sample page", ("One line.", "And another."), StripButton("done", "Done", self.go_back))
        self._fill_column([("grid", f"Section {number}", lambda number=number: self._go(number)) for number in range(12)], self.section)

    def _chosen(self):
        return self.section

    def _go(self, number):
        self.section = number
        self._build()
        self._draw()
        self._focus("items")

    def _draw(self):
        self._begin(f"Section {self.section}")
        self._put_text("A paragraph that is longer than one line of the page. " * 4, size=17)
        width = self.width
        rows = (
            ("row", 70, lambda: page_look.row("play", "Sample VN", width=width, size=18, above="Above", does="Change")),
            ("row", 70, lambda: page_look.row("play", "Sample VN", width=width, size=18, below="Below", ticked=self.on)),
            ("toggle", 80, lambda: page_look.toggle("A switch", self.on, width=width, size=18, below="What it does", symbol="eye")),
        )
        for index, (kind, height, draws) in enumerate(rows):
            key = self._put(kind, height, draws, key=f"row {index}")
            self.items.append(self._item(key))
        self._put("picture", page_look.picture_height(90), lambda: page_look.picture("cover.png", (60, 90), mark="Chosen", missing=True),
                  width=70)
        self._put_button("Save", lambda: self.pressed.append("save"), height=52, size=18, main=True)
        self._end()

    def _item(self, key):
        from furokuya.qt.column_page import Item

        return Item(key, key, lambda: self._press(key), "Press")

    def _press(self, key):
        self.on = not self.on
        self.pressed.append(key)
        self._redraw()

    def go_back(self):
        self.close()

    def _hints(self):
        return self._common_hints("Back")


@pytest.fixture
def page(empty):
    page = _Page(empty.host)
    page.shown = empty
    return page


@pytest.mark.parametrize("size", [(1280, 800), (1000, 610), (3840, 2160)])
def test_every_kind_of_part_is_drawn_and_pressed(page, size):
    resize(page.shown, *size)
    wait_until(lambda: seek(page.shown, "row 2") is not None)
    for key in ("row 0", "row 1", "row 2"):
        click(find(page.shown, key))
    wait_until(lambda: page.pressed == ["row 0", "row 1", "row 2"])
    assert page.on
    lower = [part.y + part.height for part in page.view.parts]
    assert all(part.y >= low for part, low in zip(page.view.parts[1:], lower))
    row = find(page.shown, "row 0")
    assert row.mapToScene(row.boundingRect().bottomRight()).x() <= size[0]


def test_the_column_moves_when_it_is_longer_than_the_window(page):
    resize(page.shown, 1000, 610)
    column = find(page.shown, "pageColumn")
    page._focus("column")
    for _ in range(11):
        page.on_action(ACTION_DOWN)
    assert page.focused().name == "Section 11"
    wait_until(lambda: column.property("contentY") >= column.property("contentHeight") - column.height() - 1)
    page.on_action(ACTION_SELECT)
    assert page.section == 11 and page.zone == "items"
    page.on_action(ACTION_NEXT_TAB)
    assert page.section == 0


def test_a_dialog_over_a_page_takes_the_presses_and_gives_them_back(page):
    host = page.app
    dialogs.notify(host, "Sample", "A message.")
    host.handleAction(ACTION_DOWN)
    assert page.focused().name == "row 0"
    host.handleAction(ACTION_SELECT)
    host.handleAction(ACTION_DOWN)
    assert page.focused().name == "row 1"
    host.handleAction(ACTION_BACK)
    assert not page.alive() and dialogs.open_overlays(host) == []


def test_a_page_with_the_cursor_of_the_search_below_takes_it(empty):
    host = empty.host
    host.shell.focusSearch()
    wait_until(lambda: seek(empty, "searchField") is not None and find(empty, "searchField").property("activeFocus"))
    _Page(host)
    wait_until(lambda: not find(empty, "searchField").property("activeFocus"))
