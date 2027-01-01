"""Which release counts as an update, and how it is put in place."""

import json
from pathlib import Path

import pytest
import requests

from furokuya import updater
from furokuya.updater import Release, Result, UpdateError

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


def test_the_stand_in_wears_the_colours_of_the_window():
    from furokuya.qt import theme

    text = Path(updater.__file__).with_name("update_window.py").read_text(encoding="utf-8")
    for color in (theme.COLOR_CANVAS, theme.COLOR_TEXT_PRIMARY, theme.COLOR_TEXT_SECONDARY, theme.COLOR_PRIMARY):
        assert color in text
