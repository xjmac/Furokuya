"""Developer, release, length and synopsis come from VNDB when the page of a game is opened."""

import json
import threading
import time
from unittest.mock import MagicMock

import customtkinter as ctk
import pytest
import requests

from tests._window import APP_ID, make_game, only_dialog, open_window, pump
from furokuya import steam_guard
from furokuya.controller_manager import ACTION_DOWN
from furokuya.gui import dialogs
from furokuya.gui.views import game_detail_view
from furokuya.ipc_service import FurokuyaService
from furokuya.vndb_details import plain_text, read_details, usual_engine
from furokuya.vndb_scanner import VNDBScanner

DAY = 86400
NOVEL = {
    "id": "v1", "developers": [{"id": "p1", "name": "Sample Studio"}, {"id": "p2", "name": "Second Studio"}],
    "released": "2020-01-31", "length": 3, "length_minutes": 750, "description": "A town. [spoiler]It burns.[/spoiler]",
}
DETAILS = {
    "developer": "Sample Studio, Second Studio", "released": "2020-01-31", "length_str": "About 12 hours",
    "description": "A town.",
}


@pytest.fixture(autouse=True)
def vndb_details():
    """The real ones, unlike in the other tests."""


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr("furokuya.vndb_scanner.time.sleep", lambda _seconds: None)


def record(vn_id="v1", age=0.0, **values):
    return {"is_vn": True, "vn_id": vn_id, "vn_title": "Sample VN", "has_18plus_en_patch": True, "patch_releases": [],
            "cached_at": time.time() - age, **values}


def answers(scanner, novel=NOVEL, **options):
    """VNDB answers with this novel (None: it has none with that id)."""
    response = MagicMock(status_code=200)
    response.json.return_value = {"results": [novel] if novel else [], "more": False}
    scanner._session = MagicMock()
    scanner._session.post = MagicMock(return_value=response, **options)
    return scanner._session.post


@pytest.fixture
def make(tmp_path):
    def _make(cache=None, bundled=None):
        (tmp_path / "bundled.json").write_text(json.dumps(bundled or {}))
        if cache is not None:
            (tmp_path / "cache.json").write_text(json.dumps({"_schema_version": VNDBScanner.SCHEMA_VERSION, **cache}))
        scanner = VNDBScanner(tmp_path / "cache.json", tmp_path / "bundled.json")
        answers(scanner)
        return scanner
    return _make


def without_time(details):
    return {key: value for key, value in details.items() if key not in ("details_at", "usual_engine")}


# ------------------------------------------------------------ VNDB's markup


@pytest.mark.parametrize("markup, text", [
    ("[b]Bold[/b], [i]slanted[/i], [u]u[/u] and [s]s[/s]", "Bold, slanted, u and s"),
    ("See [url=https://example.com/a]this page[/url].", "See this page."),
    ("Before [spoiler]the end[/spoiler] after", "Before after"),
    ("[SPOILER]a[Spoiler]b[/spoiler]c[/SPOILER]d", "d"),
    ("Open [spoiler]to the end", "Open"),
    ("[spoiler][url=/v2]x[/url][raw][/spoiler][/raw]y[/spoiler]z", "z"),
    ("[raw][b]kept[/b][/raw] [code][spoiler]too[/code]", "[b]kept[/b] [spoiler]too"),
    ("[Sample] [url] [b=1] a[1]", "[Sample] [url] [b=1] a[1]"),
    ("stray [/spoiler]end[/b]", "stray end"),
    ("One.  \r\n\r\n\r\n\r\n  Two.", "One.\n\nTwo."),
    ("[quote]Said[/quote]", "Said"),
    ("", ""),
])
def test_plain_text(markup, text):
    assert plain_text(markup) == text


@pytest.mark.parametrize("novel, expected", [
    (NOVEL, DETAILS),
    ({}, {}),
    ({"developers": [], "released": "TBA", "length": None, "length_minutes": None, "description": None}, {}),
    ({"developers": [{"name": 7}, None, {"name": " "}], "released": 2020, "length": "x", "length_minutes": True, "description": 5}, {}),
    ({"released": "2020", "length": 2}, {"released": "2020", "length_str": "Short (2 to 10 hours)"}),
    ({"length_minutes": 40}, {"length_str": "About 40 minutes"}),
    ({"length_minutes": 65}, {"length_str": "About 1 hour"}),
    ({"length": 9}, {}),
])
def test_only_what_vndb_knows_is_there(novel, expected):
    assert read_details(novel) == expected


# ------------------------------------------------------------ asking and storing


def test_the_answer_is_stored_in_the_records_of_that_novel(make):
    scanner = make({APP_ID: record(), "900002": record("v2")}, {"900003": record()})
    assert without_time(scanner.load_details("v1")) == DETAILS
    asked, about_releases = scanner._session.post.call_args_list
    assert about_releases.args == ("https://api.vndb.org/kana/release",)
    assert about_releases.kwargs["json"]["filters"][1] == ["vn", "=", ["id", "=", "v1"]]
    assert asked.args == ("https://api.vndb.org/kana/vn",) and asked.kwargs["json"]["filters"] == ["id", "=", "v1"]
    assert asked.kwargs["timeout"] and "Sample" not in json.dumps(asked.kwargs["json"])

    again = make()  # from the disk
    for app_id in (APP_ID, "900003"):
        assert {**again.cache[app_id], **DETAILS} == again.cache[app_id]
        assert again.cache[app_id]["vn_title"] == "Sample VN"
    assert "developer" not in again.cache["900002"]
    assert without_time(again.load_details("v1")) == DETAILS
    again._session.post.assert_not_called()


@pytest.mark.parametrize("age, asks", [(6 * DAY, False), (8 * DAY, True), (-DAY, True)])
def test_old_details_are_asked_for_again(make, age, asks):
    scanner = make({APP_ID: record(developer="Old", length_str="Old", usual_engine="", details_at=time.time() - age)})
    answers(scanner, {**NOVEL, "length": None, "length_minutes": None})
    assert scanner.details_outdated("v1") is asks
    details = scanner.load_details("v1")
    assert scanner._session.post.called is asks
    assert details["developer"] == (DETAILS["developer"] if asks else "Old")
    assert ("length_str" in scanner.cache[APP_ID]) is not asks  # what VNDB no longer says goes


def test_a_novel_without_an_answer_is_not_asked_about_every_time(make):
    scanner = make({APP_ID: record()})
    post = answers(scanner, None)
    assert without_time(scanner.load_details("v1")) == {} and without_time(scanner.load_details("v1")) == {}
    assert post.call_count == 1


@pytest.mark.parametrize("engines, usual", [
    (["KiriKiri", None, "KiriKiri"], "KiriKiri"), (["KiriKiri", "Unity"], ""), ([None], ""), ([5, " "], ""), ([], ""),
])
def test_the_engine_all_releases_share(engines, usual):
    assert usual_engine([{"engine": engine} for engine in engines]) == usual


@pytest.mark.parametrize("before, kept", [({}, None), ({"usual_engine": "KiriKiri"}, "KiriKiri")])
def test_without_an_answer_about_the_releases_the_page_asks_again(make, before, kept):
    scanner = make({APP_ID: record(developer="Old", details_at=time.time() - 9 * DAY, **before)})
    good = MagicMock(status_code=200, **{"json.return_value": {"results": [NOVEL]}})
    scanner._session.post.side_effect = [good, requests.exceptions.ConnectionError("unreachable")]
    assert scanner.load_details("v1")["developer"] == DETAILS["developer"]
    assert scanner.stored_details("v1").get("usual_engine") == kept
    assert scanner.details_outdated("v1") is (kept is None)


def test_details_of_an_older_version_are_asked_for_again(make):
    assert make({APP_ID: record(developer="Old", details_at=time.time())}).details_outdated("v1")


@pytest.mark.parametrize("vn_id", ["", "1", "v1 or 1", "r5", "v"])
def test_only_the_id_of_a_novel_is_asked_for(make, vn_id):
    scanner = make({APP_ID: record(vn_id)})
    assert scanner.load_details(vn_id) is None
    scanner._session.post.assert_not_called()


def test_offline_keeps_what_is_there_and_is_remembered(make):
    scanner = make({APP_ID: record(developer="Old", details_at=time.time() - 9 * DAY)})
    post = answers(scanner, side_effect=requests.exceptions.ConnectionError("unreachable"))
    assert scanner.load_details("v1") is None and scanner.is_offline()
    assert scanner.load_details("v1") is None and post.call_count == 1
    assert scanner.stored_details("v1")["developer"] == "Old"


@pytest.mark.parametrize("answer", [None, [], {}, {"results": None}, {"results": "x"}])
def test_a_strange_answer_changes_nothing(make, answer):
    scanner = make({APP_ID: record()})
    scanner._session.post.return_value.json.return_value = answer
    assert scanner.load_details("v1") is None and "details_at" not in scanner.cache[APP_ID]


def test_a_game_vndb_does_not_know_any_more_is_not_brought_back(make):
    scanner = make({APP_ID: {"is_vn": False, "cached_at": time.time()}}, {APP_ID: record()})
    scanner.load_details("v1")
    assert scanner.cache[APP_ID]["is_vn"] is False


# ------------------------------------------------------------ they last


def row(vn_id="v1"):
    return {"steam_appid": APP_ID, "steam_rel_id": "r1", "steam_rel_title": "Sample VN", "vn_id": vn_id,
            "vn_title": "New title", "c_rating": 750, "c_votecount": 100}


@pytest.mark.parametrize("vn_id, stays", [("v1", True), ("v2", False)])
def test_a_new_record_keeps_the_details_of_the_same_novel(make, vn_id, stays):
    scanner = make({APP_ID: record()})
    scanner.load_details("v1")
    scanner._session.get.return_value.json.return_value = {"rows": [row(vn_id)]}
    assert scanner.sync_vndb_snapshot(force=True)
    new = scanner.cache[APP_ID]
    assert new["vn_title"] == "New title" and new["vn_id"] == vn_id
    assert ({**new, **DETAILS} == new) is stays and ("details_at" in new) is stays


@pytest.mark.parametrize("other_age", [0.0, -5.0, 5.0], ids=["same", "newer", "older"])
def test_a_save_of_another_process_keeps_the_details(make, other_age):
    ours = make({APP_ID: record(age=100)})
    other = make()
    other.cache[APP_ID] = {**other.cache[APP_ID], "cached_at": other.cache[APP_ID]["cached_at"] - other_age, "rating": 3.0}
    ours.load_details("v1")
    assert other._save_cache()
    assert {**make().cache[APP_ID], **DETAILS} == make().cache[APP_ID]


def test_another_process_that_knows_another_novel_does_not_get_them(make):
    ours = make({APP_ID: record(age=100)})
    other = make()
    other.cache[APP_ID] = record("v2")
    ours.load_details("v1")
    assert other._save_cache()
    assert make().cache[APP_ID]["vn_id"] == "v2" and "developer" not in make().cache[APP_ID]


def test_stored_details_of_the_wrong_kind_are_left_out(make):
    scanner = make({APP_ID: record(developer=5, released=[], description={}, length_str=1, details_at="x")})
    assert scanner.stored_details("v1") == {} and scanner.details_outdated("v1")


# ------------------------------------------------------------ the daemon


def test_scan_games_has_them_and_asks_nothing(monkeypatch):
    game = {"name": "Sample VN", "path": "", "is_installed": False}
    service = FurokuyaService()
    service.steam_scanner = MagicMock()
    service.steam_scanner.get_installed_games.return_value = {APP_ID: game}
    service.steam_scanner.get_owned_games.return_value = {}
    service.vndb_scanner.bundled_db = {}
    service.vndb_scanner.cache[APP_ID] = record()
    service.vndb_scanner.cache["_last_snapshot_sync"] = time.time()
    monkeypatch.setattr(VNDBScanner, "load_details", lambda *_a: pytest.fail("asked"))
    found = service.scan_games()[APP_ID]
    assert found["developer"] is None and found["released"] is None
    service.vndb_scanner.cache[APP_ID].update(DETAILS)
    found = service.scan_games()[APP_ID]
    assert (found["developer"], found["released"]) == (DETAILS["developer"], DETAILS["released"])


# ------------------------------------------------------------ the page


@pytest.fixture
def app(temp_config_dir, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    with open_window() as window:
        window.vndb_scanner.bundled_db = {}
        window.vndb_scanner.cache[APP_ID] = record()
        window.go_on = threading.Event()
        window.go_on.set()
        response = MagicMock(status_code=200)
        response.json.return_value = {"results": [NOVEL]}

        def post(*_args, **_options):
            assert window.go_on.wait(10)
            return response

        window.vndb_scanner._session = MagicMock()
        window.vndb_scanner._session.post.side_effect = post
        window.asked = window.vndb_scanner._session.post
        yield window


def open_page(app, tmp_path, vn_info=None, app_id=APP_ID):
    game = make_game(tmp_path, app_id=app_id, vn_info=vn_info or app.vndb_scanner.cache[APP_ID])
    return app._open_game_page(app_id, game, game["status_info"])


def texts(widget):
    found = [str(widget.cget("text"))] if isinstance(widget, (ctk.CTkLabel, ctk.CTkButton, ctk.CTkSwitch)) else []
    for child in widget.winfo_children():
        found += texts(child)
    return found


def button(page, text):
    return next(button for button in page._action_buttons if button.cget("text") == text)


def test_the_page_opens_at_once_and_fills_in(app, tmp_path):
    app.go_on.clear()
    page = open_page(app, tmp_path)
    page._toggle_details()
    shown = texts(page)
    assert "App ID" in shown and not {"Developer", "Release", "Length", "Unknown", "Standard VN"} & set(shown)
    app.go_on.set()
    pump(app, page.details_asked.is_set)
    shown = texts(page)
    assert set(DETAILS.values()) - {"A town."} <= set(shown) and {"Developer", "Release", "Length"} <= set(shown)
    page._toggle_details()
    shown += texts(page)
    assert "A town." in shown and "Sample Studio, Second Studio, 2020. About 12 hours length." in shown
    assert "It burns." not in " ".join(shown)
    # Opened again it has them from the start.
    page = open_page(app, tmp_path)
    assert DETAILS["description"] in texts(page) and app.asked.call_count == 2  # the novel, and its releases


def test_another_page_is_left_alone(app, tmp_path):
    app.go_on.clear()
    first = open_page(app, tmp_path)
    second = open_page(app, tmp_path, vn_info={"vn_title": "Other"}, app_id="900002")
    app.go_on.set()
    pump(app, first.details_asked.is_set)
    assert app._game_page is second and DETAILS["description"] not in texts(second)
    assert app.vndb_scanner.cache[APP_ID]["developer"] == DETAILS["developer"]  # kept for the next time


def test_a_page_built_again_does_not_ask_twice(app, tmp_path):
    app.go_on.clear()
    open_page(app, tmp_path)
    app._remount_game_page()
    page = app._game_page
    app.go_on.set()
    pump(app, page.details_asked.is_set)
    assert DETAILS["description"] in texts(page) and app.asked.call_count == 2  # the novel, and its releases


def test_offline_shows_what_is_stored(app, tmp_path):
    app.vndb_scanner.cache[APP_ID].update(developer="Old Studio", description="Old text.", details_at=time.time() - 9 * DAY)
    app.asked.side_effect = requests.exceptions.ConnectionError("unreachable")
    page = open_page(app, tmp_path)
    page._toggle_details()
    pump(app, page.details_asked.is_set)
    assert "Old Studio" in texts(page) and "Unknown" not in texts(page)
    page._toggle_details()
    assert "Old text." in texts(page)


@pytest.mark.parametrize("geometry", ["1280x800", "800x520"])
@pytest.mark.parametrize("before", ["", "Old text. " * 100], ids=["none", "old"])
def test_a_synopsis_that_arrives_later_moves_no_focus(app, tmp_path, geometry, before):
    app.geometry(geometry)
    app.update()
    app.go_on.clear()
    app.asked.side_effect = None
    app.asked.return_value.status_code = 200
    app.asked.return_value.json.side_effect = lambda: app.go_on.wait(10) and {
        "results": [{**NOVEL, "description": "New text. " * 100}]
    }
    if before:
        app.vndb_scanner.cache[APP_ID].update(description=before, details_at=time.time() - 9 * DAY)
    page = open_page(app, tmp_path)
    for _ in range(3):
        app._handle_controller_action(ACTION_DOWN)
    focused = page._action_buttons[page._focused_btn_idx]
    others = [item for item in page._action_buttons if item._action_name != "synopsis"]
    app.go_on.set()
    pump(app, page.details_asked.is_set)
    assert page._action_buttons[page._focused_btn_idx] is focused
    assert [item for item in page._action_buttons if item._action_name != "synopsis"] == others
    assert any(text.startswith("New text.") for text in texts(page)) and not any("Old text." in text for text in texts(page))
    names = [item._action_name for item in page._action_buttons]
    # The order is that of a page that had the text from the start.
    app._remount_game_page()
    assert [item._action_name for item in app._game_page._action_buttons] == names


@pytest.mark.parametrize("before, after", [("", 100), ("Old text. " * 100, 3), ("Old text. ", 100)], ids=["new", "shorter", "longer"])
@pytest.mark.parametrize("geometry, scrolled", [("1280x800", False), ("1000x610", False), ("800x520", False), ("800x520", True)])
def test_a_synopsis_that_arrives_later_moves_no_button(app, tmp_path, geometry, before, after, scrolled):
    """A finger or the pointer may be on its way to one. Nobody used the pad, so no focus says where."""
    app.geometry(geometry)
    app.update()
    app.go_on.clear()
    app.asked.side_effect = None
    app.asked.return_value.status_code = 200
    app.asked.return_value.json.side_effect = lambda: app.go_on.wait(10) and {
        "results": [{**NOVEL, "description": "New text. " * after}]
    }
    if before:
        app.vndb_scanner.cache[APP_ID].update(description=before, details_at=time.time() - 9 * DAY)
    page = open_page(app, tmp_path)
    pump(app, page.storage_looked_up.is_set)
    settle(app)
    if scrolled:
        page._scroll._parent_canvas.yview_moveto(1.0)
        settle(app)

    def places():
        return {name: place for name, place in page._places().items() if name != "synopsis"}

    shown = places()
    app.go_on.set()
    pump(app, page.details_asked.is_set)
    settle(app)
    assert any(text.startswith("New text.") for text in texts(page))
    assert places() == shown


def settle(app):
    for _ in range(8):
        app.update()


def test_the_focus_on_the_full_synopsis_goes_to_the_new_button(app, tmp_path):
    app.vndb_scanner.cache[APP_ID].update(description="Old text. " * 100, details_at=time.time() - 9 * DAY)
    app.asked.side_effect = None
    app.asked.return_value.json.return_value = {"results": [{**NOVEL, "description": "New text. " * 100}]}
    app.asked.return_value.status_code = 200
    page = open_page(app, tmp_path)
    page._focused_btn_idx = page._action_buttons.index(button(page, game_detail_view.MORE))
    pump(app, page.details_asked.is_set)
    focused = page._action_buttons[page._focused_btn_idx]
    assert focused.cget("text") == game_detail_view.MORE and focused.winfo_exists() and focused.cget("border_width") == 3


def test_an_open_question_stays(app, tmp_path):
    app.go_on.clear()
    page = open_page(app, tmp_path)
    button(page, "Restore via Steam").invoke()
    app.go_on.set()
    pump(app, page.details_asked.is_set)
    assert only_dialog(app).title == "Restore via Steam" and page.confirming
    only_dialog(app).press("Cancel")
    assert dialogs.open_dialogs(app) == [] and DETAILS["description"] in texts(page)


def test_a_game_without_an_entry_asks_nothing(app, tmp_path):
    page = open_page(app, tmp_path, vn_info={"vn_title": "Sample VN"})
    assert not hasattr(page, "details_asked")
    app.asked.assert_not_called()
