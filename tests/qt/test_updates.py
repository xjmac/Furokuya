"""Updating Furokuya and the list from VNDB: what Settings and the yellow lines say, and how the window makes way."""

import threading
import time
from datetime import datetime, timedelta
from unittest.mock import MagicMock

import pytest
import requests

from furokuya import steam_guard, updater
from furokuya.config_manager import ConfigManager
from furokuya.controller_manager import ACTION_DOWN, ACTION_RIGHT, ACTION_SELECT
from furokuya.qt import dialogs, jobs, opening, updates
from furokuya.updater import Release, Result, UpdateCancelled, UpdateError
from tests.qt.helpers import click, find, wait_until
from tests.qt.test_settings_page import card, names, opened, press, said

DAY = 86400
RELEASE = Release("v0.9.0", "a" * 40, "Fixes <b>one thing</b>.\nAnd another.", "https://example.org/release")
FAILS = requests.exceptions.HTTPError("400: no such column")


class FakeInstallation:
    """Prepares when it is told to."""

    def __init__(self, release):
        self.release, self.may_end = release, threading.Event()
        self.cancelled, self.error, self.handed = False, None, None
        self.stop = MagicMock()

    def prepare(self, on_step):
        on_step("Preparing the new version")
        assert self.may_end.wait(30)
        if self.cancelled:
            raise UpdateCancelled("x")
        if self.error:
            raise self.error

    def cancel(self):
        self.cancelled = True
        self.may_end.set()

    def hand_over(self, geometry, start_again, paint=None):
        self.handed, self.geometry, self.paint = start_again, geometry, paint
        return lambda: None


@pytest.fixture
def app(real_vndb_list, empty, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    monkeypatch.setattr(updater, "newer_release", lambda: RELEASE)
    monkeypatch.setattr(updater, "Installation", FakeInstallation)
    host = empty.host
    monkeypatch.setattr(host, "refresh_data", MagicMock())
    host.updates.possible = True
    host.vndb_scanner.cache = {}
    host._input.app_focused = True
    host._pad_in_hand = True
    host.shown = empty
    return host


def look(app, **kwargs):
    app.updates.look(**kwargs)
    wait_until(lambda: not app.updates._looking)


def page(app):
    return opened(app, "updates")


def focus_notice(app):
    """Right at the end of the header leads to the yellow line."""
    app._input.screen.zone = "NOTICE"
    app._input._load()


# ------------------------------------------------------------ looking for a release


def test_the_notice_leads_to_the_page_and_is_shown_once_for_a_version(app):
    look(app, asked=False)
    strip = find(app.shown, "noticeUpdate")
    wait_until(lambda: strip.isVisible())
    assert strip.property("lead") == "Furokuya 0.9.0 is here." and strip.property("action") == "Show update"
    assert strip.property("rest") == "You can update without leaving the app."
    focus_notice(app)
    press(app, ACTION_SELECT)
    assert app._settings_page.section == "updates" and not app.update_banner.is_shown
    assert ConfigManager().config["update_seen"] == "0.9.0" and "<b>one thing</b>" in said(app._settings_page)
    assert names(app._settings_page) == ["Update and restart", "Open on GitHub", "Look for updates at the start"]
    app._settings_page.go_back()
    assert app._input.screen.zone == "NOTICE" or app.pages.zone == "LIBRARY"
    look(app, asked=False)
    assert not app.update_banner.is_shown


def test_the_notice_can_be_clicked_and_the_pad_does_not_stay_on_a_line_that_is_gone(app):
    look(app, asked=False)
    focus_notice(app)
    app.update_banner.hide()
    assert app._input.screen.zone == "LIBRARY"
    look(app, asked=False)
    button = find(app.shown, "updateAction")
    wait_until(lambda: button.isVisible() and button.height() >= 44)
    click(button)
    assert app._settings_page.section == "updates"


def test_with_the_page_open_there_is_no_line(app):
    page(app)
    look(app, asked=False)
    assert not app.update_banner.is_shown and ConfigManager().config["update_seen"] == "0.9.0"


def test_a_failed_look_is_only_told_when_somebody_asked(app, monkeypatch):
    monkeypatch.setattr(updater, "newer_release", MagicMock(side_effect=UpdateError("GitHub is away.")))
    shown = page(app)
    look(app, asked=False)
    assert "GitHub is away." not in said(shown)
    press(app, ACTION_SELECT)  # Look for an update
    assert card(shown)["end"] == "Looking…"
    wait_until(lambda: not app.updates._looking)
    assert "GitHub is away." in said(shown)
    monkeypatch.setattr(updater, "newer_release", MagicMock(side_effect=RuntimeError("bug")))
    look(app)
    assert "furokuya.log" in said(shown)
    monkeypatch.setattr(updater, "newer_release", lambda: None)
    look(app)
    assert card(shown)["end"] == "Up to date" and "furokuya.log" not in said(shown)


def test_it_asks_one_question_at_a_time(app, monkeypatch):
    may_end = threading.Event()
    asked = MagicMock(side_effect=lambda: may_end.wait(30) and None)
    monkeypatch.setattr(updater, "newer_release", asked)
    app.updates.look(asked=False)
    app.updates.look()
    may_end.set()
    wait_until(lambda: not app.updates._looking)
    assert asked.call_count == 1


def test_the_look_at_the_start_can_be_turned_off_with_the_pad(app, monkeypatch):
    later = []
    monkeypatch.setattr(app, "after", lambda delay, _call: later.append(delay))
    app.updates.start()
    assert later == [300, 3000]
    shown = page(app)
    press(app, ACTION_DOWN)
    assert shown.focused().name == "Look for updates at the start"
    press(app, ACTION_SELECT)
    assert ConfigManager().config["check_for_updates"] is False
    later.clear()
    app.updates.start()
    assert later == [300]
    app.updates.possible = False
    later.clear()
    app.updates.start()
    shown.refresh("updates")
    assert later == [] and "not made by the installer" in said(shown) and names(shown) == []


# ------------------------------------------------------------ doing it


def start(app):
    look(app)
    page(app)
    press(app, ACTION_SELECT)  # Update and restart
    wait_until(lambda: app.updates.step == "Preparing the new version")
    return app.updates._installation


def test_an_update_closes_the_window_and_leaves_the_rest_to_what_comes_after(app, tmp_path):
    window = app.shown.window
    size = window.width(), window.height()
    installation = start(app)
    assert card(app._settings_page)["name"] == "Preparing the new version" and jobs.busy(app)
    assert names(app._settings_page) == ["Cancel"]
    dialog = dialogs.notify(app, "Read this", "first")
    app._settings_page.typed("key", "abc")
    installation.may_end.set()
    asked = []
    app.after(500, lambda: asked.append(1))
    wait_until(lambda: asked)
    assert not app.closed and installation.handed is None and jobs.busy(app)  # so nothing else can start
    dialog.close()
    wait_until(lambda: app.closed)
    assert installation.handed is True and app.after_closing is not None
    assert installation.geometry.startswith(f"{size[0]}x{size[1]}+")
    assert ConfigManager().config["steamgriddb_api_key"] == "abc"
    left, top, wide = installation.paint(tmp_path / "update.png")
    assert (tmp_path / "update.png").stat().st_size > 0 and 0 < left < left + wide < size[0] and 0 < top < size[1]


def test_a_window_that_was_asked_to_close_does_not_come_back(app):
    installation = start(app)
    app._close_requested = True
    installation.may_end.set()
    wait_until(lambda: app.closed)
    assert installation.handed is False


def test_cancelling_leads_back_to_the_offer(app):
    start(app)
    press(app, ACTION_SELECT)  # Cancel
    wait_until(lambda: not jobs.busy(app))
    assert not app.updates.installing and "Furokuya 0.9.0 is here" in said(app._settings_page) and "cancelled" in app.notice
    assert app.after_closing is None and not app.closed


def test_it_can_still_be_cancelled_while_a_dialog_holds_it_up(app):
    installation = start(app)
    dialog = dialogs.notify(app, "Read this", "first")
    installation.may_end.set()
    asked = []
    app.after(300, lambda: asked.append(1))
    wait_until(lambda: asked)
    app.updates.cancel()
    dialog.close()
    wait_until(lambda: not jobs.busy(app))
    assert not app.closed and installation.handed is None and installation.stop.called and "cancelled" in app.notice


@pytest.mark.parametrize("away", [False, True])
def test_a_failed_update_says_why_and_can_be_tried_again(app, away):
    installation = start(app)
    if away:
        app._settings_page.go_back()
    installation.error = UpdateError("The disk is full.")
    installation.may_end.set()
    wait_until(lambda: not jobs.busy(app))
    if away:
        assert "The disk is full." in app.dialogs.top().body
    else:
        assert "The disk is full." in said(app._settings_page) and not dialogs.open_dialogs(app)
        assert names(app._settings_page)[0] == "Update and restart"
    assert not app.updates.installing


def test_a_handover_that_fails_keeps_the_window(app):
    installation = start(app)
    installation.hand_over = MagicMock(side_effect=UpdateError("It has ended."))
    installation.may_end.set()
    wait_until(lambda: not jobs.busy(app))
    assert not app.closed and "It has ended." in said(app._settings_page) and installation.stop.called


def test_nothing_is_updated_while_a_game_is_changed(app):
    look(app)
    page(app)
    app._mutation_in_flight = True
    press(app, ACTION_SELECT)
    app._mutation_in_flight = False
    assert not app.updates.installing and "still running" in app.notice


@pytest.mark.parametrize("result, told", [
    (Result("0.9.0", False, "The disk is full."), "was not installed. The disk is full."),
    (Result("0.9.0", True, "No icon."), "Not everything worked"),
])
def test_the_next_window_says_what_did_not_work(app, monkeypatch, result, told):
    monkeypatch.setattr(updater, "take_result", lambda: result)
    app.updates._tell_result()
    assert told in app.dialogs.top().body and "update.log" in app.dialogs.top().body


def test_the_next_window_says_that_it_worked(app, monkeypatch):
    monkeypatch.setattr(updater, "take_result", lambda: Result("0.9.0", True, ""))
    app.updates._tell_result()
    assert app.notice == "Furokuya 0.9.0 is installed." and app._pending_success_message[0] == app.notice


@pytest.mark.parametrize("size", [(1280, 800), (1000, 610), (1920, 1080)])
def test_the_bar_of_the_update_is_inside_the_picture(size):
    picture, (left, top, width) = opening.closed_picture(size, "9.9.9")
    assert picture.size == size
    assert 0 < left < left + width < size[0] and 0 < top < size[1] - 6


def test_the_window_that_stands_in_has_the_dots_of_the_screen(app, monkeypatch):
    window = MagicMock()
    window.width.return_value, window.height.return_value = 1000, 610
    window.x.return_value, window.y.return_value, window.devicePixelRatio.return_value = -8, 20, 1.5
    monkeypatch.setattr(app, "_window", window)
    assert updates._place_of(app) == ((1500, 915), "1500x915+-12+30")


# ------------------------------------------------------------ the list of visual novels


def answer(scanner, rows):
    """What the list on GitHub is next: rows, or an error."""
    scanner._session = MagicMock()
    if isinstance(rows, Exception):
        scanner._session.get.side_effect = rows
    else:
        scanner._session.get.return_value.json.return_value = {"rows": rows}


def failing(app, days):
    app.vndb_scanner.cache["_sync_failing_since"] = time.time() - days * DAY
    app.vndb_list.scanned()


def test_update_now_fetches_the_list_and_reads_the_library_again(app):
    shown = opened(app, "advanced")
    assert "Came with Furokuya, from" in said(shown)
    answer(app.vndb_scanner, FAILS)
    press(app, ACTION_SELECT)
    assert card(shown)["end"] == "Updating…"
    wait_until(lambda: not app.vndb_list._updating)
    assert "could not be updated" in said(shown) and not app.refresh_data.called
    answer(app.vndb_scanner, [{
        "steam_appid": "900001", "steam_rel_title": "Sample VN", "vn_id": "v1", "vn_title": "Sample VN", "olang": "ja",
    }])
    app.vndb_scanner._mark_offline()  # a failure a moment ago does not stop somebody who asks
    press(app, ACTION_SELECT)
    app.vndb_list.update()  # one at a time
    wait_until(lambda: not app.vndb_list._updating)
    assert "Updated today" in said(shown) and "could not be updated" not in said(shown)
    assert app.vndb_scanner._session.get.call_count == 1 and app.refresh_data.call_count == 1


def test_an_unexpected_error_is_told_too(app, monkeypatch):
    shown = opened(app, "advanced")
    monkeypatch.setattr(app.vndb_scanner, "sync_vndb_snapshot", MagicMock(side_effect=RuntimeError("bug")))
    app.vndb_list.update()
    wait_until(lambda: not app.vndb_list._updating)
    assert "furokuya.log" in said(shown)


def test_the_warning_comes_after_two_weeks_and_goes_once_it_was_followed(app):
    failing(app, 13)
    assert not app.vndb_banner.is_shown
    failing(app, 15)
    strip = find(app.shown, "noticeVndb")
    wait_until(lambda: strip.isVisible())
    assert strip.property("lead") == "The list of visual novels is getting old."
    focus_notice(app)
    press(app, ACTION_SELECT)
    assert app._settings_page.section == "advanced" and not app.vndb_banner.is_shown
    assert "has not worked since" in said(app._settings_page)
    assert ConfigManager().config["vndb_warning_seen"] == app.vndb_scanner.failing_since()
    app._settings_page.go_back()
    app.vndb_list.scanned()
    assert not app.vndb_banner.is_shown
    failing(app, 14.5)  # it worked in between
    assert app.vndb_banner.is_shown
    app.vndb_scanner.cache["_last_snapshot_sync"] = time.time()
    app.vndb_list.scanned()
    assert not app.vndb_banner.is_shown


def test_an_old_list_offers_a_newer_furokuya(app):
    shown = opened(app, "advanced")
    failing(app, 20)
    assert not app.vndb_banner.is_shown and "has not worked since" in said(shown)
    press(app, ACTION_RIGHT, ACTION_SELECT)
    assert app._settings_page.section == "updates"


def test_both_lines_can_be_reached_from_top_to_bottom(app):
    look(app, asked=False)
    failing(app, 15)
    focus_notice(app)
    assert app._input.screen.focused().name == "update"
    press(app, ACTION_DOWN)
    assert app._input.screen.focused().name == "VNDB list"


@pytest.mark.parametrize("days, words", [(0, "today"), (1, "yesterday"), (3, "3 days ago"), (40, "on ")])
def test_the_age_goes_by_the_calendar(app, days, words):
    noon = datetime.now().replace(hour=0, minute=1) - timedelta(days=days)
    app.vndb_scanner.cache["_last_snapshot_sync"] = noon.timestamp()
    assert app.vndb_list.age().startswith(f"Updated {words}")


def test_without_any_list_it_says_so(app):
    app.vndb_scanner.bundled_db = {}
    assert app.vndb_list.age() == "There is no list yet" and app.vndb_list.warning() == ""


def test_a_copy_without_the_installer_says_so(app, monkeypatch):
    app.updates.possible = False
    planned = []
    monkeypatch.setattr(app, "after", lambda *args: planned.append(args))
    app.updates.start()
    assert planned == []
    assert "not made by the installer" in said(page(app))
