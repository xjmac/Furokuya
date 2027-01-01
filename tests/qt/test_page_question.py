"""A question on the page of a game, the page under Settings, and what it says about copies on the drive."""

import errno
import os
import threading
from pathlib import Path

import pytest

from furokuya import left_copies
from furokuya.backup_manager import BackupManager
from furokuya.controller_manager import ACTION_BACK, ACTION_RIGHT, ACTION_SELECT
from furokuya.qt import game_page
from furokuya.qt.dialogs import open_dialogs
from furokuya.qt.patch_run import PatchRun
from furokuya.types import PATCH_APPLY, PATCH_BACK_UP, PATCH_GET_READY, PATCH_PUT_IN_PLACE, Progress
from tests._games import apply, make_game, make_patch
from tests.qt.helpers import click, find, resize, wait_until
from tests.qt.test_game_page import ONE, TWO, change, game, host, pressed, settle, show, status  # noqa: F401
from tests.qt.test_patching import press

REAL_COPIES = left_copies.find_left_copies


def patched(host):  # noqa: F811
    return show(host, ONE, status_word="Patched", is_patched=True, has_clean_backup=True)


def without_it(host):  # noqa: F811
    return {key: value for key, value in host._all_supported_games.items() if key != ONE}


# -- the question


def test_nothing_behind_the_question_can_be_clicked(host):  # noqa: F811
    page = patched(host)
    behind = [find(host.box, name) for name in ("gameBack", "game Re-apply", "game details")]
    page._press("Re-apply")
    for button in behind:
        click(button)
    assert host.pages.gameOpen and page.view.value("left") == "story"
    assert [dialog.title for dialog in open_dialogs(host)] == ["Re-apply patch"] and host.seen == []


def test_a_second_question_takes_the_place_of_the_first(host):  # noqa: F811
    page = patched(host)
    page._press("Re-apply")
    page._ask_restore()
    assert [dialog.title for dialog in open_dialogs(host)] == ["Restore backup"]
    host.dialogs.top().press("Restore")
    assert pressed(host) == ["run_rollback"] and host.dialogs.top() is None and not page.confirming


def test_with_settings_open_the_question_is_the_one_you_see(host, monkeypatch):  # noqa: F811
    monkeypatch.setattr(host.library, "refresh_data", lambda **_kw: None)  # the button in Settings that gets the press
    page = patched(host)
    page._press("Re-apply")
    host._open_settings()
    tab = find(host.box, "settingsPage")
    assert tab is not None and host.dialogs.top().title == "Re-apply patch"
    press(host, ACTION_BACK)
    assert not page.confirming and host._settings_page is not None
    press(host, ACTION_RIGHT, ACTION_SELECT)
    assert host.seen == []


def test_leaving_the_page_takes_the_question_away(host):  # noqa: F811
    patched(host)._press("Re-apply")
    host.pages.closeGame()
    assert host.dialogs.top() is None and host.input.zone == "LIBRARY" and host.seen == []


def test_a_resize_keeps_the_question(host):  # noqa: F811
    page = patched(host)
    page.focus_index = page._names().index("Re-apply")
    page.press_focused()
    dialog = host.dialogs.top()
    resize(host.box, 1000, 610)
    assert host.dialogs.top() is dialog and page.confirming
    press(host, ACTION_BACK)
    assert host.input.zone == "DETAIL" and page.focused_name() == "Re-apply"


def test_what_was_looked_up_meanwhile_waits_for_the_answer(host, monkeypatch):  # noqa: F811
    go = threading.Event()
    found = [left_copies.LeftCopies("An older copy", "It can go.", "In /home/deck/Games", 1, 2048)]
    monkeypatch.setattr(game_page, "find_left_copies", lambda _path: found if go.wait(20) else [])
    page = patched(host)
    page._press("Re-apply")
    go.set()
    wait_until(lambda: page._after_answer or page._left_copies)
    press(host, ACTION_BACK)
    wait_until(lambda: page._left_copies == found)
    assert [row["key"] for row in page._models["lines"].rows] == ["copies"] and host.seen == []


# -- what has the focus after news


@pytest.mark.parametrize("was_on", ["Re-apply", "Restore backup"])
def test_the_focus_never_lands_on_apply_by_itself(host, was_on):  # noqa: F811
    page = patched(host)
    page.focus_index = page._names().index(was_on)
    change(host, ONE, status("Ready"))
    assert "Apply patch" in page._names() and page.focused_name() not in game_page.AT_ONCE
    press(host, ACTION_SELECT)
    assert "run_patch" not in pressed(host)


def test_the_focus_stays_on_the_same_action(host):  # noqa: F811
    page = patched(host)
    page.focus_index = page._names().index("Artwork")
    change(host, ONE, status("Ready"))  # one button less above it
    assert page.focused_name() == "Artwork"
    resize(host.box, 1000, 610)
    assert page.focused_name() == "Artwork"


# -- the game is gone, or only not shown


def test_settings_stay_in_front_when_the_page_behind_them_closes(host):  # noqa: F811
    show(host)
    host._open_settings()
    host.library.show_scan_result(without_it(host))
    assert not host.pages.gameOpen and host._settings_page is not None and host.pages.zone == "SETTINGS"
    press(host, ACTION_BACK)
    assert host._settings_page is None and host.input.zone == "LIBRARY" and host.input.focusName in without_it(host)


def test_the_page_stays_when_the_game_is_only_not_shown(host, monkeypatch):  # noqa: F811
    show(host)
    host.shell.selectFilter("missing")
    assert ONE not in host.library.shown.ids() and host.pages.gameOpen
    others = without_it(host)
    host._all_supported_games = {}
    host.library.show_saved_library(others)  # the scan is not over
    assert host.pages.gameOpen
    monkeypatch.setattr(host.repo, "smb_offline", True, raising=False)
    host.library.show_scan_result(others)
    assert host.pages.gameOpen


# -- copies on the drive


@pytest.fixture
def real(host, tmp_path, monkeypatch):  # noqa: F811
    """The page of a game that is really on the disk."""
    monkeypatch.setattr(game_page, "find_left_copies", REAL_COPIES)
    folder = make_game(tmp_path)

    def opened():
        info = host.library.compute_status(ONE, {"name": "Sample VN", "path": str(folder), "steam_app_id": ONE, "is_installed": True})
        host._all_supported_games[ONE] = {**game(ONE, "Sample VN", info), "path": str(folder)}
        found = threading.Event()
        shown = game_page.GamePage._show_left_copies
        monkeypatch.setattr(
            game_page.GamePage, "_show_left_copies", lambda self, copies: (shown(self, copies), found.set())
        )
        page = show(host)
        wait_until(found.is_set)
        return page

    host.folder, host.opened = folder, opened
    return host


def lines(page) -> list:
    return [(row["line"], row["button"]["text"] if row["button"] else "") for row in page._models["lines"].rows]


def unreadable(monkeypatch, folder: Path) -> None:
    real_listdir = os.listdir

    def listdir(path="."):
        if Path(path) == folder:
            raise OSError(errno.EIO, "Input/output error", str(path))
        return real_listdir(path)

    monkeypatch.setattr(os, "listdir", listdir)


def test_the_page_says_that_the_backup_cannot_be_read(real, monkeypatch):
    BackupManager.create_backup(real.folder, ONE, "Sample VN")
    assert lines(real.opened()) == []
    real.pages.closeGame()
    unreadable(monkeypatch, real.folder / ".backup")
    ((text, _button),) = lines(real.opened())
    assert "cannot read the backup" in text


def test_a_folder_that_cannot_be_read_does_not_break_the_page(real, monkeypatch):
    (real.folder / BackupManager.MOVED_ASIDE_DIR_NAME).mkdir()
    unreadable(monkeypatch, real.folder / BackupManager.MOVED_ASIDE_DIR_NAME)
    assert lines(real.opened()) == []


def test_the_page_lists_moved_files_and_kept_copies_with_their_size(real):
    for index in range(1, 7):
        aside = real.folder / BackupManager.MOVED_ASIDE_DIR_NAME / f"2026010{index}_000000" / "sub"
        aside.mkdir(parents=True)
        (aside / "mod.dat").write_bytes(b"M" * 1024 * index)
    copy = real.folder.with_name(".SampleVN.furokuya-old-kept-20260102_030405")
    copy.mkdir()
    (copy / "game.exe").write_bytes(b"K" * 3 * 1024 * 1024)
    page = real.opened()
    assert lines(page) == [("Seven older copies of this game's files take up 3.0 MB.", "What are they?")]
    page._press("copies")
    kept, moved = page.view.value("copies")
    assert (kept["title"], kept["size"]) == ("An earlier copy of the whole game", "3.0 MB")
    assert (moved["title"], moved["size"]) == ("Files moved out of the way", "21.0 KB")
    assert "check them before you delete it" in kept["text"]
    assert kept["where"] == ".SampleVN.furokuya-old-kept-20260102_030405, next to the game's folder"
    assert moved["where"].startswith(
        ".furokuya-moved-aside, in the game's folder: 20260106_000000 (6.0 KB), 20260105_000000 (5.0 KB)")
    assert moved["where"].endswith("and 2 older (3.0 KB)")
    assert lines(page)[0][1] == "Hide"
    page._press("copies")
    assert page.view.value("left") == "story" and lines(page)[0][1] == "What are they?"


@pytest.mark.parametrize("finished", [True, False])
def test_the_page_explains_an_old_copy(real, finished):
    old = real.folder.with_name(".SampleVN.furokuya-old")
    old.mkdir()
    (old / "game.exe").write_bytes(b"O" * 2048)
    if finished:
        (real.folder / BackupManager.SWAP_MARKER_NAME).write_text("")
    page = real.opened()
    assert lines(page) == [("One older copy of this game's files takes up 2.0 KB.", "What is it?")]
    page._press("copies")
    (copy,) = page.view.value("copies")
    assert ("not needed any more" in copy["text"]) is finished and ("Do not delete it before" in copy["text"]) is not finished


def test_the_copies_are_measured_away_from_the_window(real, monkeypatch):
    threads = []
    monkeypatch.setattr(left_copies, "tree_size", lambda _folder: threads.append(threading.current_thread()) or 1)
    copy = real.folder.with_name(".SampleVN.furokuya-old-kept-20260102_030405")
    copy.mkdir()
    (copy / "game.exe").write_bytes(b"K")
    real.opened()
    assert threads and threading.main_thread() not in threads


def test_the_kept_copy_of_an_unclear_crash_is_on_the_page_after_the_next_action(real, tmp_path):
    old = real.folder.with_name(".SampleVN.furokuya-old")
    old.mkdir()
    (old / "game.exe").write_bytes(b"ANOTHER VERSION")
    assert apply(tmp_path, real.folder, make_patch(tmp_path, {"game.exe": b"PATCH"})) is True
    page = real.opened()
    page._press("copies")
    assert any(copy["where"].startswith(".SampleVN.furokuya-old-kept-") for copy in page.view.value("copies"))


# -- the words of a patch that runs


@pytest.mark.parametrize("backup,step,says", [
    (True, PATCH_GET_READY, "Step 1 of 4"), (True, PATCH_BACK_UP, "Step 3 of 4"), (True, PATCH_PUT_IN_PLACE, "Step 4 of 4"),
    (False, PATCH_GET_READY, "Step 1 of 3"), (False, PATCH_APPLY, "Step 2 of 3"), (False, PATCH_PUT_IN_PLACE, "Step 3 of 3"),
])
def test_the_steps_of_a_patch_are_counted_as_they_are_listed(backup, step, says):
    run = PatchRun(ONE, "Sample VN", saves_backup=backup)
    run.hear(Progress("x", step, 0, 0))
    assert run.step_text == says and len(run.steps) == (4 if backup else 3)
    assert run.now and run.count == "This can take a while"
    run.ended = True
    assert (run.step_text, run.now, run.count) == (f"All {len(run.steps)} steps are done", "Checking the game", "Done")


def test_the_files_of_a_patch_are_counted():
    run = PatchRun(ONE, "Sample VN")
    run.hear(Progress("x", PATCH_BACK_UP, 1240, 3260))
    assert (run.count, run.percent) == ("1,240 of 3,260 files", "38%")
    assert run.in_one_line() == "Patching Sample VN: step 3 of 4, 1,240 of 3,260 files."
    run.hear(Progress("x", PATCH_APPLY, 0, 0))
    assert run.in_one_line() == "Patching Sample VN: step 2 of 4." and run.percent == ""


def test_an_installer_says_nothing_about_its_progress():
    run = PatchRun(ONE, "Sample VN", has_installer=True, step=PATCH_APPLY)
    assert run.count == "The installer doesn't say how far it is"
    run.step = PATCH_PUT_IN_PLACE
    assert run.count == "This can take a while"


@pytest.mark.parametrize("step,kept", [(PATCH_BACK_UP, True), (PATCH_APPLY, True), (PATCH_PUT_IN_PLACE, False)])
def test_a_patch_that_failed_says_what_happened_to_the_game(step, kept):
    run = PatchRun(ONE, "Sample VN", step=step, ended=True, worked=False, problem="The archive is damaged. More about it.\nAnd more")
    reason, state = run.result_lines(False)
    assert reason == "The archive is damaged."
    assert (state == "Your game's files were not changed.") is kept
    run.problem = "word " * 100
    assert run.result_lines(False)[0].endswith("word…") and len(run.result_lines(False)[0]) < 200


def test_a_patch_that_worked_says_if_it_can_be_undone():
    run = PatchRun(ONE, "Sample VN", ended=True, worked=True, files=1240)
    assert run.result_lines(True) == ("1,240 files done.", "A backup is saved, so the patch can be undone.")
    assert run.result_lines(False)[1] == "There is no backup of the original game."
    run.files = 0
    assert run.result_lines(True)[0] == "The patch is in place."


def test_the_page_names_the_archives_that_are_not_installed(real):
    real.repo.available_patches[ONE] = {"steam_app_id": ONE, "actions": [{"type": "extract_archive", "source": "Main.zip"}]}
    real.repo.unused_archives = {ONE: ["Voice.zip"]}
    ((text, button),) = lines(real.opened())
    assert text.startswith("Only Main.zip is installed.") and "Voice.zip" in text and button == ""
