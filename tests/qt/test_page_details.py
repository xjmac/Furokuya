"""What VNDB says about a novel comes while its page is already open. It moves nothing and asks once."""

import threading
import time
from unittest.mock import MagicMock

import pytest
import requests
from PySide6.QtGui import QGuiApplication

from furokuya.qt import vndb_details as vndb_details_of_the_window
from furokuya.qt.game_page import LUNA_SWITCH
from furokuya.vndb_scanner import VNDBScanner
from tests.qt.helpers import answers, find, wait_until
from tests.qt.test_game_page import ONE, SHORTCUT, TWO, host, names, settle, show  # noqa: F401

DAY = 86400
NOVEL = {
    "id": "v900001", "developers": [{"id": "p1", "name": "Sample Studio"}, {"id": "p2", "name": "Second Studio"}],
    "released": "2020-01-31", "length": 3, "length_minutes": 750, "description": "A town. [spoiler]It burns.[/spoiler]",
}


@pytest.fixture(autouse=True)
def vndb_details():
    """The real ones, unlike in the other tests."""


@pytest.fixture
def asked(host, monkeypatch):  # noqa: F811
    """VNDB answers once ``go_on`` is set."""
    scanner = host.vndb_scanner
    monkeypatch.setattr("furokuya.vndb_scanner.time.sleep", lambda _seconds: None)
    for name in ("details_outdated", "stored_details"):
        monkeypatch.setattr(scanner, name, getattr(VNDBScanner, name).__get__(scanner))
    scanner.bundled_db = {}
    for app_id, title in ((ONE, "Sample Lantern"), (TWO, "Sample Birds")):
        vn_id = f"v{app_id}"
        scanner.cache[app_id] = {
            "is_vn": True, "vn_id": vn_id, "vn_title": title, "has_18plus_en_patch": True, "patch_releases": [],
            "cached_at": time.time(),
        }
        host._all_supported_games[app_id]["status_info"]["vn_info"] = {"vn_id": vn_id, "vn_title": title}
    response = MagicMock(status_code=200)
    response.json.return_value = {"results": [NOVEL]}
    post = MagicMock()
    post.go_on, post.response = threading.Event(), response
    post.go_on.set()

    def answer(*_args, **_options):
        assert post.go_on.wait(20)
        return response

    post.side_effect = answer
    scanner._session = MagicMock(post=post)
    yield post
    post.go_on.set()


def known(host, **values) -> None:  # noqa: F811
    """VNDB said this nine days ago."""
    host.vndb_scanner.cache[ONE].update(details_at=time.time() - 9 * DAY, **values)
    vndb_details_of_the_window.forget(host)


def details(page) -> dict:
    return {row["label"]: row["value"] for row in page.view.value("details")}


def story(page) -> str:
    return page.view.value("synopsis")


def test_the_page_opens_at_once_and_fills_in(host, asked):  # noqa: F811
    asked.go_on.clear()
    page = show(host)
    page._press("details")
    assert "App ID" in details(page) and not {"Developer", "Release", "Length"} & set(details(page))
    asked.go_on.set()
    wait_until(lambda: "Developer" in details(page))
    assert details(page)["Developer"] == "Sample Studio, Second Studio" and details(page)["Length"] == "About 12 hours"
    page._press("details")
    assert story(page) == "A town."
    assert page.view.value("facts") == "Sample Studio, Second Studio, 2020. About 12 hours length."
    page.back()
    assert story(show(host)) == "A town." and asked.call_count == 2  # the novel, and its releases


def test_another_page_is_left_alone(host, asked, monkeypatch):  # noqa: F811
    asked.go_on.clear()
    show(host)
    host.game_page.back()
    page = show(host, SHORTCUT, vn_info={"description": "Another story."})  # it asks nothing itself
    arrived = answers(host, monkeypatch)
    asked.go_on.set()
    wait_until(lambda: "details" in arrived)
    QGuiApplication.processEvents()
    assert host.vndb_scanner.cache[ONE]["developer"]  # kept for the next time
    assert host.game_page is page and story(page) == "Another story."


def test_what_is_stored_is_shown_without_an_answer(host, asked, monkeypatch):  # noqa: F811
    arrived = answers(host, monkeypatch)
    known(host, developer="Old Studio", description="Old text.")
    asked.side_effect = requests.exceptions.ConnectionError("unreachable")
    page = show(host)
    wait_until(lambda: "details" in arrived and host.vndb_scanner.is_offline())
    QGuiApplication.processEvents()
    assert story(page) == "Old text."
    page._press("details")
    assert details(page)["Developer"] == "Old Studio" and "Unknown" not in details(page).values()


@pytest.mark.parametrize("before", ["", "Old text. " * 100])
@pytest.mark.parametrize("size", [(1280, 800), (1000, 610)])
def test_a_text_that_comes_later_moves_neither_the_focus_nor_a_button(host, asked, before, size):  # noqa: F811
    asked.go_on.clear()
    asked.response.json.return_value = {"results": [{**NOVEL, "description": "New text. " * 100}]}
    if before:
        known(host, description=before)
    page = show(host)
    page.focus_index = page._names().index("details")

    def places():
        shown = (find(host.box, f"game {name}") for name in (*names(page), "details", LUNA_SWITCH))
        return [item.mapToScene(item.boundingRect().topLeft()).y() for item in shown]

    settle(find(host.box, "game details"))
    stood = places()
    asked.go_on.set()
    wait_until(lambda: story(page).startswith("New text."))
    settle(find(host.box, "game details"))
    assert page.focused_name() == "details" and places() == stood


def test_the_focus_on_the_button_of_the_text_stays(host, asked):  # noqa: F811
    asked.go_on.clear()
    asked.response.json.return_value = {"results": [{**NOVEL, "description": "New text. " * 300}]}
    known(host, description="Old text. " * 300)
    page = show(host)
    wait_until(lambda: "synopsis" in page._names())
    page.focus_index = page._names().index("synopsis")
    asked.go_on.set()
    wait_until(lambda: story(page).startswith("New text."))
    assert page.focused_name() == "synopsis"


def test_an_open_question_stays(host, asked, monkeypatch):  # noqa: F811
    asked.go_on.clear()
    page = show(host)
    page._press("Restore via Steam")
    arrived = answers(host, monkeypatch)
    asked.go_on.set()
    wait_until(lambda: "details" in arrived)
    QGuiApplication.processEvents()
    assert host.dialogs.top().title == "Restore via Steam"
    host.dialogs.top().press("Cancel")
    wait_until(lambda: story(page) == "A town.")
    assert host.dialogs.top() is None


def test_a_game_without_an_entry_asks_nothing(host, asked, monkeypatch):  # noqa: F811
    arrived = answers(host, monkeypatch)
    host._all_supported_games[SHORTCUT]["status_info"]["vn_info"] = {"vn_title": "Sample VN"}
    show(host, SHORTCUT)
    wait_until(lambda: {"engine and Proton", "luna", "hidden in Steam"} <= set(arrived))
    asked.assert_not_called()
