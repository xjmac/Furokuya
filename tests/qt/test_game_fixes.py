"""The pages that look for a fix with the user when a game does not run right."""

import threading

import pytest

from furokuya import game_fixes, game_starter, steam_guard
from furokuya.controller_manager import ACTION_BACK, ACTION_DOWN, ACTION_RIGHT, ACTION_SELECT, ACTION_UP
from furokuya.game_fixes import CRASH, GE_11, PROBLEMS, SLOW, TEXT, TRYING, VIDEO, Try
from furokuya.game_starter import GRAPHICS, SETS
from furokuya.qt import connection_question, fix_flow, fix_panel, fix_words, jobs, proton_choice, undo_fixes, video_job
from furokuya.qt.dialogs import open_dialogs, open_overlays
from furokuya.qt.page_layout import page_layout
from tests.qt.helpers import click, find, press_key, resize, wait_until
from tests.qt.started_games import (  # noqa: F401
    APP_ID, add_build, buttons, footer, game_mode, host, idle, known, mapping, open_again, open_game, options, press, says, steam, top, user_sets, write_options,
)

pytestmark = pytest.mark.usefixtures("steam")


def word(host):  # noqa: F811
    return host.game_page.view.value("word")


def shown(host):  # noqa: F811
    """What stands on the page of the game."""
    page = host.game_page
    value = page.view.value
    lines = [row["line"] for row in page._models["lines"].rows]
    parts = [str(row.get(name) or "") for row in page._models["panel"].rows for name in ("text", "name", "below")]
    strip = [row["text"] for row in page._models["strip"].rows]
    actions = [f"{row['text']} {row['note']}" for row in page._models["actions"].rows]
    texts = [value("word"), value("line1"), value("line2"), value("runs"), *strip, *lines, *parts, *actions]
    return " ".join(filter(None, texts)).replace("\n", " ")


def begin(host):  # noqa: F811
    host.find_fix()


def answer(host, value, then):  # noqa: F811
    panel = host.game_page._question
    panel.choose(value)
    wait_until(lambda: host.game_page._question is not panel and word(host).startswith(then))


def go(host, *steps):  # noqa: F811
    for value, then in steps:
        answer(host, value, then)


def apart(page):
    """Nothing on the panel stands over something else, or reaches below the part that can be scrolled to."""
    rows = [(row["x"], row["y"], row["x"] + row["width"], row["y"] + row["height"]) for row in page._models["panel"].rows]
    return page.view.value("panelHeight") >= max(low for *_rest, low in rows) and not any(
        one[0] < other[2] and other[0] < one[2] and one[1] < other[3] and other[1] < one[3]
        for at, one in enumerate(rows) for other in rows[at + 1:])


def test_every_problem_and_fix_has_words():
    assert set(fix_words.PROBLEMS) == set(PROBLEMS)
    assert {fix for problem in PROBLEMS for fix in game_fixes.order(problem)} <= set(fix_words.FIXES)


def test_a_fix_that_helps_is_kept_and_shown(host, tmp_path, steam):  # noqa: F811
    page = open_game(host, tmp_path, steam)
    begin(host)
    assert word(host) == "What goes wrong?" and all(problem.name in shown(host) for problem in fix_words.PROBLEMS.values())
    answer(host, VIDEO, "Try GE-Proton 11-3")
    assert "It is the likeliest fix for this." in shown(host) and "only one crashed" in shown(host) and proton_choice.MADE_FOR_LINUX in shown(host) and APP_ID not in mapping(steam)
    answer(host, "yes", "Ready to try")
    assert mapping(steam)[APP_ID] == "GE-Proton11-3"
    idle(host)
    answer(host, "play", "Did that help?")
    assert host.played == [APP_ID]
    page._question.choose("later")
    known(host)
    assert page._question is None and "You tried GE-Proton 11-3 because of the videos. Did it help?" in shown(host)
    assert "1 fix on" in shown(host) and "Runs with GE-Proton 11-3." in shown(host)
    banner = page.view.value("banner")
    begin(host)
    # The question above the story makes room for the panel, and so do the buttons in the picture.
    assert page.view.value("banner") > banner and not page._models["picture"].rows and not page.view.value("faded")
    answer(host, "yes", "Fixed")
    page._question.choose("done")
    known(host)
    assert "Did it help?" not in shown(host) and "1 fix on" in shown(host) and "is fixed" in footer(host)
    begin(host)
    assert word(host) == "What broke?" and "Fixed with GE-Proton 11-3" in shown(host)


def test_one_that_does_not_help_is_undone_and_the_next_one_comes(host, tmp_path, steam):  # noqa: F811
    user_sets(steam, {APP_ID: "proton_9"})
    open_game(host, tmp_path, steam, "Unity")
    begin(host)
    go(host, (VIDEO, "Try GE-Proton 11"), ("yes", "Ready"))
    idle(host)
    go(host, ("play", "Did"), ("no", "Try GE-Proton 10"))
    assert mapping(steam)[APP_ID] == "proton_9" and "GE-Proton 11-3 didn't help, so Proton 9.0 is back." in shown(host)
    assert "Didn't help, undone" in shown(host)
    answer(host, "skip", "No fix left")
    assert mapping(steam)[APP_ID] == "proton_9" and "GE-Proton 11-3, GE-Proton 10-34" in shown(host)
    answer(host, "again", "Try GE-Proton 11")


def test_two_fixes_can_be_on_together(host, tmp_path, steam):  # noqa: F811
    open_game(host, tmp_path, steam)
    begin(host)
    go(host, (VIDEO, "Try"), ("yes", "Ready"))
    idle(host)
    go(host, ("play", "Did"), ("partly", "What is still wrong?"))
    assert "Better with GE-Proton 11-3" in shown(host) and host.game_page.hints()[0] == ("A", "Text")  # not videos again
    answer(host, CRASH, "Try older graphics")
    assert "It is the next one to try." in shown(host) and "in a new save slot" in shown(host)
    answer(host, "yes", "Ready")
    idle(host)
    assert mapping(steam)[APP_ID] == "GE-Proton11-3" and game_starter.settings(APP_ID) == SETS[GRAPHICS]
    assert "furokuya-launch" in options(steam)
    go(host, ("play", "Did"), ("no", "Try Japanese"))
    assert game_starter.settings(APP_ID) == {} and mapping(steam)[APP_ID] == "GE-Proton11-3"
    assert "The older graphics mode didn't help, so it is off again." in shown(host) and "GE-Proton 11-3 stays on." in shown(host)


def test_undo_before_playing_leaves_no_trace(host, tmp_path, steam):  # noqa: F811
    open_game(host, tmp_path, steam)
    begin(host)
    go(host, (TEXT, "Try Japanese"), ("yes", "Ready"))
    idle(host)
    answer(host, "undo", "What goes wrong?")
    assert game_starter.settings(APP_ID) == {} and game_fixes.tries(APP_ID) == [] and options(steam) == "gamemoderun %command%"


def test_a_version_the_user_chose_meanwhile_is_not_undone(host, tmp_path, steam):  # noqa: F811
    open_game(host, tmp_path, steam, "Unity")
    game_fixes.note(APP_ID, Try(VIDEO, GE_11, TRYING, "GE-Proton11-3", "proton_9", "GE-Proton 11-3"))
    user_sets(steam, {APP_ID: "proton_experimental"})
    begin(host)
    answer(host, "no", "Try GE-Proton 10")
    assert mapping(steam)[APP_ID] == "proton_experimental"


def test_the_newer_graphics_mode_goes_and_comes_back(host, tmp_path, steam):  # noqa: F811
    game_starter.change(APP_ID, SETS[GRAPHICS])
    write_options(steam, f'"{game_starter.path()}" %command%')
    open_game(host, tmp_path, steam)
    begin(host)
    go(host, (SLOW, "Try newer graphics"), ("yes", "Ready"))
    idle(host)
    answer(host, "play", "Did")
    assert game_starter.settings(APP_ID) == {}
    answer(host, "no", "Try GE-Proton 11")
    assert game_starter.settings(APP_ID) == SETS[GRAPHICS] and "didn't help, so it is on again." in shown(host)


def test_what_makes_a_game_slow_is_named_when_nothing_helped(host, tmp_path, steam):  # noqa: F811
    game_starter.change(APP_ID, SETS[GRAPHICS])
    write_options(steam, f'"{game_starter.path()}" %command%')
    open_game(host, tmp_path, steam)
    begin(host)
    answer(host, SLOW, "Try newer graphics")
    while word(host) != "No fix left":
        answer(host, "skip", "")
    assert "The older graphics mode is on for this game, and it can be slow." in shown(host) and "Skipped" not in shown(host)


def test_a_long_name_of_a_version_stands_in_the_steps(host, tmp_path, steam):  # noqa: F811
    (steam / "compatibilitytools.d" / "GE-Proton11-3").rename(steam / "compatibilitytools.d" / "other")
    for part in (steam / "compatibilitytools.d" / "other").iterdir():
        part.unlink()
    add_build(steam, "GE-Proton11-3-sample-build", "GE-Proton11-3-sample-build")
    open_game(host, tmp_path, steam)
    begin(host)
    answer(host, VIDEO, "Try")
    assert word(host) == "Try GE-Proton 11" and "sample-build" in shown(host)


def test_steam_is_asked_for_its_connection_only_when_it_has_to_change(host, tmp_path, steam, monkeypatch):  # noqa: F811
    asked = []
    monkeypatch.setattr(connection_question, "before_change", lambda _app, go_on, **_kw: (asked.append(True), go_on()))
    open_game(host, tmp_path, steam)
    begin(host)
    go(host, (TEXT, "Try Japanese"), ("yes", "Ready"))
    idle(host)
    assert asked == [True] and "furokuya-launch" in options(steam)
    go(host, ("play", "Did"), ("partly", "What is still wrong?"), (CRASH, "Try older graphics"), ("yes", "Ready"))
    assert asked == [True]  # Furokuya's own file was enough


def test_leaving_while_it_reads_undoes_nothing(host, tmp_path, steam, monkeypatch):  # noqa: F811
    page = open_game(host, tmp_path, steam)
    begin(host)
    go(host, (VIDEO, "Try"), ("yes", "Ready"))
    idle(host)
    answer(host, "play", "Did")
    read, slow, done = fix_flow.look, threading.Event(), threading.Event()

    def look(*args):
        slow.wait(20)
        try:
            return read(*args)
        finally:
            done.set()

    monkeypatch.setattr(fix_flow, "look", look)
    page._question.choose("no")
    host._handle_pad_action(ACTION_BACK)
    assert page._question is None
    slow.set()
    wait_until(done.is_set)
    known(host)
    later = []
    host.after(50, lambda: later.append(True))
    wait_until(lambda: later)
    idle(host)
    assert mapping(steam)[APP_ID] == "GE-Proton11-3" and game_fixes.on_trial(game_fixes.tries(APP_ID)) is not None


def test_a_missing_version_leads_to_protonplus(host, tmp_path, steam, monkeypatch):  # noqa: F811
    opened = []
    monkeypatch.setattr(fix_flow, "open_link", lambda _app, address: opened.append(address))
    for part in sorted((steam / "compatibilitytools.d" / "GE-Proton11-3").iterdir()):
        part.unlink()
    open_game(host, tmp_path, steam, "Unity")
    begin(host)
    go(host, (VIDEO, "GE-Proton 11 is missing"), ("get", "GE-Proton 11 is missing"))
    assert opened == [fix_flow.PROTONPLUS]
    answer(host, "skip", "Try GE-Proton 10-34")


@pytest.mark.parametrize("more, address", [({}, f"app/{APP_ID}"), ({"is_non_steam": True}, "search?q=Sample%20VN")])
def test_nothing_left_leads_to_other_players(host, tmp_path, steam, monkeypatch, more, address):  # noqa: F811
    opened = []
    monkeypatch.setattr(fix_flow, "open_link", lambda _app, link: opened.append(link))
    monkeypatch.setattr(fix_flow, "unsupported_reason", lambda _root: "no")
    monkeypatch.setattr(game_starter, "read_launch_options", lambda *_a, **_kw: "")
    open_game(host, tmp_path, steam, **more)
    begin(host)
    answer(host, TEXT, "No fix left")
    assert "another font" in shown(host) and "Flatpak" in shown(host) and "Start over" not in shown(host)
    answer(host, "db", "No fix left")
    assert opened == [f"https://www.protondb.com/{address}"]


def test_catsystem2_games_end_with_how_to_turn_the_videos_off(host, tmp_path, steam):  # noqa: F811
    user_sets(steam, {APP_ID: "proton_9"})
    open_game(host, tmp_path, steam, "CatSystem2")
    begin(host)
    go(host, (VIDEO, "Try GE-Proton 10-34"), ("skip", "No fix left"))
    assert fix_words.MOVIES_OFF in shown(host) and fix_words.IN_THE_WAY not in shown(host)


def test_in_game_mode_it_waits_for_steam_and_can_be_called_off(host, tmp_path, steam, game_mode):  # noqa: F811
    open_game(host, tmp_path, steam)
    begin(host)
    go(host, (VIDEO, "Try"), ("yes", "Waiting for Steam"))
    idle(host)
    assert steam_guard.pending_proton(APP_ID) == "GE-Proton11-3"
    answer(host, "stop", "What goes wrong?")
    assert steam_guard.load_pending() == [] and game_fixes.tries(APP_ID) == []


def test_a_no_to_closing_steam_leads_back_to_the_advice(host, tmp_path, steam, game_mode, monkeypatch):  # noqa: F811
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: False)
    open_game(host, tmp_path, steam)
    begin(host)
    answer(host, VIDEO, "Try")
    host.game_page._question.choose("yes")
    wait_until(lambda: open_dialogs(host))
    open_dialogs(host)[-1].choose(False)
    wait_until(lambda: not host.game_page._question.locked)
    assert word(host).startswith("Try GE-Proton 11") and game_fixes.tries(APP_ID) == []


def test_the_pad_goes_through_it(host, tmp_path, steam):  # noqa: F811
    resize(host.box, 1280, 800)
    page = open_game(host, tmp_path, steam)
    begin(host)
    assert page.hints() == [("A", "Videos"), ("B", "Cancel")]
    host._handle_pad_action(ACTION_RIGHT)
    assert page.hints()[0] == ("A", "Text")
    host._handle_pad_action(ACTION_DOWN)
    host._handle_pad_action(ACTION_DOWN)
    assert page.hints()[0] == ("A", "Advanced settings")
    for _ in range(3):
        host._handle_pad_action(ACTION_UP)
    assert page.hints() == [("B", "Cancel")]  # on that button, A does the same
    for _ in range(3):
        host._handle_pad_action(ACTION_DOWN)
    host._handle_pad_action(ACTION_SELECT)
    assert page._question is None and open_overlays(host)[-1].title == "Advanced settings"


def test_the_mouse_and_the_keys_go_through_it(host, tmp_path, steam):  # noqa: F811
    from PySide6.QtCore import Qt

    page = open_game(host, tmp_path, steam)
    begin(host)
    wait_until(lambda: find(host.box, "gamePanel").property("visible"))
    panel = find(host.box, "gamePanel")
    card = panel.property("contentItem").childItems()
    wait_until(lambda: any(item.property("row") and item.property("row")["key"] == f"panel {TEXT}" for item in card))
    click(next(item for item in card if item.property("row") and item.property("row")["key"] == f"panel {TEXT}"))
    wait_until(lambda: word(host) == "Try Japanese")
    press_key(host.box, Qt.Key.Key_Escape)
    assert word(host) == "What goes wrong?"
    press_key(host.box, Qt.Key.Key_Escape)
    assert page._question is None and page.is_open


def test_back_is_always_a_way_out(host, tmp_path, steam, monkeypatch):  # noqa: F811
    page = open_game(host, tmp_path, steam)
    begin(host)
    monkeypatch.setattr(fix_flow, "look", lambda *_a: 1 / 0)
    page._question.choose(VIDEO)
    wait_until(lambda: page._question is None)
    assert "could not read" in footer(host)
    begin(host)
    page._question.locked = True
    with monkeypatch.context() as patch:
        patch.setattr(fix_panel.jobs, "busy", lambda _app: True)
        host._handle_pad_action(ACTION_BACK)
        assert page._question is not None  # a job ends first
    host._handle_pad_action(ACTION_BACK)
    assert page._question is None and page._models["picture"].rows


def test_a_press_right_after_the_last_one_does_nothing(host, tmp_path, steam, monkeypatch):  # noqa: F811
    monkeypatch.setattr(fix_panel, "PAUSE_SECONDS", 60)
    page = open_game(host, tmp_path, steam)
    begin(host)
    page._question.choose(VIDEO)
    assert not page._question.locked


def test_only_the_first_answer_counts(host):  # noqa: F811
    got = []
    panel = fix_panel.FixPanel(host, fix_panel.Panel("Sample", (), (fix_panel.Answer("yes", "Yes"),)), got.append, print)
    panel.choose("yes")
    panel.choose("yes")
    assert got == ["yes"]


def test_all_steps_are_done_once_it_has_ended(host):  # noqa: F811
    run = video_job.VideoRun("Sample VN", step=3)
    panel = fix_panel.FixPanel(host, fix_panel.Panel(run.word, (), (), run=run), print, print)
    states = [[row["state"] for row in panel.draw(page_layout(1280, 760))[0] if row["kind"] == "dot"]]
    run.ended = True
    states.append([row["state"] for row in panel.draw(page_layout(1280, 760))[0] if row["kind"] == "dot"])
    assert states == [["done", "done", "now"], ["done"] * 3]


def test_what_was_read_for_a_page_that_was_left_is_not_shown(host, tmp_path, steam):  # noqa: F811
    """The same object shows the next game, so an old answer must not reach it."""
    page = open_game(host, tmp_path, steam)
    begin(host)
    flow_panel = page._question
    page.to_library()
    open_again(host)
    begin(host)
    shown_now = page._question
    flow_panel.locked = False
    flow_panel.choose(VIDEO)
    flow_panel.on_result(None)
    later = []
    host.run_on_main_thread(later.append, True)
    wait_until(lambda: later)
    assert page._question is shown_now and word(host) == "What goes wrong?"


def test_a_scan_that_takes_the_game_away_ends_the_visit(host, tmp_path, steam):  # noqa: F811
    page = open_game(host, tmp_path, steam)
    begin(host)
    page.game_gone = True
    page._question.choose(VIDEO)
    assert page._question is None or not isinstance(page._question, fix_panel.FixPanel)


@pytest.mark.parametrize("width, height", [(1280, 800), (1000, 610)])
def test_every_panel_fits(host, tmp_path, steam, width, height):  # noqa: F811
    resize(host.box, width, height)
    page = open_game(host, tmp_path, steam)

    def fits():
        panel = find(host.box, "gamePanel")
        wait_until(lambda: panel.property("visible") and panel.height() > 1)
        assert page.view.value("panelHeight") <= panel.height() and apart(page), word(host)

    begin(host)
    fits()
    cards = [row for row in page._models["panel"].rows if row["kind"] == "row"]
    assert len({row["x"] for row in cards}) == (3 if width == 1280 else 2) and all(row["height"] >= 44 for row in cards)
    for value, then in ((CRASH, "Try"), ("yes", "Ready"), ("play", "Did")):
        answer(host, value, then)
        idle(host)
        fits()


# ---- all of them


def test_all_fixes_are_undone_and_the_users_own_stay(host, tmp_path, steam):  # noqa: F811
    user_sets(steam, {APP_ID: "proton_9"})
    open_game(host, tmp_path, steam)
    begin(host)
    go(host, (VIDEO, "Try"), ("yes", "Ready"))
    idle(host)
    go(host, ("play", "Did"), ("yes", "Fixed"))
    for what in SETS:
        game_starter.change(APP_ID, SETS[what])
    write_options(steam, f'gamemoderun "{game_starter.path()}" %command%')
    host.game_page._question.choose("done")
    known(host)
    assert "3 fixes on" in shown(host)
    begin(host)
    host.game_page._question.choose("undo")
    page = top(host)
    wait_until(lambda: page.found is not None)
    assert page.focused().key == "strip cancel" and "Afterwards: Proton 9.0" in says(page) and "Now: GE-Proton 11-3" in says(page)
    page.undo()
    wait_until(lambda: "before the first fix" in footer(host))
    assert mapping(steam)[APP_ID] == "proton_9" and options(steam) == "gamemoderun %command%"
    assert game_starter.settings(APP_ID) == {} and game_fixes.tries(APP_ID) == []
    known(host)
    assert " on" not in shown(host).partition("Doesn't run right?")[2][:12]


def test_a_no_to_closing_steam_ends_the_undo(host, tmp_path, steam, game_mode, monkeypatch):  # noqa: F811
    """The Proton version comes first, and nothing after it is undone alone."""
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    open_game(host, tmp_path, steam)
    begin(host)
    go(host, (VIDEO, "Try"), ("yes", "Ready"))
    idle(host)
    game_starter.change(APP_ID, SETS[GRAPHICS])
    host.game_page._question.choose(None)
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: False)
    undo_fixes.show(host, APP_ID, host.game_page.game_data)
    page = top(host)
    wait_until(lambda: page.found is not None)
    page.undo()
    wait_until(lambda: open_dialogs(host))
    open_dialogs(host)[-1].choose(False)
    wait_until(lambda: not open_overlays(host) and not jobs.busy(host))
    assert mapping(steam)[APP_ID] == "GE-Proton11-3" and game_starter.settings(APP_ID) == SETS[GRAPHICS] and game_fixes.tries(APP_ID)


def test_a_change_that_still_waits_is_called_off(host, tmp_path, steam, game_mode):  # noqa: F811
    user_sets(steam, {APP_ID: "proton_9"})
    open_game(host, tmp_path, steam)
    begin(host)
    go(host, (VIDEO, "Try"), ("yes", "Waiting for Steam"))
    idle(host)
    undo_fixes.show(host, APP_ID, host.game_page.game_data)
    page = top(host)
    wait_until(lambda: page.found is not None)
    assert "Now: GE-Proton 11-3 once Steam is closed" in says(page) and "Afterwards: Proton 9.0" in says(page)
    page.undo()
    wait_until(lambda: "before the first fix" in footer(host))
    assert steam_guard.load_pending() == [] and mapping(steam)[APP_ID] == "proton_9"


def test_without_a_fix_there_is_nothing_to_undo(host, tmp_path, steam):  # noqa: F811
    open_game(host, tmp_path, steam)
    undo_fixes.show(host, APP_ID, host.game_page.game_data)
    page = top(host)
    wait_until(lambda: page.found is not None)
    assert undo_fixes.NOTHING in says(page) and buttons(page) == ["cancel"]
