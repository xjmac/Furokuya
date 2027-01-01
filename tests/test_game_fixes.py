"""What is tried when a game does not run right, and in which order."""

import csv
import io
import json
from pathlib import Path

import pytest

from tests._games import APP_ID
from furokuya import game_fixes
from furokuya.game_fixes import (
    CRASH,
    FILES,
    GE_10,
    GE_11,
    NO,
    NO_GRAPHICS,
    PARTLY,
    PICTURE,
    SKIPPED,
    SLOW,
    START,
    TEXT,
    TRYING,
    VALVE,
    VIDEO,
    YES,
    Files,
    Now,
    Try,
)
from furokuya.game_starter import GRAPHICS, LANGUAGE, State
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
