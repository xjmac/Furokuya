""""Play" says "Stop" while the game runs, and ends it after a question."""

import threading

import pytest

from furokuya import started_games, steam_play
from furokuya.controller_manager import ACTION_BACK, ACTION_QUICK_ACTION, ACTION_RIGHT, ACTION_SELECT
from furokuya.qt import how_it_runs, luna_state, playing
from furokuya.qt.constants import APPLY, PLAY, STOP
from furokuya.qt.how_it_runs import Running
from furokuya.qt.luna_state import LunaState
from tests.qt.helpers import find, wait_until
from tests.qt.test_library_use import CLEAN, PATCHED, READY, hints, press, select, shelf  # noqa: F401


@pytest.fixture
def box(shelf, monkeypatch):  # noqa: F811
    """The library with its invented games. ``runs`` says which of them Steam has started."""
    found = set()
    monkeypatch.setattr(started_games, "running", lambda: frozenset(found))
    monkeypatch.setattr(started_games, "stop", lambda game_id: shelf.stopped.append(game_id) or found.discard(game_id) or [])
    monkeypatch.setattr(how_it_runs, "read", lambda *_args: Running())
    monkeypatch.setattr(luna_state, "read", lambda *_args: LunaState(False, False, True, ""))
    shelf.stopped = []

    def runs(*app_ids):
        found.clear()
        found.update(steam_play.steam_game_id(app_id) for app_id in app_ids)
        look(shelf)

    shelf.runs = runs
    return shelf


def look(window):
    playing.look(window.host)
    wait_until(lambda: not window.host._looking_for_games)


def page_of(window, app_id):
    window.host.library.press_card(app_id)
    page = window.host.game_page
    wait_until(lambda: page._luna.can_switch)
    page._ready_at.clear()
    page._no_clicks_until = 0.0
    return page


def strip(page):
    return page.view.value("word"), [button["key"] for button in page._models["strip"].rows]


def test_x_says_stop_while_the_game_runs_and_the_page_asks(box):
    for app_id, step in ((READY, APPLY), (CLEAN, PLAY)):
        select(box, app_id)
        box.runs(app_id)
        wait_until(lambda: box.host.stage.button == STOP)
        assert hints(box)["X"] == STOP and box.host.stage._scene.word == "Running"
        box.runs()
        wait_until(lambda wanted=step: box.host.stage.button == wanted)
        assert hints(box)["X"] == step
    box.runs(CLEAN)
    press(box, ACTION_QUICK_ACTION)
    page = box.host.game_page
    assert strip(page) == ("Stop the game?", ["no", "stop now"]) and page.focused_name() == "no"
    press(box, ACTION_SELECT)
    assert strip(page) == ("Running", [STOP]) and not box.stopped and not box.played


def test_stop_ends_the_game_and_play_comes_back(box, monkeypatch):
    go_on = threading.Event()
    monkeypatch.setattr(started_games, "stop", lambda game_id: box.stopped.append(game_id) or go_on.wait(20) and [])
    page = page_of(box, PATCHED)
    assert page.focused_name() == PLAY
    box.runs(PATCHED)
    assert strip(page) == ("Running", [STOP]) and page.focused_name() == STOP
    press(box, ACTION_SELECT, ACTION_RIGHT, ACTION_SELECT)  # too quick for the answer that came up there
    assert strip(page)[0] == "Stop the game?" and not box.stopped
    page._ready_at.clear()
    press(box, ACTION_SELECT)
    wait_until(lambda: box.stopped)
    assert strip(page) == ("Stopping", [STOP]) and box.stopped == [PATCHED]
    press(box, ACTION_SELECT)
    assert strip(page)[0] == "Stopping"
    go_on.set()
    wait_until(lambda: strip(page)[0] == "Patched")
    assert page.focused_name() == PLAY and box.host.status.message == "Sample B patched was stopped."
    press(box, ACTION_SELECT)  # a press meant for "Stop" does not start it again
    assert not box.played


def test_a_question_goes_when_the_game_has_ended_by_itself(box):
    page = page_of(box, CLEAN)
    box.runs(CLEAN)
    press(box, ACTION_SELECT)
    assert strip(page)[0] == "Stop the game?"
    box.runs()
    assert strip(page) == ("No patch known", [PLAY]) and page.focused_name() == PLAY
    press(box, ACTION_SELECT)
    assert not box.played and not box.stopped


def test_another_question_is_not_disturbed(box):
    page = page_of(box, PATCHED)
    page._reapply()
    box.runs(PATCHED)
    assert strip(page)[0] == "Patched" and page.confirming
    press(box, ACTION_BACK)
    wait_until(lambda: strip(page) == ("Running", [STOP]))


def test_what_is_still_open_is_named(box, monkeypatch):
    monkeypatch.setattr(started_games, "stop", lambda _game_id: ["game.exe"])
    page = page_of(box, CLEAN)
    box.runs(CLEAN)
    playing.stop(box.host, CLEAN, page.game_data)
    wait_until(lambda: box.host._open_overlays)
    told = box.host._open_overlays[-1]
    assert told.title == "Sample D clean was not stopped" and "game.exe" in told.body
    assert strip(page) == ("Running", [STOP])


def test_it_looks_by_itself_only_after_the_real_start(box, monkeypatch):
    monkeypatch.setattr(playing, "LOOK_MS", 20)
    monkeypatch.setattr(playing, "AWAY_MS", 20)
    looks = []
    monkeypatch.setattr(started_games, "running", lambda: looks.append(1) or frozenset())
    box.host._input.sync_pad()
    assert not box.host._looking_for_games
    playing.start(box.host)
    wait_until(lambda: len(looks) > 2)


def test_a_look_that_fails_changes_nothing(box, monkeypatch):
    box.runs(CLEAN)
    monkeypatch.setattr(started_games, "running", lambda: 1 / 0)
    look(box)
    assert box.host.playing.games == {CLEAN}
    assert find(box, "stageButton") is not None
