"""What is tried when a game does not run right, and the pages that go through it with the user."""

import csv
import io
import json
from pathlib import Path

import pytest

from tests._window import APP_ID, footer, make_game, open_window, pump, texts
from tests.test_game_starter import options, steam, write_options  # noqa: F401
from tests.test_proton_change import add_build, mapping, root, user_sets  # noqa: F401
from furokuya import game_fixes, game_starter, steam_guard, steam_live
from furokuya.controller_manager import ACTION_BACK, ACTION_DOWN, ACTION_RIGHT, ACTION_SELECT
from furokuya.game_fixes import (
    CRASH, FILES, GE_10, GE_11, NO, NO_GRAPHICS, PARTLY, PICTURE, PROBLEMS, SKIPPED, SLOW, START, TEXT, TRYING, VALVE, VIDEO, YES, Files, Now, Try,
)
from furokuya.game_starter import GRAPHICS, LANGUAGE, SETS, State
from furokuya.gui import fix_flow, fix_panel, proton_choice, undo_fixes
from furokuya.gui.dialogs import open_dialogs, open_overlays
from furokuya.proton_builds import ProtonUse
from furokuya.steam_compat import Setting, Tool

GE11, GE10, P9 = Tool("GE-Proton11-3", "GE-Proton 11-3"), Tool("GE-Proton10-34", "GE-Proton 10-34"), Tool("proton_9", "Proton 9.0")


def now(engine="", tool="", on=(), own=(), tools=(GE11, GE10, P9), japanese=None, possible=True, ran=None, files=Files()):
    return Now(engine, japanese, Setting(tool, None), ran, tools, State(frozenset(on), frozenset(own), None, "", False), possible, files)


def fix(problem, tries=(), **how):
    found = game_fixes.next_fix(problem, now(**how), tries)
    return found and (found.fix, found.tool.name if found.tool else "missing" if found.missing else "")


# ------------------------------------------------------------ what comes first


@pytest.mark.parametrize("problem, how, first", [
    (VIDEO, {}, (GE_11, "GE-Proton11-3")),
    (VIDEO, {"engine": "CatSystem2"}, (GE_10, "GE-Proton10-34")),
    (VIDEO, {"engine": "CatSystem2", "tools": (GE11, P9)}, (GE_10, "missing")),
    (VIDEO, {"engine": "CatSystem2", "tool": "GE-Proton10-34", "files": Files(False, True, True)}, None),
    (VIDEO, {"engine": "KiriKiri", "files": Files(False, True, True)}, (GE_11, "GE-Proton11-3")),
    (VIDEO, {"engine": "KiriKiri", "tool": "GE-Proton11-3"}, None),
    (VIDEO, {"engine": "ISM", "files": Files(False, True, True)}, (FILES, "")),
    (VIDEO, {"engine": "ISM"}, (GE_11, "GE-Proton11-3")),  # the files cannot be used
    (START, {"engine": "ISM"}, (GRAPHICS, "")),
    (CRASH, {"engine": "ISM", "on": (GRAPHICS,), "files": Files(False, True, True)}, (FILES, "")),
    (VIDEO, {"tool": "GE-Proton11-3"}, (GE_10, "GE-Proton10-34")),
    (VIDEO, {"ran": ProtonUse("GE-Proton 11-3", False)}, (GE_10, "GE-Proton10-34")),
    (VIDEO, {"tools": (P9,)}, (GE_11, "missing")),
    (VIDEO, {"tools": (P9, Tool("Proton-GE Latest", "Proton-GE Latest", "GE-Proton11-9"))}, (GE_11, "Proton-GE Latest")),
    (VIDEO, {"tools": (P9,), "files": Files(True, True, True)}, None),  # Microsoft's files are there already
    (TEXT, {}, (LANGUAGE, "")),
    (TEXT, {"own": (LANGUAGE,)}, None),
    (START, {}, (LANGUAGE, "")),
    (START, {"japanese": False}, (GRAPHICS, "")),
    (START, {"possible": False}, (GE_11, "GE-Proton11-3")),
    (START, {"possible": False, "tools": (P9,)}, None),
    (PICTURE, {}, (GRAPHICS, "")),
    (CRASH, {}, (GRAPHICS, "")),
    (CRASH, {"engine": "FVP"}, (LANGUAGE, "")),
    (SLOW, {}, (GE_11, "GE-Proton11-3")),
    (SLOW, {"on": (GRAPHICS,)}, (NO_GRAPHICS, "")),
    (SLOW, {"tool": "GE-Proton11-3"}, (VALVE, "proton_9")),
    (SLOW, {"tool": "GE-Proton11-3", "tools": (GE11,)}, (GRAPHICS, "")),
    (SLOW, {"engine": "ExHibit"}, (GRAPHICS, "")),
    (SLOW, {"engine": "Flash Player"}, (GRAPHICS, "")),
    (SLOW, {"engine": "ExHibit", "on": (GRAPHICS,)}, (NO_GRAPHICS, "")),
])
def test_the_likeliest_fix_that_is_not_on_yet(problem, how, first):
    assert fix(problem, **how) == first


def test_unreadable_launch_options_leave_the_proton_version():
    assert game_fixes.next_fix(START, now()._replace(state=None), []).fix == GE_11


def test_what_did_not_help_is_not_tried_again_for_the_same_problem():
    tries = [Try(VIDEO, GE_11, NO), Try(VIDEO, GE_10, SKIPPED)]
    assert fix(VIDEO, tries) is None and fix(PICTURE, [*tries, Try(PICTURE, GRAPHICS, NO)]) == (GE_11, "GE-Proton11-3")


def test_the_older_graphics_mode_is_tried_first_or_last_for_slow_games():
    no = [Try(SLOW, GRAPHICS, NO)]
    assert fix(SLOW, no, engine="ExHibit") == (GE_11, "GE-Proton11-3")
    assert fix(SLOW, [Try(SLOW, GE_11, NO), Try(SLOW, VALVE, NO)]) == (GRAPHICS, "")
    assert fix(SLOW, [Try(SLOW, GE_11, NO), Try(SLOW, VALVE, NO), *no]) is None
    # A game that got quicker without it, or with it, is not asked to go back.
    assert fix(SLOW, [Try(SLOW, GE_11, NO), Try(SLOW, VALVE, NO), Try(SLOW, NO_GRAPHICS, YES)]) is None
    assert fix(SLOW, [Try(SLOW, GRAPHICS, PARTLY)], engine="ExHibit", on=(GRAPHICS,)) == (GE_11, "GE-Proton11-3")


def test_microsofts_files_are_the_last_resort_for_videos():
    tries, files = [Try(VIDEO, GE_11, NO), Try(VIDEO, GE_10, NO)], Files(False, True, True)
    assert fix(VIDEO, tries, files=files) == (FILES, "")
    assert fix(VIDEO, tries, files=files._replace(protontricks=False)) == (FILES, "missing")
    assert fix(VIDEO, tries, files=files._replace(possible=False)) is None
    assert fix(VIDEO, tries, files=files, tool="GE-Proton11-3") is None and fix(CRASH, tries, files=files) == (GRAPHICS, "")
    # The two would be in each other's way.
    helped = [Try(CRASH, GRAPHICS, NO), Try(CRASH, LANGUAGE, NO)]
    assert fix(CRASH, helped, files=Files(True, True, True)) is None


def test_kirikiri_games_get_microsofts_files_after_ge_proton_11():
    files = Files(False, True, True)
    assert fix(VIDEO, [Try(VIDEO, GE_11, NO)], engine="KiriKiri", files=files) == (FILES, "")
    assert fix(VIDEO, [Try(VIDEO, GE_11, NO), Try(VIDEO, FILES, NO)], engine="KiriKiri", files=files) is None


def test_another_version_comes_first_when_ge_proton_11_is_in_the_way_of_the_files():
    def first(problem=VIDEO, tries=(), engine="KiriKiri", tool="GE-Proton11-3", files=Files(False, True, True)):  # noqa: B008
        return game_fixes.other_proton_first(problem, now(engine, tool, files=files), tries)

    assert first() and first(engine="ISM") and first(CRASH, engine="ISM") and first(engine="")
    assert not first(CRASH) and not first(engine="CatSystem2") and not first(tool="proton_9") and not first(files=Files())
    assert not first(tries=[Try(VIDEO, FILES, SKIPPED)])
    helped = Try(CRASH, GE_11, YES, "GE-Proton11-3")
    assert not first(tries=[helped]) and first(tries=[helped._replace(tool="GE-Proton11-2")])


def test_the_guide_has_the_counts_the_order_came_from():
    text = (Path(__file__).parent.parent / "docs" / "video-fixes.csv").read_text(encoding="utf-8")
    plays = {(row["engine"], row["proton"], row["extra"]): int(row["games"]) for row in csv.DictReader(io.StringIO(text)) if row["result"] == "plays"}
    assert plays["KiriKiri", "GE-Proton 11", ""] == 11  # as fix_words says
    assert plays["KiriKiri", "GE-Proton 11", ""] > plays["KiriKiri", "GE-Proton 10", ""] < plays["KiriKiri", "Valve's Proton", "video files"]
    assert plays["CatSystem2", "GE-Proton 10", ""] and ("CatSystem2", "GE-Proton 11", "") not in plays


def test_a_fix_that_helped_is_never_taken_back_by_the_next():
    helped = Try(VIDEO, GE_10, YES, "GE-Proton10-34", "", "GE-Proton 10-34")
    tries = [helped, Try(CRASH, GRAPHICS, NO), Try(CRASH, LANGUAGE, NO)]
    assert fix(CRASH, tries, tool="GE-Proton10-34") is None
    assert fix(CRASH, tries, tool="proton_9") == (GE_11, "GE-Proton11-3")  # the user changed it since
    assert fix(SLOW, [Try(CRASH, GRAPHICS, PARTLY)], on=(GRAPHICS,)) == (GE_11, "GE-Proton11-3")
    assert fix(PICTURE, [Try(SLOW, NO_GRAPHICS, YES)]) == (GE_11, "GE-Proton11-3")


# ------------------------------------------------------------ what was tried


def test_notes_are_kept_for_each_game(tmp_path):
    first, other = Try(VIDEO, GE_11, TRYING, "GE-Proton11-3", "proton_9", "GE-Proton 11-3"), Try(TEXT, LANGUAGE, NO)
    game_fixes.note(APP_ID, first, tmp_path)
    game_fixes.note(APP_ID, other, tmp_path)
    assert game_fixes.on_trial(game_fixes.tries(APP_ID, tmp_path)) == first
    game_fixes.note(APP_ID, first._replace(said=YES), tmp_path)
    assert game_fixes.tries(APP_ID, tmp_path) == [other, first._replace(said=YES)] and game_fixes.tries("900002", tmp_path) == []
    game_fixes.forget(APP_ID, VIDEO, share_dir=tmp_path)  # one that helped stays
    game_fixes.forget(APP_ID, TEXT, share_dir=tmp_path)
    assert [one.fix for one in game_fixes.tries(APP_ID, tmp_path)] == [GE_11]
    game_fixes.forget(APP_ID, VIDEO, GE_11, tmp_path)
    assert json.loads((tmp_path / game_fixes.NOTES_FILE).read_text()) == {}


@pytest.mark.parametrize("notes", [
    "", "[]", "{", json.dumps({APP_ID: 3}), json.dumps({APP_ID: [3, {"problem": "video"}, {"problem": "x", "fix": "y"}, {"problem": "video", "fix": 1}]}),
])
def test_damaged_notes_count_as_none(tmp_path, notes):
    (tmp_path / game_fixes.NOTES_FILE).write_text(notes)
    assert game_fixes.tries(APP_ID, tmp_path) == []
    game_fixes.note(APP_ID, Try(TEXT, LANGUAGE), tmp_path)
    assert game_fixes.tries(APP_ID, tmp_path) == [Try(TEXT, LANGUAGE)]


# ------------------------------------------------------------ the pages


@pytest.fixture
def app(steam_question_answered, steam, monkeypatch):  # noqa: F811
    monkeypatch.setattr(fix_panel, "PAUSE_SECONDS", 0)
    add_build(steam, "GE-Proton11-3", "GE-Proton11-3")
    with open_window() as window:
        window.steam_scanner.get_steam_root = lambda: steam
        window.played = []
        window.run_play = lambda app_id, _game: window.played.append(app_id)
        yield window


def open_game(app, tmp_path, steam, engine="KiriKiri", **more):  # noqa: F811
    game = {**make_game(tmp_path, vn_info={"engine": engine}), "library_path": str(steam), **more}
    app._selected_app_id, app._selected_game, app._selected_status = APP_ID, game, game["status_info"]
    app._mount_game_page()
    return known(app)


def known(app):
    pump(app, lambda: app._game_page.running_looked_up.is_set())
    return app._game_page


def word(app):
    return app._game_page._strip.word.cget("text")


def shown(app):
    return "\n".join(texts(app._game_page))


def begin(app):
    app._game_page._find_fix()
    app.update()


def answer(app, value, then):
    panel = app._game_page._confirm
    panel.choose(value)
    pump(app, lambda: app._game_page._confirm is not panel and word(app).startswith(then))


def test_a_fix_that_helps_is_kept_and_shown(app, tmp_path, steam):  # noqa: F811
    page = open_game(app, tmp_path, steam)
    begin(app)
    assert word(app) == "What goes wrong?" and all(problem.name in shown(app) for problem in fix_flow.PROBLEMS.values())
    answer(app, VIDEO, "Try GE-Proton 11-3")
    assert "only one was a failure" in shown(app) and proton_choice.MADE_FOR_LINUX in shown(app) and mapping(steam).get(APP_ID) is None
    answer(app, "yes", "Ready to try")
    assert mapping(steam)[APP_ID] == "GE-Proton11-3"
    answer(app, "play", "Did that help?")
    assert app.played == [APP_ID]
    page._confirm.choose("later")
    page = known(app)
    assert page._confirm is None and "You tried GE-Proton 11-3 because of the videos. Did it help?" in shown(app)
    assert "1 fix on" in shown(app) and "Runs with GE-Proton 11-3." in shown(app)
    begin(app)
    answer(app, "yes", "Fixed")
    page._confirm.choose("done")
    known(app)
    assert "Did it help?" not in shown(app) and "1 fix on" in shown(app) and "is fixed" in footer(app)
    begin(app)
    assert word(app) == "What broke?" and "Fixed with GE-Proton 11-3" in shown(app)


def test_one_that_does_not_help_is_undone_and_the_next_one_comes(app, tmp_path, steam):  # noqa: F811
    user_sets(steam, {APP_ID: "proton_9"})
    open_game(app, tmp_path, steam, "Unity")
    for value, then in ((None, "What"), (VIDEO, "Try GE-Proton 11"), ("yes", "Ready"), ("play", "Did"), ("no", "Try GE-Proton 10")):
        begin(app) if value is None else answer(app, value, then)
    assert mapping(steam)[APP_ID] == "proton_9" and "GE-Proton 11-3 didn't help, so Proton 9.0 is back." in shown(app)
    assert "Didn't help, undone" in shown(app)
    answer(app, "skip", "No fix left")
    assert mapping(steam)[APP_ID] == "proton_9" and "GE-Proton 11-3, GE-Proton 10-34" in shown(app)
    answer(app, "again", "Try GE-Proton 11")


def test_two_fixes_can_be_on_together(app, tmp_path, steam):  # noqa: F811
    open_game(app, tmp_path, steam)
    begin(app)
    for value, then in (
        (VIDEO, "Try"), ("yes", "Ready"), ("play", "Did"), ("partly", "What is still wrong?"), (CRASH, "Try older graphics"), ("yes", "Ready"),
    ):
        answer(app, value, then)
    assert mapping(steam)[APP_ID] == "GE-Proton11-3" and game_starter.settings(APP_ID) == SETS[GRAPHICS]
    assert "furokuya-launch" in options(steam)
    for value, then in (("play", "Did"), ("no", "Try Japanese")):
        answer(app, value, then)
    assert game_starter.settings(APP_ID) == {} and mapping(steam)[APP_ID] == "GE-Proton11-3"
    assert "The older graphics mode didn't help, so it is off again." in shown(app) and "GE-Proton 11-3 stays on." in shown(app)


def test_undo_before_playing_leaves_no_trace(app, tmp_path, steam):  # noqa: F811
    open_game(app, tmp_path, steam)
    begin(app)
    for value, then in ((TEXT, "Try Japanese"), ("yes", "Ready"), ("undo", "What goes wrong?")):
        answer(app, value, then)
    assert game_starter.settings(APP_ID) == {} and game_fixes.tries(APP_ID) == [] and options(steam) == "gamemoderun %command%"


def test_a_version_the_user_chose_meanwhile_is_not_undone(app, tmp_path, steam):  # noqa: F811
    open_game(app, tmp_path, steam, "Unity")
    game_fixes.note(APP_ID, Try(VIDEO, GE_11, TRYING, "GE-Proton11-3", "proton_9", "GE-Proton 11-3"))
    user_sets(steam, {APP_ID: "proton_experimental"})
    begin(app)
    answer(app, "no", "Try GE-Proton 10")
    assert mapping(steam)[APP_ID] == "proton_experimental"


def test_the_newer_graphics_mode_goes_and_comes_back(app, tmp_path, steam):  # noqa: F811
    game_starter.change(APP_ID, SETS[GRAPHICS])
    write_options(steam, f'"{game_starter.path()}" %command%')
    open_game(app, tmp_path, steam)
    begin(app)
    for value, then in ((SLOW, "Try newer graphics"), ("yes", "Ready"), ("play", "Did")):
        answer(app, value, then)
    assert game_starter.settings(APP_ID) == {}
    answer(app, "no", "Try GE-Proton 11")
    assert game_starter.settings(APP_ID) == SETS[GRAPHICS]


def test_a_missing_version_leads_to_protonplus(app, tmp_path, root, monkeypatch):  # noqa: F811
    opened = []
    monkeypatch.setattr(fix_flow, "open_link", lambda _app, address: opened.append(address))
    for part in sorted((root / "compatibilitytools.d" / "GE-Proton11-3").iterdir()):
        part.unlink()
    open_game(app, tmp_path, root, "Unity")
    begin(app)
    answer(app, VIDEO, "GE-Proton 11 is missing")
    answer(app, "get", "GE-Proton 11 is missing")
    assert opened == [fix_flow.PROTONPLUS]
    answer(app, "skip", "Try GE-Proton 10-34")


@pytest.mark.parametrize("more, address", [({}, f"app/{APP_ID}"), ({"is_non_steam": True}, "search?q=Sample%20VN")])
def test_nothing_left_leads_to_other_players(app, tmp_path, steam, monkeypatch, more, address):  # noqa: F811
    opened = []
    monkeypatch.setattr(fix_flow, "open_link", lambda _app, link: opened.append(link))
    monkeypatch.setattr(fix_flow, "unsupported_reason", lambda _root: "no")
    monkeypatch.setattr(game_starter, "read_launch_options", lambda *_a, **_kw: "")
    open_game(app, tmp_path, steam, **more)
    begin(app)
    answer(app, TEXT, "No fix left")
    assert "another font" in shown(app) and "Flatpak" in shown(app) and "Start over" not in shown(app)
    answer(app, "db", "No fix left")
    assert opened == [f"https://www.protondb.com/{address}"]


def test_in_game_mode_it_waits_for_steam_and_can_be_called_off(app, tmp_path, steam, monkeypatch):  # noqa: F811
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    monkeypatch.setattr(steam_live, "connect", lambda: None)
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: True)
    open_game(app, tmp_path, steam)
    begin(app)
    for value, then in ((VIDEO, "Try"), ("yes", "Waiting for Steam")):
        answer(app, value, then)
    assert steam_guard.pending_proton(APP_ID) == "GE-Proton11-3"
    answer(app, "stop", "What goes wrong?")
    assert steam_guard.load_pending() == [] and game_fixes.tries(APP_ID) == []


def test_a_no_to_closing_steam_leads_back_to_the_advice(app, tmp_path, steam, monkeypatch):  # noqa: F811
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    monkeypatch.setattr(steam_live, "connect", lambda: None)
    open_game(app, tmp_path, steam)
    begin(app)
    answer(app, VIDEO, "Try")
    app._game_page._confirm.choose("yes")
    pump(app, lambda: open_dialogs(app))
    open_dialogs(app)[-1].choose(False)
    app.update()
    assert word(app).startswith("Try GE-Proton 11") and not app._game_page._confirm.locked and game_fixes.tries(APP_ID) == []


def test_the_pad_goes_through_it(app, tmp_path, steam):  # noqa: F811
    page = open_game(app, tmp_path, steam)
    begin(app)
    assert page.hints() == [("A", "Videos"), ("B", "Cancel")]
    app._handle_pad_action(ACTION_RIGHT)
    assert page.hints()[0] == ("A", "Text")
    app._handle_pad_action(ACTION_DOWN)
    app._handle_pad_action(ACTION_DOWN)
    assert page.hints()[0] == ("A", "Advanced settings")
    app._handle_pad_action(ACTION_SELECT)
    app.update()
    assert page._confirm is None and open_overlays(app)[-1].title == "Advanced settings"


def test_back_is_always_a_way_out(app, tmp_path, steam, monkeypatch):  # noqa: F811
    page = open_game(app, tmp_path, steam)
    begin(app)
    monkeypatch.setattr(fix_flow, "look", lambda *_a: 1 / 0)
    page._confirm.choose(VIDEO)
    pump(app, lambda: page._confirm is None)
    assert "could not read" in footer(app)
    begin(app)
    page._confirm.locked = True
    app._handle_pad_action(ACTION_BACK)
    assert page._confirm is None and page._btn_hide.winfo_manager() == "place"


def test_a_press_right_after_the_last_one_does_nothing(app, tmp_path, steam, monkeypatch):  # noqa: F811
    monkeypatch.setattr(fix_panel, "PAUSE_SECONDS", 60)
    page = open_game(app, tmp_path, steam)
    begin(app)
    page._confirm.choose(VIDEO)
    assert not page._confirm.locked


@pytest.mark.parametrize("size", ["1280x800", "1000x610"])
def test_every_panel_fits(app, tmp_path, steam, size):  # noqa: F811
    app.geometry(size)
    open_game(app, tmp_path, steam)
    page = app._open_game_page(APP_ID, app._selected_game, app._selected_status)
    pump(app, page.running_looked_up.is_set)

    def fits():
        view = page._confirm.frame._parent_canvas
        pump(app, lambda: view.winfo_height() > 1)
        assert page._confirm.frame.winfo_reqheight() <= view.winfo_height(), word(app)
        return True

    begin(app)
    assert fits()
    for value, then in ((CRASH, "Try"), ("yes", "Ready"), ("play", "Did")):
        answer(app, value, then)
        assert fits(), value


# ------------------------------------------------------------ all of them


def test_all_fixes_are_undone_and_the_users_own_stay(app, tmp_path, steam):  # noqa: F811
    user_sets(steam, {APP_ID: "proton_9"})
    open_game(app, tmp_path, steam)
    begin(app)
    for value, then in ((VIDEO, "Try"), ("yes", "Ready"), ("play", "Did"), ("yes", "Fixed")):
        answer(app, value, then)
    for what in SETS:
        game_starter.change(APP_ID, SETS[what])
    write_options(steam, f'gamemoderun "{game_starter.path()}" %command%')
    app._game_page._confirm.choose("done")
    assert "3 fixes on" in "\n".join(texts(known(app)))
    begin(app)
    app._game_page._confirm.choose("undo")
    page = open_overlays(app)[-1]
    pump(app, lambda: page.found is not None)
    assert page.focused().name == "cancel" and "Afterwards: Proton 9.0" in texts(page.scrim) and "Now: GE-Proton 11-3" in texts(page.scrim)
    page.undo()
    pump(app, lambda: "before the first fix" in footer(app))
    assert mapping(steam)[APP_ID] == "proton_9" and options(steam) == "gamemoderun %command%"
    assert game_starter.settings(APP_ID) == {} and game_fixes.tries(APP_ID) == []
    assert "on" not in known(app)._fixes_note.winfo_manager()


def test_without_a_fix_there_is_nothing_to_undo(app, tmp_path, steam):  # noqa: F811
    open_game(app, tmp_path, steam)
    undo_fixes.show(app, APP_ID, app._selected_game)
    page = open_overlays(app)[-1]
    pump(app, lambda: page.found is not None)
    assert undo_fixes.NOTHING in texts(page.scrim) and [item.name for item in page.buttons] == ["cancel"]


def test_every_problem_and_fix_has_words():
    assert set(fix_flow.PROBLEMS) == set(PROBLEMS)
    assert {fix for problem in PROBLEMS for fix in game_fixes.order(problem)} <= set(fix_flow.FIXES)
