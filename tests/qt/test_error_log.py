"""The pages that save the error log of a game."""

import contextlib
import subprocess
import threading
import time

import pytest

from furokuya import error_log, game_fixes, game_starter, steam_guard
from furokuya.controller_manager import ACTION_BACK, ACTION_DOWN, ACTION_SCROLL_DOWN, ACTION_SCROLL_UP
from furokuya.game_fixes import NO, SKIPPED, TEXT, VIDEO, Try
from furokuya.qt import advanced_page, error_log_page, jobs
from furokuya.qt.dialogs import open_dialogs, open_overlays, open_pages
from furokuya.qt.look import Font, text_width
from tests.qt.helpers import page_rows, resize, wait_until
from tests.qt.started_games import (  # noqa: F401
    APP_ID, buttons, footer, host, idle, look, open_game, options, press, says, steam, top, with_starter, write_options,
)
from tests.qt.test_game_fixes import answer, begin, shown


@pytest.fixture
def downloads(tmp_path, monkeypatch):
    monkeypatch.setattr(error_log, "desktop_folder", lambda *_args: tmp_path / "Downloads")
    return tmp_path / "Downloads"


def write_log(text="Proton: sample\n"):
    path = game_starter.log_folder(APP_ID) / f"steam-{APP_ID}.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


@contextlib.contextmanager
def running_game(*command):
    """A game that the starter started, as Steam does it. It runs until the block ends."""
    game = subprocess.Popen([str(game_starter.path()), *(command or ("sleep", "60"))], env={"PATH": "/usr/bin:/bin", "SteamAppId": APP_ID})
    try:
        yield game
    finally:
        game.kill()
        game.wait()


def open_log(host):  # noqa: F811
    press(look(host), advanced_page.ERROR_LOG)
    log = top(host)
    assert isinstance(log, error_log_page.ErrorLogPage) and open_pages(host) == [log]
    wait_until(lambda: log.found is not None)
    return log


def read_it(host, page):  # noqa: F811
    page.read()
    wait_until(lambda: isinstance(top(host), error_log_page.ReadPage) and top(host)._lines)
    return top(host)


def test_record_play_read_and_save(host, tmp_path, steam, downloads, monkeypatch):  # noqa: F811
    monkeypatch.setattr(error_log_page, "_LOOK_MS", 20)
    game_fixes.note(APP_ID, Try(VIDEO, "ge-proton-11", NO, shown="GE-Proton 11-3"))
    open_game(host, tmp_path, steam)
    page = open_log(host)
    assert buttons(page) == ["record", "save", "cancel"] and "Not recorded yet" in says(page) and page.focused().key == "strip record"
    page.record()
    wait_until(lambda: page.found.recording and not jobs.busy(host))
    assert options(steam) == with_starter() and buttons(page) == ["play", "stop", "done"] and error_log_page.RECORDING in says(page)
    page._play()
    assert host.played == [APP_ID]
    with running_game():
        wait_until(lambda: page.found.running)
        log = write_log("Proton: the start\n")
        wait_until(lambda: buttons(page) == ["done", "save"])
        assert error_log_page.RUNNING in says(page) and "Being recorded until the game ends" in says(page) and not page.items
        log.write_text(f'Loaded L"Z:\\\\{str(steam).strip("/")}/private" ok\n')
    wait_until(lambda: not page.found.running)  # it sees by itself that the game has ended
    assert buttons(page) == ["save", "read", "cancel"] and error_log_page.READ_IT in says(page) and "Recorded today at" in says(page)
    assert [item.name for item in page.items] == ["Record a new one"]
    reader = read_it(host, page)
    for said in ("Title: ", "GE-Proton 11-3, did not help", "gamemoderun", 'Loaded L"removed" ok', "Graphics card:"):
        assert said in reader.text
    assert str(tmp_path) not in reader.text and "\n".join(reader._lines).replace("\n", "") == reader.text.replace("\n", "")
    assert reader.view.value("viewHeight") == page.view.value("viewHeight") - 12  # its ground ends above the hints
    reader.on_action(ACTION_BACK)
    assert open_overlays(host) == [page]
    page.save()
    wait_until(lambda: "Saved in Downloads" in footer(host) and not jobs.running(host))
    saved, = downloads.iterdir()
    assert 'Loaded L"removed" ok' in saved.read_text() and not log.exists() and not open_overlays(host)
    assert options(steam) == "gamemoderun %command%"  # the starter has nothing left to do


def test_a_running_game_keeps_its_log_when_a_part_is_saved(host, tmp_path, steam, downloads):  # noqa: F811
    game_starter.ensure()
    game_starter.record(APP_ID, True)
    open_game(host, tmp_path, steam)
    with running_game():
        wait_until(lambda: game_starter.being_recorded(APP_ID))
        log = write_log("the first part\n")
        page = look(host)
        assert "The game is being recorded. Close it, then save the log" in says(page)
        page.close()
        page = open_log(host)
        assert buttons(page) == ["done", "save"]
        page.save()
        wait_until(lambda: "Saved in Downloads" in footer(host) and not jobs.running(host))
        saved, = downloads.iterdir()
        assert "the first part" in saved.read_text() and "while the game still ran" in saved.read_text() and log.exists()
    assert buttons(open_log(host)) == ["save", "read", "cancel"]


def test_a_start_without_a_log_is_said(host, tmp_path, steam, monkeypatch):  # noqa: F811
    """Such as a game for Linux. The page does not wait for ever."""
    monkeypatch.setattr(error_log_page, "_LOOK_MS", 20)
    game_starter.ensure()
    game_starter.record(APP_ID, True)
    open_game(host, tmp_path, steam)
    page = open_log(host)
    with running_game("true") as game:
        game.wait()
    wait_until(lambda: not page.found.recording)
    assert page.view.value("note") == error_log_page.NO_LOG and buttons(page) == ["record", "save", "cancel"]


NOT_SET = game_starter.State(frozenset(), frozenset(), None, "", False)


@pytest.mark.parametrize("log, recording, state, possible, texts, strip, clocks", [
    (False, False, NOT_SET, True, ["Not recorded yet", "asked to"], ["record", "save", "cancel"], 1),
    (False, True, NOT_SET, True, ["The next start of the game is recorded", "only records this one"], ["play", "stop", "done"], 1),
    (False, True, NOT_SET._replace(waiting=True), True, ["Close Steam and open it again"], ["play", "stop", "done"], 1),
    (True, False, NOT_SET, True, ["Recorded today at", "read the file before"], ["save", "read", "cancel"], 0),
    (None, False, NOT_SET, True, ["From today at", "turned on by you"], ["save", "read", "cancel"], 0),
    (False, False, None, True, ["launch options could not be read, so", "read the file before"], ["save", "read", "cancel"], 1),
    (False, False, NOT_SET, False, ["The Flatpak version of Steam can't", "read the file before"], ["save", "read", "cancel"], 1),
])
def test_it_says_what_there_is(host, tmp_path, steam, log, recording, state, possible, texts, strip, clocks):  # noqa: F811
    """``log``: True when Furokuya asked for it, None when the user did."""
    open_game(host, tmp_path, steam)
    page = open_log(host)
    written = None if log is False else error_log.Recorded(tmp_path, time.time(), bool(log))
    page._take(error_log_page.Found(written, recording, state, possible))
    assert all(text in says(page) for text in texts) and buttons(page) == strip
    assert sum(row.get("icon") == "clock" for row in page_rows(page)) == clocks


def test_it_waits_for_the_new_log_and_not_for_an_old_one(host, tmp_path, steam, monkeypatch):  # noqa: F811
    monkeypatch.setattr(error_log_page, "_LOOK_MS", 10)
    write_log("an older one")
    game_starter.record(APP_ID, True)
    open_game(host, tmp_path, steam)
    page = open_log(host)
    looks, look_again, found = [], page._look_for_log, page.found
    page._look_for_log = lambda: (looks.append(True), look_again())
    page._look_later()
    wait_until(lambda: len(looks) > 3)
    assert page.found is found and found.recording
    page.close()
    settings = look(host)
    assert next(item.hint for item in settings.items if item.name == advanced_page.ERROR_LOG) == "Open"
    assert "The next start of the game is recorded" in says(settings)


def test_steam_has_to_change_only_when_the_starter_is_not_there(host, tmp_path, steam, monkeypatch):  # noqa: F811
    asked = []
    monkeypatch.setattr(error_log_page.connection_question, "before_change", lambda _app, go_on, **_kw: (asked.append(True), go_on()))
    open_game(host, tmp_path, steam)
    page = open_log(host)
    page.record()
    wait_until(lambda: page.found.recording and not jobs.busy(host))
    assert asked == [True] and page.found.state.named
    page.record()
    idle(host)
    assert asked == [True]


def test_a_file_that_cannot_be_made_is_said(host, tmp_path, steam, monkeypatch):  # noqa: F811
    monkeypatch.setattr(error_log, "write", lambda *_args: 1 / 0)
    open_game(host, tmp_path, steam)
    page = open_log(host)
    page.read()
    wait_until(lambda: open_dialogs(host))
    assert open_dialogs(host)[-1].title == "Could not make the file" and "division" in open_dialogs(host)[-1].body
    assert not page.closed and page.view.value("note") == ""


def test_the_starter_stays_for_other_settings(host, tmp_path, steam, downloads):  # noqa: F811
    write_options(steam, with_starter())
    game_starter.ensure()
    game_starter.change(APP_ID, game_starter.JAPANESE)
    write_log()
    open_game(host, tmp_path, steam)
    page = look(host)
    assert "Recorded, and ready to save" in says(page)
    page.close()
    open_log(host).save()
    wait_until(lambda: "Saved" in footer(host) and not jobs.running(host))
    assert options(steam) == with_starter() and game_starter.turned_on(APP_ID)


def test_recording_can_be_called_off(host, tmp_path, steam):  # noqa: F811
    open_game(host, tmp_path, steam)
    page = open_log(host)
    page.record()
    wait_until(lambda: page.found.recording and not jobs.busy(host))
    page._stop()
    wait_until(lambda: not page.found.recording and not jobs.busy(host))
    assert options(steam) == "gamemoderun %command%" and buttons(page)[0] == "record" and "log" not in page._timers


def test_turning_the_language_off_keeps_a_recording(host, tmp_path, steam):  # noqa: F811
    write_options(steam, with_starter())
    game_starter.ensure()
    game_starter.change(APP_ID, game_starter.JAPANESE)
    game_starter.record(APP_ID, True)
    open_game(host, tmp_path, steam)
    page = look(host)
    page.items[1].press()
    wait_until(lambda: not game_starter.turned_on(APP_ID) and not jobs.busy(host))
    assert options(steam) == with_starter() and steam_guard.pending_starter(APP_ID) is None


def test_without_a_starter_the_file_comes_without_the_log(host, tmp_path, steam, downloads, monkeypatch):  # noqa: F811
    monkeypatch.setattr(error_log_page, "unsupported_reason", lambda _root: "Flatpak")
    open_game(host, tmp_path, steam)
    page = open_log(host)
    assert buttons(page) == ["save", "read", "cancel"] and "Flatpak" in says(page)
    page.save()
    wait_until(lambda: "Saved" in footer(host))
    open_log(host).save()
    wait_until(lambda: "(2)" in footer(host))
    assert all("None was recorded." in path.read_text() for path in downloads.iterdir()) and len(list(downloads.iterdir())) == 2


def test_a_full_disk_is_said_and_the_log_is_kept(host, tmp_path, steam, downloads, monkeypatch):  # noqa: F811
    def full(*_args):
        raise OSError("no space")

    log, save = write_log(), error_log.save
    monkeypatch.setattr(error_log, "save", full)
    open_game(host, tmp_path, steam)
    page = open_log(host)
    page.save()
    wait_until(lambda: open_dialogs(host))
    assert "no space" in open_dialogs(host)[-1].body and log.exists() and not page.closed and not jobs.side_jobs(host)
    open_dialogs(host)[-1].close()
    monkeypatch.setattr(error_log, "save", save)
    page.save()  # there is room now
    wait_until(lambda: "Saved" in footer(host) and not jobs.running(host))
    assert len(list(downloads.iterdir())) == 1 and not log.exists()


def test_the_window_waits_for_a_file_that_is_saved_and_a_second_press_saves_none(host, tmp_path, steam, downloads, monkeypatch):  # noqa: F811
    goes_on, save, started = threading.Event(), error_log.save, []

    def slow(*args):
        started.append(threading.current_thread() is threading.main_thread())
        goes_on.wait(20)
        return save(*args)

    monkeypatch.setattr(error_log, "save", slow)
    open_game(host, tmp_path, steam)
    page = open_log(host)
    page.save()
    wait_until(lambda: started)
    assert jobs.running(host) and "error log of Sample VN" in jobs.describe(host)
    page.save()
    wait_until(lambda: not page._work)
    page.go_back()  # the file is saved all the same
    goes_on.set()
    wait_until(lambda: "Saved" in footer(host) and not jobs.running(host))
    assert started == [False] and len(list(downloads.iterdir())) == 1


def test_it_is_offered_when_no_fix_is_left(host, tmp_path, steam):  # noqa: F811
    game_fixes.note(APP_ID, Try(TEXT, game_starter.LANGUAGE, SKIPPED, shown="Japanese language and time"))
    open_game(host, tmp_path, steam)
    begin(host)
    answer(host, TEXT, "No fix left")
    host.game_page._question.choose("log")
    page = top(host)
    assert isinstance(page, error_log_page.ErrorLogPage)
    page.go_back()
    assert "What you can still do" in shown(host) and not host.game_page._question.locked


def test_a_long_file_is_read_to_its_end(host):  # noqa: F811
    """Only what is in sight is made, and the pad and the wheel go through all of it."""
    strange = "a\rb\x07c\u2028d\te"
    text = "\n".join([strange, *(f"{number}: " + "warn module_name " * (number % 30) for number in range(30000)), "the last line"])
    saved = []
    resize(host.box, 1280, 800)
    page = error_log_page.ReadPage(host, "Sample VN", text, saved.append)
    wait_until(lambda: page._lines)
    assert len(page._lines) < 400 and not page._complete  # its start can be read before the rest is ready
    assert page._lines[0] == "ab\ufffdc d  e" and page.view.value("listGround")
    page.scroll_pixels(500)
    wait_until(lambda: page.view.scroll_y > 499)
    wait_until(lambda: page._complete)
    assert page._lines[-1] == "the last line" and len(page._lines) > 30000 and 499 < page.view.scroll_y < 501
    page.scroll_pixels(-500)
    wait_until(lambda: page.view.scroll_y < 1)
    made = page.view.itemModel.rows
    assert len(made) < 20 and made[0]["text"].startswith("ab")
    top_then = page.view.scroll_y
    host._handle_pad_action(ACTION_SCROLL_DOWN)
    wait_until(lambda: page.view.scroll_y > top_then + 0.8 * page.view.value("viewHeight"))
    host._handle_pad_action(ACTION_SCROLL_UP)
    wait_until(lambda: page.view.scroll_y < 1)
    host._handle_pad_action(ACTION_DOWN)
    wait_until(lambda: page.view.scroll_y > 40)
    page.scroll_pixels(1e9)
    wait_until(lambda: any("the last line" in row["text"] for row in page.view.itemModel.rows))
    share = page.view.scroll_y / page.view.value("contentHeight")
    width = page.width
    resize(host.box, 1000, 610)
    wait_until(lambda: page.width != width and not page._work)
    assert abs(page.view.scroll_y / page.view.value("contentHeight") - share) < 0.01
    assert max(text_width(Font(14), line.rstrip()) for line in set(page._lines)) <= page.width - 10
    assert [does for _button, does in page._hints()] == ["Save the file", "Read on", "Back"]
    page.save()
    assert page.closed and saved == [text]


@pytest.mark.parametrize("width, height", [(1280, 800), (1000, 610)])
def test_what_to_do_while_it_runs_fits(host, tmp_path, steam, width, height):  # noqa: F811
    resize(host.box, width, height)
    open_game(host, tmp_path, steam)
    page = open_log(host)
    page._take(error_log_page.Found(error_log.Recorded(tmp_path, time.time(), True), False, NOT_SET, True, True))
    assert error_log_page.RUNNING in says(page) and page.view.value("contentHeight") <= page.view.value("viewHeight")


@pytest.mark.parametrize("width, height", [(1280, 800), (1000, 610)])
def test_the_two_panels_stand_side_by_side(host, tmp_path, steam, width, height):  # noqa: F811
    resize(host.box, width, height)
    open_game(host, tmp_path, steam)
    page = open_log(host)
    first, second = [row for row in page_rows(page) if row["kind"] == "box"]
    assert first["y"] == second["y"] and first["height"] == second["height"] and first["x"] + first["width"] < second["x"]
    for box in (first, second):
        inside = [row for row in page_rows(page) if row is not box and box["x"] <= row["x"] < box["x"] + box["width"] and row["y"] < box["height"]]
        assert len(inside) > 8 and all(row["y"] + row["height"] <= box["y"] + box["height"] for row in inside)
    assert page.view.value("contentHeight") <= page.view.value("viewHeight")
