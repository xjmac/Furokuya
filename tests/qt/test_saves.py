"""The saves of a game in the window: backing up, going back, choosing the folder, and the backup after playing."""

import os
import shutil
import threading
import time
from pathlib import Path

import pytest

from furokuya import saves, started_games, steam_play
from furokuya.controller_manager import ACTION_BACK, ACTION_DOWN, ACTION_SELECT
from furokuya.qt import how_it_runs, jobs, save_jobs, saves_page
from furokuya.qt.dialogs import open_dialogs, open_pages
from furokuya.qt.game_page import SAVES
from furokuya.qt.saves_page import FolderPage, RestorePage, SavesPage
from furokuya.saves import BEFORE, BY_USER, PLAYED, Store, saves_dir
from furokuya.steam_compat import Place
from tests.qt.helpers import wait_until
from tests.qt.test_library_use import CLEAN, READY, press, shelf  # noqa: F401
from tests.qt.test_playing import box, look, page_of  # noqa: F401


@pytest.fixture
def game(box, monkeypatch, tmp_path):  # noqa: F811
    """One of the library with a Proton folder, and a save in its own folder."""
    steam = tmp_path / "Steam"
    place = Place(steam, CLEAN, steam, steam / "steamapps" / "compatdata" / CLEAN)
    (place.compatdata / "pfx" / "drive_c" / "users" / "steamuser" / "Documents").mkdir(parents=True)
    monkeypatch.setattr(save_jobs, "place_of", lambda _app, app_id, _game: place if app_id == CLEAN else None)
    monkeypatch.setattr(save_jobs, "SETTLE_MS", 1)
    monkeypatch.setattr(save_jobs, "AGAIN_MS", 1)
    monkeypatch.setattr(saves_page, "_PAUSE_S", 0.0)
    monkeypatch.setattr(save_jobs.wine_processes, "others_in_prefix", lambda _folder: [])
    box.live, box.place, box.home = tmp_path / CLEAN / "savedata", place, place.compatdata / "pfx/drive_c/users/steamuser"
    put(box.live, "one", "1")
    return box


def put(folder, name, text, when=1_700_000_000):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text)
    os.utime(folder / name, (when, when))


def top(window):
    return open_pages(window.host)[-1]


def still(window):
    """Nothing is on its way any more."""
    def done():
        pages = open_pages(window.host)
        return not jobs.running(window.host) and not (pages and pages[-1].working())
    wait_until(done)


def open_saves(window):
    page = page_of(window, CLEAN)
    page._press(SAVES)
    still(window)
    return top(window)


def tap(page, name):
    next(item for item in (*page.items, *page.buttons) if item.name == name).press()


def note(window):
    return next(row["note"] for row in window.host.game_page._models["actions"].rows if row["key"] == SAVES)


def made():
    return [backup.why for backup in Store(CLEAN).backups()]


def test_back_up_and_go_back_with_the_pad(game):
    page = open_saves(game)
    assert isinstance(page, SavesPage) and page.view.value("stripLines").endswith("Not backed up yet") and note(game) == ""
    assert page.focused().name == saves_page.NOW  # a second press on "Saves" does no harm
    press(game, ACTION_SELECT)
    still(game)
    assert made() == [BY_USER] and page.note == "Your saves are backed up."
    wait_until(lambda: note(game).startswith("Backed up "))
    put(game.live, "one", "later", 1_700_000_100)
    put(game.live, "two", "2", 1_700_000_200)
    press(game, ACTION_DOWN, ACTION_DOWN, ACTION_DOWN, ACTION_SELECT)
    still(game)
    asks = top(game)
    assert isinstance(asks, RestorePage) and asks.now == (2, 1_700_000_200.0, 1, "") and asks.focused().name == "Restore"
    press(game, ACTION_BACK)
    assert top(game) is page and (game.live / "one").read_text() == "later"
    press(game, ACTION_SELECT)
    still(game)
    press(game, ACTION_SELECT)
    still(game)
    assert [path.name for path in game.live.iterdir()] == ["one"] and (game.live / "one").read_text() == "1"
    assert made() == [BEFORE, BY_USER] and "has the saves from today" in page.note and not open_dialogs(game.host)
    press(game, ACTION_BACK)
    assert not open_pages(game.host) and game.host.game_page.is_open


def test_the_switch_and_what_has_not_changed(game):
    page = open_saves(game)
    tap(page, saves_page.AUTO)
    still(game)
    assert Store(CLEAN).about().auto is False and not page.found.auto
    for said in ("Your saves are backed up.", "Nothing has changed since the last backup."):
        tap(page, saves_page.NOW)
        still(game)
        assert page.note == said
    assert made() == [BY_USER]
    game.runs(CLEAN)
    put(game.live, "one", "played", 1_700_000_100)
    game.runs()
    time.sleep(0.05)
    still(game)
    assert made() == [BY_USER]


def test_the_user_says_which_folder_it_is(game, monkeypatch):
    put(game.home / "Documents" / "Sample D clean", "a.dat", "a")
    page = open_saves(game)
    assert isinstance(page, FolderPage)
    assert [item.hint for item in page.items] == [saves_page.USE, saves_page.USE, "Use them"]
    press(game, ACTION_BACK)
    assert not open_pages(game.host)
    page = open_saves(game)
    tap(page, saves_page.ALL)
    still(game)
    wait_until(lambda: isinstance(top(game), SavesPage))
    still(game)
    page = top(game)
    assert len(page.found.places) == 2 and page.found.clear
    tap(page, saves_page.NOW)
    still(game)
    assert len(Store(CLEAN).backups()[0].files) == 2
    tap(page, "Save folders")
    still(game)
    picked = []
    monkeypatch.setattr(saves_page, "pick_path", lambda _app, _ask, done, **_more: done(picked[-1]))
    picked.append(str(game.live.parent.parent))
    tap(top(game), "Another folder")
    still(game)
    (dialog,) = open_dialogs(game.host)
    assert dialog.title == "This folder can't be used" and len(Store(CLEAN).about().chosen) == 2
    dialog.close()
    picked.append(str(game.live))
    tap(top(game), "Another folder")
    wait_until(lambda: isinstance(top(game), SavesPage))
    still(game)
    assert saves_page.places_text(top(game).found.places) == "savedata, in the game's own folder"


def test_the_saves_stay_when_the_game_starts_with_another_exe(game):
    put(game.live.parent / "bin" / "save", "inner", "1")
    shutil.rmtree(game.live)
    page = open_saves(game)
    tap(page, saves_page.NOW)
    still(game)
    press(game, ACTION_BACK)
    data = game.host._all_supported_games[CLEAN]
    data["path"] = os.path.join(data["path"], "bin")
    page = open_saves(game)
    put(Path(data["path"]) / "save", "inner", "2", 1_700_000_100)
    tap(page, page.items[-1].name)
    still(game)
    assert top(game).now.files == 1
    tap(top(game), "Restore")
    still(game)
    assert (Path(data["path"]) / "save" / "inner").read_text() == "1" and not (Path(data["path"]) / "bin").exists()


def test_no_saves_yet(game):
    shutil.rmtree(game.live)
    page = open_saves(game)
    assert isinstance(page, FolderPage) and page.view.value("word") == "No saves found yet" and not page.items
    assert not saves_dir().exists()


def test_a_running_game_keeps_its_saves(game, monkeypatch):
    page = open_saves(game)
    tap(page, saves_page.NOW)
    still(game)
    put(game.live, "one", "later", 1_700_000_100)
    game.runs(CLEAN)
    tap(page, page.items[-1].name)
    still(game)
    asks = top(game)
    assert [button.name for button in asks.buttons] == ["Cancel"] and "Close the game first." in asks.view.value("stripLines")
    press(game, ACTION_BACK)
    monkeypatch.setattr(asks, "_runs", lambda: False)
    monkeypatch.setattr(RestorePage, "_runs", lambda _self: False)  # it was started right then
    tap(page, page.items[-1].name)
    still(game)
    tap(top(game), "Restore")
    wait_until(lambda: open_dialogs(game.host))
    assert (game.live / "one").read_text() == "later" and made() == [BY_USER]


def test_after_playing(game, monkeypatch):
    look(game)
    page = page_of(game, CLEAN)
    now = [time.monotonic()]
    monkeypatch.setattr(save_jobs.time, "monotonic", lambda: now[0])
    game.runs(CLEAN)
    now[0] += 7_800
    put(game.live, "two", "2", 1_700_000_100)
    game.runs()
    wait_until(lambda: made() == [PLAYED])
    assert saves_page.backup_line(Store(CLEAN).backups()[0]) == "After 2 h 10 min of play. 2 save files, 2 B"
    assert page.is_open


def test_a_launcher_that_ends_before_its_game_is_one_session(game, monkeypatch):
    look(game)
    monkeypatch.setattr(save_jobs, "SETTLE_MS", 300)
    game.runs(CLEAN)
    began = game.host._played_since[steam_play.steam_game_id(CLEAN)]
    game.runs()
    game.runs(CLEAN)
    end = time.monotonic() + 0.5
    wait_until(lambda: time.monotonic() > end)
    assert made() == [] and game.host._played_since == {steam_play.steam_game_id(CLEAN): began}
    game.runs()
    wait_until(lambda: made() == [PLAYED])


def test_a_backup_waits_for_a_patch_and_closing_waits_for_the_backup(game, monkeypatch):
    go_on = threading.Event()
    real = save_jobs.SavedGame.back_up
    monkeypatch.setattr(save_jobs.SavedGame, "back_up", lambda *args: go_on.wait(20) and real(*args))
    look(game)
    job = jobs.begin(game.host)
    game.runs(CLEAN)
    game.runs()
    end = time.monotonic() + 0.1
    wait_until(lambda: time.monotonic() > end)
    assert not jobs.side_jobs(game.host)
    jobs.finished(game.host, job)
    wait_until(lambda: jobs.running(game.host))
    assert "Backing up the saves of Sample D clean" in jobs.describe(game.host)
    go_on.set()
    wait_until(lambda: not jobs.running(game.host))
    assert made() == [PLAYED]


@pytest.mark.parametrize("problem, says", [
    (None, ""), (saves.NothingThere("none"), ""), (OSError(28, "No space left on device"), "were not backed up: No space left on device."),
    (save_jobs.Unclear("?"), "isn't sure where Sample D clean keeps its saves"),
])
def test_what_is_said_when_nothing_was_backed_up_after_playing(game, monkeypatch, problem, says):
    said = []
    monkeypatch.setattr(save_jobs, "_say", lambda _app, _game, text, _color: said.append(text))
    monkeypatch.setattr(save_jobs.SavedGame, "back_up", lambda *_args: fail(problem) if problem else None)
    look(game)
    game.runs(CLEAN)
    game.runs()
    wait_until(lambda: not game.host._played_since and not jobs.running(game.host))
    assert made() == [] and [says in text for text in said] == ([True] if says else [])


def fail(problem):
    raise problem


@pytest.mark.parametrize("problem, says", [
    (save_jobs.Unclear("Nobody knows."), "Nobody knows."), (OSError(28, "No space left on device"), "No space left on device."),
    (RuntimeError("Something else went wrong."), "Something else went wrong."),
])
def test_a_backup_or_restore_that_fails_says_why(game, monkeypatch, problem, says):
    page = open_saves(game)
    tap(page, saves_page.NOW)
    still(game)
    monkeypatch.setattr(save_jobs.SavedGame, "back_up", lambda *_args: fail(problem))
    monkeypatch.setattr(save_jobs.SavedGame, "restore", lambda *_args: fail(problem))
    tap(page, saves_page.NOW)
    wait_until(lambda: open_dialogs(game.host))
    assert says in open_dialogs(game.host)[-1].body and made() == [BY_USER]
    open_dialogs(game.host)[-1].close()
    still(game)
    tap(page, page.items[-1].name)
    still(game)
    tap(top(game), "Restore")
    wait_until(lambda: open_dialogs(game.host))
    assert says in open_dialogs(game.host)[-1].body and (game.live / "one").read_text() == "1"


def test_programs_that_stay_open_keep_a_cut_off_restore_waiting(game, monkeypatch):
    page = open_saves(game)
    tap(page, saves_page.NOW)
    still(game)
    monkeypatch.setattr(save_jobs, "_WINE_ENDS_S", 0.3)
    left = save_jobs.wine_processes.Process(1, "updater.exe", 1, {})
    monkeypatch.setattr(save_jobs.wine_processes, "others_in_prefix", lambda _folder: [left])
    (Store(CLEAN).folder / saves._RESTORING).write_text(f'{{"to": "{Store(CLEAN).backups()[0].name}", "before": ""}}')
    put(game.live, "one", "later", 1_700_000_100)
    saved = save_jobs.SavedGame(game.host, CLEAN, game.host._all_supported_games[CLEAN])
    with pytest.raises(saves.SavesError, match="updater.exe"):
        saved.require_closed()
    assert not saved.read().finished and Store(CLEAN).was_cut_off() and (game.live / "one").read_text() == "later"


def look_for_played(window):
    """Until the look is over: one that ends late notes its time over the one the test sets."""
    save_jobs.look_for_played(window.host)
    wait_until(lambda: not any(thread.name == "FurokuyaSavesLook" for thread in threading.enumerate()))


def test_what_was_played_while_furokuya_was_closed(game):
    registry = game.place.compatdata / "pfx" / "user.reg"
    registry.write_text("")
    look(game)
    noted = saves_dir() / "looked-at"
    look_for_played(game)
    still(game)
    assert made() == []  # the first time there is nothing to compare with
    look_for_played(game)
    still(game)
    os.utime(noted, (time.time() - 60,) * 2)
    look_for_played(game)
    wait_until(lambda: made() == [PLAYED])
    wait_until(lambda: noted.stat().st_mtime > time.time() - 50)
    registry.unlink()
    (game.place.compatdata.parent.parent / f"appmanifest_{CLEAN}.acf").write_text(f'"AppState"\n{{\n\t"LastPlayed"\t\t"{int(time.time()) + 9}"\n}}')
    put(game.live, "one", "native", 1_700_000_100)
    look_for_played(game)
    wait_until(lambda: made() == [PLAYED, PLAYED])


def test_words_about_times():
    now = time.mktime((2027, 1, 1, 18, 0, 0, 0, 0, -1))
    assert saves_page.when_text(now - 3600, now) == "today at 17:00"
    assert saves_page.when_text(now - 86_400, now) == "31 December at 18:00"
    assert saves_page.when_text(now - 86_400 * 300, now).endswith("March 2026 at 18:00")
    assert saves_page.button_note(now - 3600, now) == "Backed up 17:00"
    assert saves_page.button_note(now - 86_400, now) == "Backed up 31 Dec" and saves_page.button_note(0, now) == ""
    assert [saves_page._played(seconds) for seconds in (None, 30, 3_300, 7_200)] == [
        "After playing", "After playing", "After 55 min of play", "After 2 h of play"]


def test_games_without_a_number_have_no_button(game):
    assert not save_jobs.possible("sample", {"path": "/games/x"}) and not save_jobs.possible(READY, {})
    assert Path(saves.saves_dir()).name == "furokuya-saves" and started_games and how_it_runs
