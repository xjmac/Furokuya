"""The pages about how a game runs, when something cannot be read, saved or changed."""

import pytest

from furokuya import game_fixes, game_starter, steam_compat, steam_guard, steam_live
from furokuya.game_fixes import CRASH, GE_10, GE_11, START, TEXT, TRYING, VIDEO, Now
from furokuya.game_starter import GRAPHICS, LANGUAGE, SETS
from furokuya.qt import fix_flow, fix_words, jobs, undo_fixes
from furokuya.qt.advanced_page import AdvancedPage
from furokuya.qt.dialogs import open_dialogs, open_overlays
from furokuya.qt.game_status import STEAMS_CHOICE
from furokuya.qt.start_settings import Change, Recording
from furokuya.qt.steam_gate import CANCELLED, FAILED, WRITTEN_NOW
from furokuya.qt.undo_fixes import UndoPage
from furokuya.steam_compat import Setting
from tests.qt.helpers import wait_until
from tests.qt.started_games import (  # noqa: F401
    APP_ID, footer, game_mode, host, idle, known, look, mapping, open_game, press, says, steam, top, user_sets,
)
from tests.qt.test_game_fixes import answer, begin, go, shown, word
from tests.qt.test_start_pages import choices, pick

pytestmark = pytest.mark.usefixtures("steam")


def full(*_args, **_kw):
    raise OSError("no space")


def no_steam_change(*_args, **_kw):
    raise ValueError("not a number")


def place_of(host):  # noqa: F811
    return host.game_page._fixes().place if hasattr(host.game_page, "_fixes") else fix_flow.place_of(host, APP_ID, host.game_page.game_data)


@pytest.mark.parametrize("engine, problem, fix, said", [
    ("Artemis Engine", VIDEO, GE_11, "This game is made with Artemis Engine. Players of such games report"),
    ("", VIDEO, GE_11, "GE-Proton 11 has a new video system."),
    ("CatSystem2", VIDEO, GE_10, "This game is made with CatSystem2."),
    ("", VIDEO, GE_10, "It plays videos in another way than GE-Proton 11."),
    ("FVP", CRASH, LANGUAGE, "This game is made with FVP."),
    ("", START, LANGUAGE, "Many Japanese games expect a Japanese computer."),
    ("", START, GE_11, "Some games only run with another version of Proton."),
])
def test_the_reason_names_what_is_known_about_the_engine(engine, problem, fix, said):
    now = Now(engine, None, Setting("", None), None, (), None, True)
    assert fix_words.why_text(fix, problem, now)[0].startswith(said)


def test_the_game_can_be_played_again_before_and_after_the_answer(host, tmp_path, steam):  # noqa: F811
    page = open_game(host, tmp_path, steam)
    begin(host)
    go(host, (VIDEO, "Try"), ("yes", "Ready"))
    idle(host)
    go(host, ("play", "Did"), ("play", "Did"))
    assert host.played == [APP_ID, APP_ID] and "You tried GE-Proton 11-3" in shown(host)
    go(host, ("yes", "Fixed"))
    page._question.choose("play")
    known(host)
    assert host.played == [APP_ID] * 3 and page._question is None


def test_a_fix_that_cannot_be_taken_back_keeps_the_question(host, tmp_path, steam, game_mode, monkeypatch):  # noqa: F811
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    open_game(host, tmp_path, steam)
    begin(host)
    go(host, (VIDEO, "Try"), ("yes", "Ready"))
    idle(host)
    answer(host, "play", "Did")
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: False)
    host.game_page._question.choose("no")
    wait_until(lambda: open_dialogs(host))
    open_dialogs(host)[-1].choose(False)
    wait_until(lambda: word(host) == "Did that help?")
    assert mapping(steam)[APP_ID] == "GE-Proton11-3" and game_fixes.tries(APP_ID)[0].said == TRYING


def test_a_list_of_fixes_that_cannot_be_saved_stops_nothing(host, tmp_path, steam, monkeypatch):  # noqa: F811
    monkeypatch.setattr(game_fixes, "note", full)
    monkeypatch.setattr(game_fixes, "forget", full)
    open_game(host, tmp_path, steam)
    begin(host)
    go(host, (VIDEO, "Try"), ("yes", "Ready"))
    idle(host)
    assert mapping(steam)[APP_ID] == "GE-Proton11-3"
    answer(host, "undo", "What goes wrong?")
    assert APP_ID not in mapping(steam)


def test_unreadable_launch_options_leave_some_fixes_out(host, tmp_path, steam, monkeypatch):  # noqa: F811
    monkeypatch.setattr(game_starter, "state", full)
    open_game(host, tmp_path, steam)
    begin(host)
    answer(host, TEXT, "No fix left")
    assert "Steam's launch options could not be read, so some fixes were left out." in shown(host)


def test_advanced_settings_lead_to_the_undo_and_back(host, tmp_path, steam):  # noqa: F811
    open_game(host, tmp_path, steam)
    begin(host)
    go(host, (VIDEO, "Try"), ("yes", "Ready"))
    idle(host)
    host.game_page._question.choose("play")
    page = look(host)
    button = next(item for item in (*page.items, *page.buttons) if item.name == undo_fixes.TITLE)
    button.press()
    undo = top(host)
    assert isinstance(undo, UndoPage) and not any(isinstance(one, AdvancedPage) for one in open_overlays(host))
    wait_until(lambda: undo.found is not None)
    undo.handle_action("BACK")
    assert not open_overlays(host) and mapping(steam)[APP_ID] == "GE-Proton11-3"


def test_what_was_changed_cannot_be_read(host, tmp_path, steam, monkeypatch):  # noqa: F811
    monkeypatch.setattr(undo_fixes, "read", full)
    open_game(host, tmp_path, steam)
    undo_fixes.show(host, APP_ID, host.game_page.game_data)
    page = top(host)
    wait_until(lambda: page.found is not None)
    assert undo_fixes.NOTHING in says(page)


def test_a_list_that_cannot_be_emptied_ends_the_undo_all_the_same(host, tmp_path, steam, monkeypatch):  # noqa: F811
    open_game(host, tmp_path, steam)
    game_starter.change(APP_ID, SETS[GRAPHICS])
    monkeypatch.setattr(game_fixes, "forget", full)
    undo_fixes.show(host, APP_ID, host.game_page.game_data)
    page = top(host)
    wait_until(lambda: page.found is not None)
    page.undo()
    wait_until(lambda: "before the first fix" in footer(host))
    assert game_starter.settings(APP_ID) == {}


def test_an_error_while_the_running_steam_changes_the_version_is_said(host, tmp_path, steam, monkeypatch):  # noqa: F811
    open_game(host, tmp_path, steam)
    page = choices(host)
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    monkeypatch.setattr(steam_live, "connect", lambda: None)
    monkeypatch.setattr(steam_compat, "tell_steam", no_steam_change)
    pick(host, page, "proton_9")
    wait_until(lambda: open_dialogs(host))
    assert "The Proton version was not changed: not a number" in footer(host) and APP_ID not in mapping(steam)


def test_versions_that_cannot_be_looked_for_leave_the_one_of_steam(host, tmp_path, steam, monkeypatch):  # noqa: F811
    open_game(host, tmp_path, steam)
    page = look(host)
    monkeypatch.setattr(steam_compat, "tools", full)
    page._proton()
    page = top(host)
    wait_until(lambda: page.choice is not None)
    assert page.choice.tools == [] and STEAMS_CHOICE.split()[0] in says(page)


@pytest.mark.parametrize("make", [
    lambda app, place, after: Change(app, place, "Sample VN", False, LANGUAGE, True, after),
    lambda app, place, after: Recording(app, place, "Sample VN", False, True, after),
])
def test_another_job_keeps_the_launch_options_as_they_are(host, tmp_path, steam, make):  # noqa: F811
    open_game(host, tmp_path, steam)
    ended = []
    jobs.announce(host, "Patching Sample VN")
    jobs.begin(host)
    make(host, place_of(host), ended.append).begin()
    assert ended == [CANCELLED] and game_starter.settings(APP_ID) == {}


@pytest.mark.parametrize("on, said", [(True, "Could not turn on the log"), (False, "Could not turn off the log")])
def test_a_log_that_cannot_be_turned_on_or_off_is_said(host, tmp_path, steam, monkeypatch, on, said):  # noqa: F811
    open_game(host, tmp_path, steam)
    ended = []
    monkeypatch.setattr(game_starter, "record", full)
    Recording(host, place_of(host), "Sample VN", False, on, ended.append).begin()
    wait_until(lambda: ended)
    assert ended == [FAILED] and [dialog.title for dialog in open_dialogs(host)] == [said]


def test_a_starter_that_cannot_wait_for_steam_stays(host, tmp_path, steam, game_mode, monkeypatch):  # noqa: F811
    """Turning a setting off works without Steam. Only the starter would stay in the launch options."""
    open_game(host, tmp_path, steam)
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    ended = []
    Change(host, place_of(host), "Sample VN", False, LANGUAGE, True, ended.append).begin()
    wait_until(lambda: ended == [WRITTEN_NOW])
    idle(host)
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    monkeypatch.setattr(steam_guard, "queue_change", full)
    Change(host, place_of(host), "Sample VN", False, LANGUAGE, False, ended.append).begin()
    wait_until(lambda: len(ended) == 2)
    assert ended[1] == WRITTEN_NOW and game_starter.settings(APP_ID) == {} and not open_dialogs(host)


def test_the_graphics_mode_names_itself_when_it_fails(host, tmp_path, steam, monkeypatch):  # noqa: F811
    open_game(host, tmp_path, steam)
    monkeypatch.setattr(game_starter, "ensure", full)
    ended = []
    Change(host, place_of(host), "Sample VN", False, GRAPHICS, True, ended.append).begin()
    wait_until(lambda: ended)
    assert [dialog.title for dialog in open_dialogs(host)] == ["Could not change the graphics mode"]
