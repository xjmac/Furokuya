"""What was opened last lies on top, for the eye and for the mouse."""

import pytest
from PySide6.QtGui import QColor

from furokuya.qt import dialogs
from furokuya.qt.title_page import TitlePage
from furokuya.titles import Name

from tests.qt.helpers import click, find, wait_until

GAME = {
    "steam_app_id": "900001", "name": "Sample VN", "path": "/home/deck/Sample VN", "is_installed": True,
    "status_info": {"status_word": "Ready", "status_text": "Ready", "is_installed": True, "has_local_patch": True, "vn_info": {}},
}


def game(host):
    host.library.press_card("900001")
    return lambda: host._game_page is not None, "gameBack"


def settings(host):
    host._open_settings("library")
    return lambda: host._settings_page is not None, "strip done"


def page(host):
    opened = TitlePage(host, "Sample VN", [Name("Sample VN", "English")], lambda _title: None)
    return opened.alive, "strip cancel"


def dialog(host):
    opened = dialogs.confirm(host, "Sample question?", "Sample text", lambda _yes: None, yes_text="Sample yes", no_text="Sample no")
    return opened.alive, "dialogButton0"


@pytest.mark.parametrize("order", [
    (game, settings, page, dialog), (settings, dialog, page), (game, page, page), (game, dialog, page, dialog),
], ids=lambda order: " ".join(one.__name__ for one in order))
def test_the_last_one_is_on_top_for_the_eye_and_the_mouse(empty, order):
    host = empty.host
    host.config_manager.config["local_path"] = "/home/deck/patches"
    host.library.populate({"900001": GAME})
    wait_until(lambda: host.library._focused_app_id == "900001")

    def spots():
        picture = empty.window.grabWindow()
        return [QColor(picture.pixel(x, y)).name() for x in range(20, picture.width(), 90) for y in range(20, picture.height() - 60, 40)]

    there = []
    for show in order:
        before = spots()
        alive, button = show(host)
        wait_until(lambda before=before: sum(one != two for one, two in zip(before, spots())) > len(before) / 20)
        there.append((alive, button))
    for alive, button in reversed(there):
        assert alive()
        click(find(empty, button))
        wait_until(lambda alive=alive: not alive())
