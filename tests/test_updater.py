"""Which release counts as an update, and how the window leads to it."""

import json
import threading
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests

from furokuya import steam_guard, updater
from furokuya.config_manager import ConfigManager
from furokuya.controller_manager import ACTION_DOWN, ACTION_SELECT
from furokuya.gui import dialogs, jobs
from furokuya.gui import updates as gui_updates
from furokuya.updater import Release, Result, UpdateCancelled, UpdateError
from tests._window import body, footer, is_open, only_dialog, open_window, pump, texts

MINE, NEW = "a" * 40, "b" * 40
RELEASE = Release("v0.9.0", NEW, "First\n\n• one thing", "https://github.com/xjmac/Furokuya/releases/tag/v0.9.0")


class Answer:
    def __init__(self, data, status=200):
        self.data, self.status_code = data, status

    def json(self):
        if isinstance(self.data, Exception):
            raise self.data
        return self.data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


@pytest.fixture
def github(monkeypatch):
    """What GitHub answers, by the end of the address before the question mark."""
    answers = {
        "releases/latest": Answer({"tag_name": "v0.9.0", "body": "# First\r\n\r\n- **one** [thing](https://x.example)"}),
        "commits/v0.9.0": Answer({"sha": NEW}),
        f"compare/{MINE}...{NEW}": Answer({"status": "ahead"}),
    }

    def _get(url, **_kwargs):
        answer = answers[url.removeprefix(f"{updater.API}/").split("?")[0]]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(updater.requests, "get", _get)
    monkeypatch.setattr(updater, "get_version", lambda: "0.2.0+gaaaaaaa")
    monkeypatch.setattr(updater, "_installed_commit", lambda: MINE)
    return answers


def test_a_newer_release_is_found_with_readable_notes(github):
    assert updater.newer_release() == RELEASE


@pytest.mark.parametrize("order, newer", [("ahead", True), ("behind", False), ("identical", False), ("diverged", True)])
def test_the_order_of_the_commits_decides_and_else_the_numbers(github, order, newer):
    github[f"compare/{MINE}...{NEW}"] = Answer({"status": order})
    assert bool(updater.newer_release()) is newer


@pytest.mark.parametrize("version, newer", [("0.8.12", True), ("0.10.0+modified", False), ("0.9.0", False), ("0.9.0+g1234567", False)])
def test_without_a_known_commit_the_numbers_are_compared(github, monkeypatch, version, newer):
    monkeypatch.setattr(updater, "_installed_commit", lambda: "")
    monkeypatch.setattr(updater, "get_version", lambda: version)
    assert bool(updater.newer_release()) is newer


def test_a_commit_github_does_not_know_falls_back_to_the_numbers(github):
    github[f"compare/{MINE}...{NEW}"] = Answer({}, 404)
    assert updater.newer_release() == RELEASE


def test_no_release_yet_is_no_update(github):
    github["releases/latest"] = Answer({}, 404)
    assert updater.newer_release() is None


@pytest.mark.parametrize("address, answer, told", [
    ("releases/latest", requests.ConnectionError("no route"), "internet connection"),
    ("releases/latest", Answer({}, 403), "too many requests"),
    ("releases/latest", Answer({}, 500), "cannot use"),
    ("releases/latest", Answer(ValueError("no json")), "cannot use"),
    ("releases/latest", Answer([]), "cannot use"),
    ("releases/latest", Answer({"tag_name": "nightly"}), "nightly"),
    ("commits/v0.9.0", Answer({"sha": "x; rm"}), "cannot use"),
])
def test_what_went_wrong_is_said(github, address, answer, told):
    github[address] = answer
    with pytest.raises(UpdateError, match=told):
        updater.newer_release()


def test_long_notes_are_cut_at_a_line():
    notes = updater.plain_notes("<!-- hidden -->" + "- a line of text\n" * 400)
    assert notes.startswith("• a line") and notes.endswith("text\n…") and len(notes) <= 2502


def test_the_installed_commit_is_read_from_the_record(monkeypatch, tmp_path):
    monkeypatch.setattr(updater, "__file__", str(tmp_path / "updater.py"))
    assert updater._installed_commit() == ""
    for text, commit in ((json.dumps({"commit": MINE}), MINE), ("[]", ""), ('{"commit": "x"}', "")):
        (tmp_path / "build_info.json").write_text(text)
        assert updater._installed_commit() == commit


def test_only_an_installed_copy_can_be_updated(monkeypatch):
    assert not updater.can_update()  # the checkout these tests run from
    package = updater.install_dir() / "furokuya"
    monkeypatch.setattr(updater, "__file__", str(package / "updater.py"))
    assert not updater.can_update()
    launcher = updater.install_dir() / "bin" / "furokuya"
    launcher.parent.mkdir(parents=True)
    launcher.touch()
    assert updater.can_update()


def test_the_installer_gets_the_libraries_of_the_system(monkeypatch):
    monkeypatch.setenv("LD_PRELOAD", "overlay.so")
    monkeypatch.setenv("LD_LIBRARY_PATH", "/steam-runtime")
    monkeypatch.setenv("SYSTEM_LD_LIBRARY_PATH", "")
    monkeypatch.setenv("PYTHONPATH", f"{updater.install_dir()}:/else")
    env = updater.Installation(RELEASE)._env()
    assert "LD_PRELOAD" not in env and "LD_LIBRARY_PATH" not in env and env["PYTHONPATH"] == "/else"
    monkeypatch.setenv("SYSTEM_LD_LIBRARY_PATH", "/mine")
    assert updater.Installation(RELEASE)._env()["LD_LIBRARY_PATH"] == "/mine"


def _ended(version, code, log=""):
    folder = updater.install_dir()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / updater.RESULT_NAME).write_text(json.dumps({"version": version, "code": code}))
    (folder / updater.LOG_NAME).write_text(log)


def test_the_result_says_what_the_installer_said(monkeypatch):
    monkeypatch.setattr(updater, "get_version", lambda: "0.9.0")
    assert updater.take_result() is None
    _ended("0.9.0", 1, "⚠️  installed, but:\n  • The desktop icon could not be written.\n")
    assert updater.take_result() == Result("0.9.0", True, "The desktop icon could not be written.")
    _ended("0.9.1", 1, "❌ Error: It broke. Nothing was changed.\n")
    assert updater.take_result() == Result("0.9.1", False, "It broke.")
    (updater.install_dir() / updater.RESULT_NAME).write_text("[")
    assert updater.take_result() is None


# ------------------------------------------------------------ the window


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
        self.handed = start_again
        return lambda: None


@pytest.fixture
def app(temp_config_dir, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    monkeypatch.setattr(gui_updates, "_FIRST_LOOK_MS", 10**7)  # the tests look themselves
    monkeypatch.setattr(updater, "can_update", lambda: True)
    monkeypatch.setattr(updater, "newer_release", lambda: RELEASE)
    monkeypatch.setattr(updater, "Installation", FakeInstallation)
    with open_window() as window:
        window._pad_in_hand = True
        yield window


def look(app, **kwargs):
    app.updates.look(**kwargs)
    pump(app, lambda: not app.updates._looking)


def page(app):
    app._open_settings("updates")
    app.update()
    return app._settings_page


def said(app):
    return " ".join(texts(app._settings_page._side))


def test_the_notice_leads_to_the_page_and_is_shown_once_for_a_version(app):
    look(app, asked=False)
    assert app.update_banner.grid_info() and "0.9.0 is here" in app.update_banner.lead.cget("text") + app.update_banner.label.cget("text")
    app._focused_zone = "NOTICE"
    app._handle_controller_action(ACTION_SELECT)
    assert app._settings_page.section == "updates" and not app.update_banner.grid_info()
    assert ConfigManager().config["update_seen"] == "0.9.0" and "one thing" in said(app)
    app._close_settings()
    look(app, asked=False)
    assert not app.update_banner.grid_info()


def test_a_failed_look_is_only_told_when_somebody_asked(app, monkeypatch):
    monkeypatch.setattr(updater, "newer_release", MagicMock(side_effect=UpdateError("GitHub is away.")))
    page(app)
    look(app, asked=False)
    assert "GitHub is away." not in said(app)
    app._handle_controller_action(ACTION_SELECT)  # Look for an update
    pump(app, lambda: not app.updates._looking)
    assert "GitHub is away." in said(app)
    monkeypatch.setattr(updater, "newer_release", MagicMock(side_effect=RuntimeError("bug")))
    look(app)
    assert "furokuya.log" in said(app)
    monkeypatch.setattr(updater, "newer_release", lambda: None)
    look(app)
    assert "Up to date" in said(app) and "furokuya.log" not in said(app)


def test_the_look_at_the_start_can_be_turned_off_with_the_pad(app):
    shown = page(app)
    app._handle_controller_action(ACTION_DOWN)
    assert shown.focused().name == "Look for updates at the start"
    app._handle_controller_action(ACTION_SELECT)
    assert ConfigManager().config["check_for_updates"] is False
    app.updates.look = MagicMock()
    app.after = MagicMock()
    app.updates.start()
    assert [call.args[0] for call in app.after.call_args_list] == [300]


def start(app):
    look(app)
    page(app)
    app._handle_controller_action(ACTION_SELECT)  # Update and restart
    pump(app, lambda: app.updates.step == "Preparing the new version")
    return app.updates._installation


def test_an_update_closes_the_window_and_leaves_the_rest_to_what_comes_after(app):
    installation = start(app)
    assert "Preparing the new version" in said(app) and jobs.busy(app)
    dialog = dialogs.notify(app, "Read this", "first")
    installation.may_end.set()
    for _ in range(100):
        app.update()
    assert is_open(app) and installation.handed is None
    dialog.close()
    pump(app, lambda: not is_open(app))
    assert installation.handed is True and app.after_closing is not None


def test_a_window_that_was_asked_to_close_does_not_come_back(app):
    installation = start(app)
    app._close_requested = True
    installation.may_end.set()
    pump(app, lambda: not is_open(app))
    assert installation.handed is False


def test_cancelling_leads_back_to_the_offer(app):
    start(app)
    app._handle_controller_action(ACTION_SELECT)  # Cancel
    pump(app, lambda: not jobs.busy(app))
    assert not app.updates.installing and "Furokuya 0.9.0 is here" in said(app) and "cancelled" in footer(app)
    assert app.after_closing is None


@pytest.mark.parametrize("away", [False, True])
def test_a_failed_update_says_why_and_can_be_tried_again(app, away):
    installation = start(app)
    if away:
        app._close_settings()
    installation.error = UpdateError("The disk is full.")
    installation.may_end.set()
    pump(app, lambda: not jobs.busy(app))
    if away:
        assert "The disk is full." in body(only_dialog(app))
    else:
        assert "The disk is full." in said(app) and not dialogs.open_dialogs(app)
    assert not app.updates.installing


def test_a_handover_that_fails_keeps_the_window(app):
    installation = start(app)
    installation.hand_over = MagicMock(side_effect=UpdateError("It has ended."))
    installation.may_end.set()
    pump(app, lambda: not jobs.busy(app))
    assert is_open(app) and "It has ended." in said(app) and installation.stop.called


@pytest.mark.parametrize("result, told", [
    (Result("0.9.0", False, "The disk is full."), "was not installed. The disk is full."),
    (Result("0.9.0", True, "No icon."), "Not everything worked"),
])
def test_the_next_window_says_what_did_not_work(app, monkeypatch, result, told):
    monkeypatch.setattr(updater, "take_result", lambda: result)
    app.updates._tell_result()
    assert told in body(only_dialog(app))


def test_the_next_window_says_that_it_worked(app, monkeypatch):
    monkeypatch.setattr(updater, "take_result", lambda: Result("0.9.0", True, ""))
    app.updates._tell_result()
    assert footer(app) == "Furokuya 0.9.0 is installed."
    assert app._pending_success_message[0] == footer(app)


def test_a_copy_without_the_installer_says_so(app):
    app.updates.possible = False
    app.after = MagicMock()
    app.updates.start()
    assert not app.after.called
    page(app)
    assert "not made by the installer" in said(app)


def test_the_stand_in_wears_the_colours_of_the_window():
    from furokuya.gui import theme

    text = Path(updater.__file__).with_name("update_window.py").read_text(encoding="utf-8")
    for color in (theme.COLOR_CANVAS, theme.COLOR_TEXT_PRIMARY, theme.COLOR_TEXT_SECONDARY, theme.COLOR_PRIMARY):
        assert color in text
