"""The page of a game: progress while Furokuya patches, and the questions it asks in its strip."""

import threading
from unittest.mock import MagicMock, patch

import customtkinter as ctk
import pytest

from tests._window import APP_ID, body, footer, make_game, only_dialog, open_window, pump, show_library
from furokuya.controller_manager import ACTION_BACK, ACTION_DOWN, ACTION_LEFT, ACTION_RIGHT, ACTION_SELECT, ACTION_UP
from furokuya.gui import dialogs, fix_flow, furoko
from furokuya.gui.look import first_lines, wrapped
from furokuya.gui.page_layout import BANNER_MIN, MAX_ACTIONS, MAX_STORY, page_layout
from furokuya.gui.patch_run import STEPS, PatchRun
from furokuya.steamos_helper import SteamOSHelper
from furokuya.types import (
    PATCH_APPLY,
    PATCH_BACK_UP,
    PATCH_PUT_IN_PLACE,
    Progress,
    file_progress,
)

OTHER = "900002"


@pytest.fixture
def app(temp_config_dir):
    with open_window() as window:
        yield window


def settle(app):
    for _ in range(8):
        app.update()


def open_page(app, tmp_path, word="Ready", **status):
    games = {APP_ID: make_game(tmp_path, word=word, **status), OTHER: make_game(tmp_path, OTHER, "Other VN")}
    show_library(app, games)
    page = app.open_game_detail(APP_ID, games[APP_ID])
    settle(app)
    return page


def press(app, *actions):
    for action in actions:
        app._handle_controller_action(action)
        app.update()


# ------------------------------------------------------------ sizes


@pytest.mark.parametrize("width", [760, 800, 1000, 1149, 1150, 1280, 1920, 3840])
@pytest.mark.parametrize("height", [480, 610, 756, 1040, 2000])
def test_the_columns_and_the_picture_fit_the_page(width, height):
    layout = page_layout(width, height)
    assert layout.margin + layout.story < layout.actions_at
    assert layout.actions_at + layout.actions + layout.margin == width
    assert 0 < layout.story <= MAX_STORY and layout.actions <= MAX_ACTIONS
    for below in (0, layout.line, 3 * layout.line):
        assert BANNER_MIN <= layout.banner(below) <= max(BANNER_MIN, width * 0.3 + 1)
    assert layout.banner(0, choosing=True) <= layout.banner(0)


# ------------------------------------------------------------ texts that have to fit


@pytest.mark.parametrize("text", ["A long story about a town. " * 30, "長い話" * 100, "One.\n\nTwo. " * 20])
def test_a_text_is_cut_where_its_lines_end(app, text):
    font = ctk.CTkFont(size=16)
    assert all(font.measure(line) <= 300 for line in wrapped(font, text, 300))
    short = first_lines(font, text, 300, 4)
    assert short.endswith("…") and len(short) < len(text) and len(wrapped(font, short, 300)) <= 4
    assert first_lines(font, "Short.", 300, 4) == "Short."


# ------------------------------------------------------------ how far a patch is, in words


def test_a_run_counts_the_files_of_its_step():
    run = PatchRun(APP_ID, "Sample VN")
    assert (run.share, run.percent, run.count) == (-1.0, "", "This can take a while")
    run.hear(Progress("x", PATCH_BACK_UP))
    run.hear(Progress("x", done=1240, total=3260))
    assert (run.step_text, run.now, run.count, run.percent) == (
        "Step 3 of 4", "Saving a backup", "1,240 of 3,260 files", "38%"
    )
    assert run.in_one_line() == "Patching Sample VN: step 3 of 4, 1,240 of 3,260 files."
    run.hear(Progress("x", PATCH_PUT_IN_PLACE))  # the count was that of the step before
    assert run.share == -1.0 and run.in_one_line() == "Patching Sample VN: step 4 of 4."
    run.ended = True
    assert (run.share, run.percent, run.count, run.now) == (1.0, "100%", "Done", "Checking the game")


def test_an_installer_says_nothing_about_its_progress():
    run = PatchRun(APP_ID, "Sample VN", has_installer=True)
    assert run.count == "This can take a while"
    run.hear(Progress("x", PATCH_APPLY))
    assert run.count == "The installer doesn't say how far it is"


@pytest.mark.parametrize("total, lines", [(0, 0), (1, 1), (7, 7), (3260, 51), (100_000, 1000)])
def test_the_count_is_logged_often_enough_but_not_for_each_file(total, lines):
    logged = []
    count = file_progress(logged.append, "Copying", total)
    for done in range(1, total + 1):
        count(done)
    assert len(logged) == lines
    if total:
        assert (logged[-1].done, logged[-1].total) == (total, total)
        assert logged[-1] == f"Copying: {total} of {total} files"


# ------------------------------------------------------------ the page while Furokuya patches


class FakePatch:
    """Stands in for the service. The test tells what it logs, and when and how it ends."""

    def __init__(self):
        self.result = {"success": True, "logs": []}
        self.log = None
        self.running, self.go_on = threading.Event(), threading.Event()

    def __call__(self, _app_id, log_callback=None, **_options):
        self.log = log_callback
        self.running.set()
        assert self.go_on.wait(20)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


@pytest.fixture
def patching(app, monkeypatch):
    job = FakePatch()
    monkeypatch.setattr(app.service, "apply_patch", job)
    yield job
    job.go_on.set()
    pump(app, lambda: not app._mutation_in_flight)


def start(app, patching, **patch_data):
    app.run_patch(app._selected_game, {"steam_app_id": APP_ID, "actions": [], **patch_data})
    pump(app, patching.running.is_set)
    settle(app)
    return app._game_page


def say(app, patching, *line, **numbers):
    patching.log(Progress(*line, **numbers))
    app._process_gui_queue()
    settle(app)


def shown_strip(page):
    strip = page._strip
    return [label.cget("text") for label in (strip.word, *strip.lines, strip._count, strip._percent)]


def strip_words(page):
    """The strip when it does not show the progress."""
    return [label.cget("text") for label in (page._strip.word, *page._strip.lines)]


def bold_steps(page):
    """The step that stands out: the one that runs now."""
    labels = [child for row in page._steps._rows.winfo_children() for child in row.winfo_children() if isinstance(child, ctk.CTkLabel)]
    return [label.cget("text") for label in labels if label.cget("font").cget("weight") == "bold"]


def test_the_page_shows_how_far_the_patch_is(app, tmp_path, patching):
    open_page(app, tmp_path)
    page = start(app, patching)
    assert shown_strip(page) == ["Patching", "Step 1 of 4", "Getting the patch ready", "This can take a while", ""]
    assert page._strip.bar.cget("mode") == "indeterminate" and bold_steps(page) == [STEPS[0]]
    assert page._action_buttons == [] and page.hints() == [("B", "Back to library")]

    say(app, patching, "Copying the game", PATCH_APPLY)
    say(app, patching, "Copying", done=815, total=3260)
    assert shown_strip(page) == ["Patching", "Step 2 of 4", "Applying the patch", "815 of 3,260 files", "25%"]
    assert page._strip.bar.cget("mode") == "determinate" and page._strip.bar.get() == pytest.approx(0.25)
    assert bold_steps(page) == [STEPS[1]]

    say(app, patching, "Running the installer", PATCH_APPLY)  # nobody knows how long this takes
    assert page._strip.bar.cget("mode") == app.progress_bar.cget("mode") == "indeterminate"
    say(app, patching, "Putting it in place", PATCH_PUT_IN_PLACE)
    assert bold_steps(page) == [STEPS[3]] and app._game_page is page

    app._refresh_after_action = MagicMock()
    patching.go_on.set()
    pump(app, lambda: page.run.ended)
    settle(app)
    assert shown_strip(page) == ["Patching", "All 4 steps are done", "Checking the game", "Done", "100%"]
    assert bold_steps(page) == []
    app._populate_game_list({APP_ID: make_game(tmp_path, word="Patched")})  # what the scan after it finds
    settle(app)
    page = app._game_page
    assert app._patch_run is None and page._pose() == furoko.DONE
    assert strip_words(page) == ["All patched!", "3,260 files done.", "There is no backup of the original game."]
    assert page.hints()[0] == ("A", "Back to library") and ("B", "Back to library") not in page.hints()
    press(app, ACTION_SELECT)
    assert app._game_page is None
    page = app.open_game_detail(APP_ID, app._all_supported_games[APP_ID])  # it says that once
    assert page._strip.word.cget("text") == "Patched" and page._pose() is None
    assert [button.cget("text") for button in page._strip.buttons] == ["Play", "Re-apply"]


def test_a_game_that_is_not_patched_afterwards_is_not_called_patched(app, tmp_path, patching):
    open_page(app, tmp_path)
    page = start(app, patching)
    app._refresh_after_action = MagicMock()
    patching.go_on.set()
    pump(app, lambda: page.run.ended)
    app._populate_game_list({APP_ID: make_game(tmp_path, word="Ready")})
    settle(app)
    assert app._game_page._strip.word.cget("text") == "Ready to patch" and app._game_page._pose() is None


def test_lines_without_numbers_go_to_the_footer_as_before(app, tmp_path, patching):
    open_page(app, tmp_path)
    start(app, patching)
    patching.log("Extracting the archive")
    app._process_gui_queue()
    assert footer(app) == "Extracting the archive"


def test_the_footer_says_how_far_it_is_while_the_library_is_open(app, tmp_path, patching):
    open_page(app, tmp_path)
    page = start(app, patching)
    say(app, patching, "x", PATCH_BACK_UP)
    say(app, patching, "x", done=10, total=20)
    assert "Patching" not in footer(app)  # the page says it
    press(app, ACTION_BACK)
    assert app._game_page is None and not page.winfo_exists()
    say(app, patching, "x", done=12, total=20)
    assert footer(app) == "Patching Sample VN: step 3 of 4, 12 of 20 files."
    assert app.progress_bar.cget("mode") == "determinate" and app.progress_bar.get() == pytest.approx(0.6)
    # The page of another game does not claim it, and the one of this game shows it again.
    other = app.open_game_detail(OTHER, app._all_supported_games[OTHER])
    assert other.run is None
    say(app, patching, "x", done=14, total=20)
    assert footer(app) == "Patching Sample VN: step 3 of 4, 14 of 20 files."
    page = app.open_game_detail(APP_ID, app._all_supported_games[APP_ID])
    assert shown_strip(page) == ["Patching", "Step 3 of 4", "Saving a backup", "14 of 20 files", "70%"]


@pytest.mark.parametrize("result", [RuntimeError("The drive is full."), {"success": False, "error": "The drive is full."}])
def test_after_a_failed_patch_the_page_has_its_buttons_again(app, tmp_path, patching, result):
    open_page(app, tmp_path)
    page = start(app, patching)
    patching.result = result
    patching.go_on.set()
    pump(app, lambda: app._patch_run is None and not app._mutation_in_flight)
    settle(app)
    assert app._game_page is not page and app._game_page.run is None
    assert "Apply patch" in app._game_page.focus_place()[0]
    assert app.progress_bar.get() == 0
    # Its page says what happened, and nothing else does.
    page = app._game_page
    assert page._pose() == furoko.WORRIED and dialogs.open_dialogs(app) == [] and footer(app) == ""
    assert strip_words(page) == ["Patch failed", "The drive is full.", "Your game's files were not changed."]
    assert page.hints()[0] == ("A", "Show details")  # a press that comes late does not start it again
    press(app, ACTION_SELECT)
    assert "The drive is full." in body(only_dialog(app)) and "furokuya.log" in body(only_dialog(app))
    press(app, ACTION_BACK)
    patching.go_on.clear()
    patching.running.clear()
    app._rescan_pending = False
    page = app._game_page
    page._apply()
    pump(app, patching.running.is_set)
    settle(app)
    assert app._game_page._pose() == furoko.PATCHING


def test_a_failure_away_from_the_page_gets_a_dialog(app, tmp_path, patching):
    open_page(app, tmp_path)
    start(app, patching)
    press(app, ACTION_BACK)
    patching.result = RuntimeError("The drive is full.")
    patching.go_on.set()
    pump(app, lambda: app._patch_run is None and not app._mutation_in_flight)
    settle(app)
    assert "The drive is full." in body(only_dialog(app)) and "The drive is full." in footer(app)
    assert app._patch_result is None


def test_the_strip_says_no_more_than_furokuya_knows():
    run = PatchRun(APP_ID, "Sample VN", worked=False, problem="A file is damaged. 7z said: x\nMore.")
    assert run.result_lines(False) == ("A file is damaged.", "Your game's files were not changed.")
    run.hear(Progress("x", PATCH_PUT_IN_PLACE))
    assert run.result_lines(False)[1] == "The details say what happened to your game."
    run.problem = "word " * 60
    assert run.result_lines(False)[0].endswith("word…") and len(run.result_lines(False)[0]) <= 91
    done = PatchRun(APP_ID, "Sample VN", worked=True)
    assert done.result_lines(True) == ("The patch is in place.", "A backup is saved, so the patch can be undone.")


def test_a_patch_from_an_installer_says_so(app, tmp_path, patching):
    open_page(app, tmp_path)
    page = start(app, patching, actions=[{"type": "run_proton_executable", "source": "setup.exe"}])
    say(app, patching, "Running the installer", PATCH_APPLY)
    assert shown_strip(page)[3] == "The installer doesn't say how far it is"


# ------------------------------------------------------------ remove from Steam, asked in the strip


def open_shortcut(app, tmp_path):
    game = {**make_game(tmp_path, word="Clean"), "is_non_steam": True}
    show_library(app, {APP_ID: game})
    page = app.open_game_detail(APP_ID, game)
    settle(app)
    app.run_remove_non_steam = MagicMock()
    page._focused_btn_idx = page.focus_place()[0].index("Remove from Steam")
    press(app, ACTION_SELECT)
    return page


@pytest.mark.parametrize("game_mode, second", [(True, "it waits until Steam is closed."), (False, "Furokuya asks to exit it.")])
def test_remove_is_asked_in_the_strip(app, tmp_path, monkeypatch, game_mode, second):
    monkeypatch.setattr(SteamOSHelper, "is_game_mode", staticmethod(lambda: game_mode))
    page = open_shortcut(app, tmp_path)
    assert page._strip.word.cget("text") == "Remove from Steam?" and dialogs.open_dialogs(app) == []
    assert page._strip.lines[1].cget("text").endswith(second)
    assert page.hints() == [("A", "Keep it"), ("B", "Cancel")]
    press(app, ACTION_RIGHT)
    assert page.hints() == [("A", "Remove"), ("B", "Cancel")]
    press(app, ACTION_SELECT)
    app.run_remove_non_steam.assert_called_once()
    assert not page.confirming


@pytest.mark.parametrize("way", [[ACTION_SELECT], [ACTION_BACK], [ACTION_RIGHT, ACTION_LEFT, ACTION_SELECT], [ACTION_RIGHT, ACTION_BACK]])
def test_the_page_is_as_it_was_after_keep_it(app, tmp_path, way):
    page = open_shortcut(app, tmp_path)
    advanced = next(button for button in page._side_buttons if button._action_name == fix_flow.BUTTON)
    faded = advanced.cget("fg_color")
    press(app, *way)
    app.run_remove_non_steam.assert_not_called()
    assert app._game_page is page and page._strip.word.cget("text") == "No patch known"
    assert advanced.cget("fg_color") != faded
    names, index = page.focus_place()
    assert names[index] == "Remove from Steam" and app._focused_zone == "DETAIL"


def test_behind_the_question_no_button_takes_a_click(app, tmp_path):
    page = open_shortcut(app, tmp_path)
    for button in page._side_buttons:
        if button is not page.switch_luna_steam:
            button.invoke()
    assert app._game_page is page and page.confirming and dialogs.open_dialogs(app) == []
    page._strip.buttons[1].invoke()  # the ones of the question do
    app.run_remove_non_steam.assert_called_once()


def test_library_works_behind_the_question_and_cancels_it(app, tmp_path):
    page = open_shortcut(app, tmp_path)
    page._back.invoke()
    assert app._game_page is None and app._modal_controller_stack == [] and app._focused_zone == "LIBRARY"
    app.run_remove_non_steam.assert_not_called()


def test_library_works_behind_the_covers(app, tmp_path):
    answers = []
    page = open_shortcut(app, tmp_path)
    page._close_confirm()
    page.choose_by_cover("Which game?", ["One", "Two"], [("Sample VN", APP_ID), ("None", "")], APP_ID, answers.append)
    page._back.invoke()
    assert answers == [None] and app._game_page is None and app._modal_controller_stack == []


def test_leaving_the_page_ends_the_question(app, tmp_path):
    open_shortcut(app, tmp_path)
    app._close_game_page()
    assert app._modal_controller_stack == [] and app._focused_zone == "LIBRARY"
    app.run_remove_non_steam.assert_not_called()


# ------------------------------------------------------------ everything with the gamepad alone


def test_the_whole_page_works_with_the_gamepad(app, tmp_path):
    """From a card of the library through every button of the page and back, without a mouse."""
    question = {
        "patch": "p", "name": "Sample patch.zip", "answer": None,
        "candidates": [{"app_id": APP_ID, "name": "Sample VN"}, {"app_id": OTHER, "name": "Other VN"}],
    }
    game = make_game(tmp_path, word="Missing", has_clean_backup=True, vn_info={"vn_id": "v1", "description": "A story. " * 200})
    show_library(app, {APP_ID: game})
    app.repo.questions_for = lambda _app_id: [question]
    app.repo.choose_patch_game = MagicMock(return_value=True)
    for name in ("run_patch", "run_rollback", "run_custom_artwork", "run_steam_restore"):
        setattr(app, name, MagicMock())
    press(app, ACTION_SELECT)
    page = app._game_page
    pump(app, page.luna_state_ready.is_set)
    settle(app)

    def go_to(name):
        """Moves like a person would: up to the top, then down and right until the ring is there."""
        press(app, *[ACTION_UP] * 12)
        for _ in range(30):
            names, index = page.focus_place()
            if names[index] == name:
                focused = page._action_buttons[index]
                assert getattr(focused, "_focus_ring", focused).cget("border_width") > 0
                assert page.hints()[0][0] == "A"
                return
            press(app, ACTION_RIGHT)
        pytest.fail(f"the pad does not reach {name}")

    with patch("furokuya.gui.views.game_detail_view.open_link") as opened:
        go_to("Open on VNDB")
        press(app, ACTION_SELECT)
        opened.assert_called_once()
    for name, runner in (("Restore backup", app.run_rollback), ("Restore via Steam", app.run_steam_restore)):
        go_to(name)
        press(app, ACTION_SELECT, ACTION_SELECT)  # it asks, and the focus is on Cancel
        runner.assert_not_called()
        press(app, ACTION_SELECT, ACTION_RIGHT, ACTION_SELECT)
        runner.assert_called_once()
    go_to("Artwork")
    press(app, ACTION_SELECT)
    app.run_custom_artwork.assert_called_once()
    go_to("synopsis")
    press(app, ACTION_SELECT)
    assert page._synopsis_expanded and page.hints()[0] == ("A", "Show less")
    press(app, ACTION_SELECT)
    go_to("Details")
    press(app, ACTION_SELECT)
    assert page.hints()[0] == ("A", "Hide details")
    press(app, ACTION_SELECT)

    go_to("question p")
    press(app, ACTION_SELECT, ACTION_RIGHT, ACTION_RIGHT, ACTION_LEFT, ACTION_UP, ACTION_SELECT)  # the strip: Cancel
    app.repo.choose_patch_game.assert_not_called()
    press(app, ACTION_SELECT, ACTION_DOWN, ACTION_RIGHT, ACTION_SELECT)
    pump(app, lambda: app.repo.choose_patch_game.called)
    assert app.repo.choose_patch_game.call_args.args == ("p", OTHER)
    pump(app, lambda: not app._scan_running)
    press(app, ACTION_BACK)
    assert app._game_page is None and app._focused_zone == "LIBRARY"
