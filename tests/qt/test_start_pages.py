"""Advanced settings of a game, its Proton version and its launch options, each on a page of its own."""

import functools
import threading

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication

from furokuya import game_starter, launch_parts, steam_compat, steam_guard
from furokuya.controller_manager import ACTION_BACK, ACTION_DOWN, ACTION_SELECT
from furokuya.exceptions import SteamLiveError
from furokuya.game_starter import GRAPHICS, JAPANESE, LANGUAGE
from furokuya.qt import advanced_page, connection_question, jobs, proton_choice, undo_fixes
from furokuya.qt.dialogs import open_dialogs, open_overlays, open_pages
from furokuya.qt.look import Font, broken, text_width
from furokuya.qt.page_look import marked
from furokuya.qt.start_settings import NAMES
from tests.qt.helpers import page_rows, press_key, resize, wait_until
from tests.qt.started_games import (  # noqa: F401
    APP_ID, buttons, config, footer, game_mode, host, idle, known, local, look, mapping, open_game, options, press, says, steam, top, user_sets,
    with_starter, write_options,
)


def choices(host):  # noqa: F811
    """The way a person goes there."""
    press(look(host), advanced_page.PROTON)
    page = top(host)
    assert isinstance(page, proton_choice.ProtonPage)
    wait_until(lambda: page.choice is not None)
    return page


def pick(host, page, name):  # noqa: F811
    press(page, name.lower())
    idle(host)


def runs(host):  # noqa: F811
    return known(host).view.value("runs")


def switch(host, page, name=NAMES[LANGUAGE]):  # noqa: F811
    before = page.found
    press(page, name)
    wait_until(lambda: page.found is not before and not jobs.busy(host))


def drawn(page, name):
    return next(row for row in page_rows(page) if row.get("name") == name)


# ---- the Proton version


def test_choose_and_undo_while_steam_is_closed(host, tmp_path, steam):  # noqa: F811
    open_game(host, tmp_path, steam)
    page = choices(host)
    assert [item.name for item in page.items] == ["", "proton_experimental", "ge-proton11-3", "ge-proton10-34", "proton_9"]
    assert proton_choice.AT_ONCE in says(page) and buttons(page) == ["cancel"] and proton_choice.MADE_FOR_LINUX not in says(page)
    pick(host, page, "GE-Proton10-34")
    assert mapping(steam)[APP_ID] == "GE-Proton10-34" and "starts with GE-Proton 10-34" in footer(host)
    assert "Runs with GE-Proton 10-34." in runs(host)
    page = choices(host)
    assert page.focused().name == "ge-proton10-34" and "Set now" in says(page) and "Set before" in says(page)
    page.buttons[-1].press()
    idle(host)
    assert APP_ID not in mapping(steam) and "Steam chooses again" in footer(host)


def test_a_game_that_never_ran_may_be_made_for_linux(host, tmp_path, steam):  # noqa: F811
    (steam / "steamapps" / "compatdata" / APP_ID).rmdir()
    open_game(host, tmp_path, steam)
    page = choices(host)
    assert page.view.value("note") == proton_choice.MADE_FOR_LINUX


def test_the_one_that_is_set_changes_nothing(host, tmp_path, steam):  # noqa: F811
    before = (steam / "config" / "config.vdf").read_text()
    open_game(host, tmp_path, steam)
    pick(host, choices(host), "")
    assert (steam / "config" / "config.vdf").read_text() == before and not open_overlays(host)


def test_cancel_leads_back_to_the_page_before(host, tmp_path, steam):  # noqa: F811
    open_game(host, tmp_path, steam)
    page = choices(host)
    assert open_dialogs(host) == [page]  # a question: the window does not close over it
    page.buttons[0].press()
    (before,) = open_overlays(host)
    assert isinstance(before, advanced_page.AdvancedPage) and APP_ID not in mapping(steam)


def test_a_version_that_is_gone_is_still_named(host, tmp_path, steam):  # noqa: F811
    (steam / "config" / "config.vdf").write_text(config({APP_ID: "proton_8"}))
    open_game(host, tmp_path, steam)
    page = choices(host)
    assert "Set now, not installed" in says(page) and "Proton 8.0" in says(page)


def test_game_mode_says_first_that_it_waits(host, tmp_path, steam, game_mode):  # noqa: F811
    open_game(host, tmp_path, steam)
    page = choices(host)
    assert proton_choice.ONCE_CLOSED in says(page)
    pick(host, page, "proton_9")
    assert steam_guard.pending_proton(APP_ID) == "proton_9" and APP_ID not in mapping(steam)
    assert steam_guard.PENDING_LABEL in footer(host) and "Proton 9.0 once Steam is closed." in runs(host)
    settings = look(host)
    assert drawn(settings, advanced_page.PROTON)["below"] == "Proton 9.0 once Steam is closed"
    settings.close()
    page = choices(host)
    assert "Once Steam is closed" in says(page)
    pick(host, page, "")  # what is set now: the change is given up
    assert steam_guard.pending_proton(APP_ID) is None and "once Steam is closed" not in runs(host)


def test_on_the_desktop_it_asks_to_exit_steam(host, tmp_path, steam, game_mode, monkeypatch):  # noqa: F811
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: False)
    open_game(host, tmp_path, steam)
    page = choices(host)
    assert proton_choice.AFTER_EXIT in says(page)
    press(page, "proton_9")
    wait_until(lambda: open_dialogs(host))
    open_dialogs(host)[-1].choose(False)
    idle(host)
    assert APP_ID not in mapping(steam) and not steam_guard.load_pending()


def test_a_running_steam_does_it_at_once(host, tmp_path, steam, game_mode, monkeypatch):  # noqa: F811
    told = []

    def tell(root, app_id, tool):
        told.append((root, app_id, tool, threading.current_thread() is threading.main_thread()))

    monkeypatch.setattr(steam_compat, "tell_steam", tell)
    monkeypatch.setattr(steam_compat, "steam_takes_it", lambda: True)
    open_game(host, tmp_path, steam)
    page = choices(host)
    assert proton_choice.AT_ONCE in says(page)
    pick(host, page, "proton_9")
    assert told == [(steam, APP_ID, "proton_9", False)] and not steam_guard.load_pending() and "starts with Proton 9.0" in footer(host)


def test_a_failed_change_of_the_version_is_said(host, tmp_path, steam, monkeypatch):  # noqa: F811
    def full(*_args):
        raise OSError("no space")

    monkeypatch.setattr(steam_compat, "write", full)
    open_game(host, tmp_path, steam)
    pick(host, choices(host), "proton_9")
    (dialog,) = open_dialogs(host)
    assert dialog.title == "Could not change the Proton version" and "no space" in footer(host) and APP_ID not in mapping(steam)


def test_a_shortcut_has_the_id_steam_gave_it(host, tmp_path, steam):  # noqa: F811
    open_game(host, tmp_path, steam, is_non_steam=True, shortcut_app_id="2988863485")
    pick(host, choices(host), "proton_9")
    assert mapping(steam)["2988863485"] == "proton_9" and APP_ID not in mapping(steam)


@pytest.mark.parametrize("opens", [
    lambda app, game: proton_choice.change(app, APP_ID, game, lambda: None),
    lambda app, game: advanced_page.show(app, APP_ID, game),
    lambda app, game: undo_fixes.show(app, APP_ID, game),
    lambda app, _game: app.find_fix(),
])
def test_without_steam_nothing_opens(host, tmp_path, steam, monkeypatch, opens):  # noqa: F811
    page = open_game(host, tmp_path, steam)
    monkeypatch.setattr(host.steam_scanner, "get_steam_root", lambda: None)
    opens(host, page.game_data)
    assert "does not know" in footer(host) and not open_overlays(host) and page._question is None


# ---- Advanced settings


def test_on_and_off_while_steam_is_closed(host, tmp_path, steam):  # noqa: F811
    open_game(host, tmp_path, steam)
    page = look(host)
    assert open_pages(host) == [page] and not page.view.value("note")
    assert advanced_page.WHAT_FOR[LANGUAGE] in says(page) and "gamemoderun %command%" in text_of(page)
    page._focus("items", 1)
    switch(host, page)
    assert options(steam) == with_starter() and game_starter.settings(APP_ID) == JAPANESE
    assert "Turned on by Furokuya" in says(page) and with_starter() in text_of(page) and ". The pink part is from Furokuya" in says(page)
    assert "starts with the Japanese language" in footer(host) and page.view.value("note") == footer(host)
    assert page.focused().name == NAMES[LANGUAGE] and buttons(page) == ["undo", "done"]
    switch(host, page)
    assert options(steam) == "gamemoderun %command%" and game_starter.settings(APP_ID) == {}
    assert advanced_page.WHAT_FOR[LANGUAGE] in says(page) and "no longer" in footer(host) and buttons(page) == ["done"]


def text_of(page):
    """The launch options as they are drawn, piece by piece."""
    (box,) = [row for row in page_rows(page) if row["kind"] == "marked"]
    return "".join(piece["text"] for piece in box["pieces"])


def test_a_switch_moves_with_the_press(host, tmp_path, steam, monkeypatch):  # noqa: F811
    """What is set is read again afterwards, and that can take a moment."""
    goes_on, ensure = threading.Event(), game_starter.ensure

    def slow():
        goes_on.wait(20)
        ensure()

    monkeypatch.setattr(game_starter, "ensure", slow)
    open_game(host, tmp_path, steam)
    page = look(host)
    press(page, NAMES[LANGUAGE])
    assert drawn(page, NAMES[LANGUAGE])["on"] and not page.found.state.on
    press(page, NAMES[GRAPHICS])  # the first one still runs
    wait_until(lambda: not drawn(page, NAMES[LANGUAGE])["on"] and not page._work)
    assert not drawn(page, NAMES[GRAPHICS])["on"]
    goes_on.set()
    wait_until(lambda: page.found.state.on and not jobs.busy(host))
    assert drawn(page, NAMES[LANGUAGE])["on"] and not drawn(page, NAMES[GRAPHICS])["on"]


def test_a_second_press_turns_it_back(host, tmp_path, steam, monkeypatch):  # noqa: F811
    """Also before it was read what the first one did."""
    asked = []
    monkeypatch.setattr(advanced_page.Change, "begin", lambda change: asked.append(change.on))
    open_game(host, tmp_path, steam)
    page = look(host)
    for does in ("Turn off", "Turn on"):
        press(page, NAMES[LANGUAGE])
        assert next(item.hint for item in page.items if item.name == NAMES[LANGUAGE]) == does
    assert asked == [True, False]


def test_reading_again_keeps_the_focus_on_the_strip(host, tmp_path, steam):  # noqa: F811
    open_game(host, tmp_path, steam)
    page = look(host)
    assert buttons(page) == ["done"]
    page._focus("strip", 0)
    game_starter.change(APP_ID, JAPANESE)
    before = page.found
    page.look()
    wait_until(lambda: page.found is not before)
    assert buttons(page) == ["undo", "done"] and page.focused().key == "strip done"
    page._focus("strip", 0)
    before = page.found
    page.look()
    wait_until(lambda: page.found is not before)
    assert page.focused().key == "strip undo"


def test_what_the_user_set_is_shown_and_left_alone(host, tmp_path, steam):  # noqa: F811
    write_options(steam, "LANG=ja_JP.UTF-8 %command%")
    open_game(host, tmp_path, steam)
    page = look(host)
    assert drawn(page, NAMES[LANGUAGE])["below"] == advanced_page.BY_USER and drawn(page, NAMES[LANGUAGE])["end"] == "On"
    assert [item.name for item in page.items] == [advanced_page.PROTON, NAMES[GRAPHICS], advanced_page.ERROR_LOG, advanced_page.OPTIONS]


def test_a_starter_the_user_took_out_counts_as_off(host, tmp_path, steam):  # noqa: F811
    game_starter.change(APP_ID, JAPANESE)
    open_game(host, tmp_path, steam)
    assert not look(host).found.state.on


def test_unreadable_launch_options_are_not_changed(host, tmp_path, steam):  # noqa: F811
    local(steam).write_text("{")
    open_game(host, tmp_path, steam)
    page = look(host)
    assert page.found.state is None and "They could not be read" in says(page) and "cannot be changed now" in says(page)
    assert NAMES[LANGUAGE] not in [item.name for item in page.items]


def test_a_failed_change_leaves_it_off(host, tmp_path, steam):  # noqa: F811
    (steam / "userdata" / "1002" / "config").mkdir(parents=True)
    (steam / "config" / "loginusers.vdf").unlink()  # it is not known whose launch options to change
    open_game(host, tmp_path, steam)
    page = look(host)
    switch(host, page)
    assert [dialog.title for dialog in open_dialogs(host)] == ["Could not change the language"]
    assert game_starter.settings(APP_ID) == {} and options(steam) == "gamemoderun %command%" and not page.found.state.on
    assert not drawn(page, NAMES[LANGUAGE])["on"]


def test_in_game_mode_only_the_first_time_waits(host, tmp_path, steam, game_mode, monkeypatch):  # noqa: F811
    open_game(host, tmp_path, steam)
    page = look(host)
    switch(host, page)
    assert "On once Steam is closed" in says(page) and "once Steam was closed" in page.view.value("note")
    switch(host, page)
    assert steam_guard.load_pending() == [] and not page.found.state.on and game_starter.settings(APP_ID) == {}
    switch(host, page)
    with monkeypatch.context() as closed:
        closed.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
        assert steam_guard.apply_pending_changes(steam_root=steam)["failed"] == []
    assert options(steam) == with_starter()
    # From here on Furokuya's own file is enough. Taking the starter out waits, and nobody is asked to close Steam.
    switch(host, page)
    assert not page.found.state.on and steam_guard.pending_starter(APP_ID) is False and game_starter.settings(APP_ID) == {}
    switch(host, page)
    assert page.found.state.on and steam_guard.load_pending() == [] and "Turned on by Furokuya" in says(page)


def test_on_the_desktop_a_no_leaves_it_off(host, tmp_path, steam, game_mode, monkeypatch):  # noqa: F811
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: False)
    open_game(host, tmp_path, steam)
    page = look(host)
    press(page, NAMES[LANGUAGE])
    wait_until(lambda: open_dialogs(host))
    before = page.found
    open_dialogs(host)[-1].choose(False)
    wait_until(lambda: page.found is not before)
    assert game_starter.settings(APP_ID) == {} and not page.found.state.on and steam_guard.load_pending() == []
    assert not drawn(page, NAMES[LANGUAGE])["on"]


def test_the_flatpak_version_is_said_beforehand(host, tmp_path, steam, monkeypatch):  # noqa: F811
    monkeypatch.setattr(advanced_page, "unsupported_reason", lambda _root: "no")
    open_game(host, tmp_path, steam)
    assert advanced_page.NOT_IN_FLATPAK in says(look(host))


def test_a_game_that_is_not_installed_has_no_such_page(host, tmp_path, steam):  # noqa: F811
    page = open_game(host, tmp_path, steam)
    page.status_info = {**page.status_info, "is_installed": False}
    page._render()
    names = [row["text"] for row in page._models["actions"].rows]
    assert "Artwork" in names and "Doesn't run right?" not in names


@pytest.mark.parametrize("what", ["language", "Proton"])
def test_the_debugger_is_offered_before_anyone_has_to_exit_steam(host, tmp_path, steam, game_mode, monkeypatch, what):  # noqa: F811
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: False)
    host.config_manager.config[connection_question.ASKED_KEY] = False
    open_game(host, tmp_path, steam)
    if what == "language":
        press(look(host), NAMES[LANGUAGE])
    else:
        press(choices(host), "proton_9")
    (question,) = open_dialogs(host)
    assert question.title == connection_question.TITLE and "change how they look and start" in connection_question.what_it_does()
    question.press("Not now")
    wait_until(lambda: open_dialogs(host) and open_dialogs(host)[-1] is not question)  # as before, and it is not asked again
    assert host.config_manager.config[connection_question.ASKED_KEY]
    open_dialogs(host)[-1].choose(False)


def test_a_running_steam_that_refuses_is_asked_to_exit(host, tmp_path, steam, game_mode, monkeypatch):  # noqa: F811
    def refuses(*_args):
        raise SteamLiveError("no")

    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: False)
    monkeypatch.setattr(steam_compat, "tell_steam", refuses)
    open_game(host, tmp_path, steam)
    press(choices(host), "proton_9")
    wait_until(lambda: open_dialogs(host))
    open_dialogs(host)[-1].choose(False)


# ---- the launch options


def test_the_page_explains_and_copies(host, tmp_path, steam):  # noqa: F811
    write_options(steam, with_starter())
    game_starter.change(APP_ID, JAPANESE)
    open_game(host, tmp_path, steam)
    page = look(host)
    press(page, advanced_page.OPTIONS)
    explained = top(host)
    assert "Turns on Japanese language and time" in says(explained) and "Added by Furokuya" in says(explained) and "Set by you" in says(explained)
    assert explained.focused().key == "strip done" and text_of(explained) == with_starter()
    explained.copy()
    assert QGuiApplication.clipboard().text() == with_starter() and explained.view.value("note") == "Copied"
    explained.go_back()
    assert open_overlays(host) == [page]


@pytest.mark.parametrize("width", [60, 300, 900])
@pytest.mark.parametrize("text", [
    "", "%command%", '  LANG=ja_JP.UTF-8   "/home/deck/Games/Sample VN/start.sh"  %command% --full ', "x" * 400, "か" * 90 + " " + "W" * 50, " " * 300,
])
def test_a_marked_text_keeps_every_letter_and_fits(text, width):
    font = Font(16)
    lines = broken(font, text, width)
    assert "".join(text[begin:end] for begin, end in lines) == text
    assert all(text_width(font, text[begin:end].rstrip()) <= width + 1 for begin, end in lines)
    assert not any(text[begin].isspace() for begin, _end in lines[1:])
    assert len(lines) <= 1 + 2 * text_width(font, text) // width + text.count(" ")


def test_letters_that_stand_close_together_use_the_whole_line():
    """L and Y side by side are less wide than each of them alone."""
    font, text = Font(16), "LYLYAT " * 60
    for width in range(380, 440, 5):
        lines = broken(font, text, width)
        assert all(text_width(font, text[begin:end + 6]) > width - 1 and text_width(font, text[begin:end - 1]) <= width for begin, end in lines[:-1])


@pytest.mark.parametrize("width, height", [(1280, 800), (1000, 610)])
def test_every_part_has_room_for_its_name_and_its_text(host, tmp_path, steam, width, height):  # noqa: F811
    resize(host.box, width, height)
    write_options(steam, f'SAMPLE="{"a long value " * 12}" LANG=ja_JP.UTF-8 {with_starter()} --{"word" * 30}')
    game_starter.ensure()
    game_starter.change(APP_ID, {**JAPANESE, **game_starter.SETS[GRAPHICS]})
    open_game(host, tmp_path, steam)
    press(look(host), advanced_page.OPTIONS)
    page = top(host)
    panel = next(row for row in page.view.parts if row.key == "panel")
    texts = sorted((part for part in page.view.parts if part.kind == "text" and part.y < panel.y + panel.height), key=lambda part: part.y)
    lines = [part for part in page.view.parts if part.kind == "box" and part.height == 2]
    assert len(texts) > 6 and len(lines) > 3 and max(text.y + text.height for text in texts) <= panel.y + panel.height
    for line in lines:
        assert not any(text.y < line.y + 2 and line.y < text.y + text.height for text in texts)


def test_a_long_word_does_not_start_in_the_middle_of_a_line():
    font, text = Font(16), "gamemoderun " + "x" * 30
    assert [text[begin:end] for begin, end in broken(font, text, text_width(font, text) - 5)] == ["gamemoderun ", "x" * 30]


def test_the_pink_pieces_are_those_of_furokuya():
    pieces = launch_parts.marked("PROTON_LOG=1 %command% " * 12)
    drawn_pieces = marked([(text, number % 2 == 1) for number, text in enumerate(("one two ", "three four ", "five"))], 90, 16)["pieces"]
    assert "".join(piece["text"] for piece in drawn_pieces) == "one two three four five"
    assert "".join(piece["text"] for piece in drawn_pieces if piece["pink"]) == "three four "
    box = marked(pieces, 400, 16)
    wide = marked([("one two ", False), ("three four ", True), ("five", False)], 900, 16)["pieces"]
    assert [piece["x"] for piece in wide[1:]] == [piece["x"] + piece["width"] for piece in wide[:-1]] and len(wide) == 3
    for line in {piece["y"] for piece in box["pieces"]}:
        places = [(piece["x"], piece["x"] + piece["width"]) for piece in box["pieces"] if piece["y"] == line]
        assert places[0][0] == 14 and places[-1][1] <= 400 - 14 + 6  # a space may reach over the edge
        assert all(end == start for (_start, end), (start, _end) in zip(places, places[1:]))
    last = box["pieces"][-1]
    assert box["height"] == last["y"] + last["height"] + 6 and len({piece["y"] for piece in box["pieces"]}) > 2


# ---- all of them together


@pytest.mark.parametrize("width, height", [(1280, 800), (1000, 610)])
def test_a_resize_keeps_the_focus_and_the_note(host, tmp_path, steam, width, height):  # noqa: F811
    open_game(host, tmp_path, steam)
    page = look(host)
    page._focus("items", 2)
    page.note = "A note"
    page.say("A note")
    resize(host.box, width, height)
    wait_until(lambda: page.width < width and page.layout.width == width)
    assert page.focused().name == NAMES[GRAPHICS] and page.view.value("note") == "A note"
    assert all(row["x"] + row["width"] <= page.view.value("sideWidth") + 1 for row in page_rows(page))


def test_keys_and_pad_on_advanced_settings(host, tmp_path, steam):  # noqa: F811
    open_game(host, tmp_path, steam)
    page = look(host)
    assert [does for _button, does in page._hints()] == ["Change", "Back to the game"]
    host._handle_pad_action(ACTION_DOWN)
    assert [does for _button, does in page._hints()][0] == "Turn on"
    before = page.found
    host._handle_pad_action(ACTION_SELECT)
    wait_until(lambda: page.found is not before and not jobs.busy(host))
    assert game_starter.settings(APP_ID) == JAPANESE
    press_key(host.box, Qt.Key.Key_Escape)
    assert not open_overlays(host)
    page = choices(host)
    host._handle_pad_action(ACTION_BACK)
    assert open_overlays(host)[-1].title == advanced_page.TITLE


def test_a_page_that_closes_while_it_reads_is_left_alone(host, tmp_path, steam, monkeypatch):  # noqa: F811
    goes_on, read = threading.Event(), steam_compat.setting
    monkeypatch.setattr(steam_compat, "setting", lambda *args: (goes_on.wait(20), read(*args))[1])
    page = open_game_without_waiting(host, tmp_path, steam)
    for opens in (advanced_page.show, undo_fixes.show, functools.partial(proton_choice.change, back=lambda: None)):
        opens(host, APP_ID, page.game_data)
        top(host).close()
    goes_on.set()
    assert not open_overlays(host)


def open_game_without_waiting(host, tmp_path, steam):  # noqa: F811
    from tests.qt import started_games

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(started_games, "known", lambda host: host.game_page)
        return started_games.open_game(host, tmp_path, steam)
