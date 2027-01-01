"""The page of a game: what it shows for each state, and what a press does at the wrong moment."""

import threading
from types import SimpleNamespace

import pytest
from PIL import Image

from furokuya import luna, steam_guard, steam_launch_options
from furokuya.game_fixes import GE_11, VIDEO, Try
from furokuya.left_copies import LeftCopies
from furokuya.novel_parts import Novel
from furokuya.proton_builds import ProtonUse
from furokuya.qt import fix_words, game_page, how_it_runs, luna_state, patch_question
from furokuya.qt.game_page import BACK, BACKUP_UNREADABLE_NOTE, next_focus, parts_with_room, steam_restore_space_text
from furokuya.qt.how_it_runs import Running
from furokuya.qt.luna_state import LunaState
from furokuya.qt.page_layout import page_layout
from furokuya.qt.patch_run import PatchRun
from furokuya.scan_status import FAILED, ScanStatus
from furokuya.types import PATCH_APPLY, Progress
from tests.qt.helpers import click, find, resize, wait_until

ONE, TWO, SHORTCUT = "900001", "900002", "3000000001"
COPIES = [LeftCopies("An older copy", "It can go.", "In /home/deck/Games", 1, 2048)]
STORY = "A long invented story about a lantern in the rain. " * 60


def status(word="Ready", **more):
    vn = {"vn_id": "v900001", "vndb_url": "https://vndb.org/v900001", "description": "A short story.", **more.pop("vn", {})}
    return {
        "status_word": word, "status_text": word, "is_installed": True, "vn_info": vn, "has_local_patch": word == "Ready",
        "has_vndb_18_patch": word == "Missing",
        "is_patched": word == "Patched", "has_clean_backup": False, **more,
    }


def game(app_id, name, info, **more):
    return {"steam_app_id": app_id, "name": name, "path": "/home/deck/Games/sample", "status_info": info, **more}


@pytest.fixture
def host(empty, monkeypatch):
    """The window with three invented games. Every worker of the page answers at once and finds nothing."""
    monkeypatch.setattr(game_page, "find_left_copies", lambda _path: [])
    monkeypatch.setattr(how_it_runs, "read", lambda *_args: Running())
    monkeypatch.setattr(luna_state, "read", lambda *_args: LunaState(False, False, True, ""))
    host = empty.host
    monkeypatch.setattr(host.vndb_scanner, "details_outdated", lambda _vn: False)
    monkeypatch.setattr(host.vndb_scanner, "stored_details", lambda _vn: {})
    monkeypatch.setattr(host.non_steam_manager, "is_hidden_in_steam", lambda _game: None)
    host.config_manager.config["local_path"] = "/home/deck/patches"
    host.library.populate({
        ONE: game(ONE, "Sample Lantern", status()),
        TWO: game(TWO, "Sample Birds", status("Missing")),
        SHORTCUT: game(SHORTCUT, "Sample Driftwood", status("Clean"), is_non_steam=True, shortcut_app_id=int(SHORTCUT)),
    })
    host.seen = []
    for name in ("run_patch", "run_play", "run_rollback", "run_steam_restore", "run_remove_non_steam", "run_luna_steam_option"):
        monkeypatch.setattr(host, name, lambda *args, _name=name, **_more: host.seen.append((_name, args)))
    host.box = empty
    return host


def show(host, app_id=ONE, ready=True, **changes):
    """Open the page of a game, with other things in its status. ``ready``: the pause after opening is over."""
    host._all_supported_games[app_id]["status_info"].update(changes)
    host.library.press_card(app_id)
    page = host.game_page
    wait_until(lambda: page._luna.can_switch or page.run is not None)
    if ready:
        page._ready_at.clear()
        page._no_clicks_until = 0.0
    return page


def change(host, app_id, info, **more):
    """A scan found something else."""
    host._all_supported_games[app_id] = game(app_id, host._all_supported_games[app_id]["name"], info, **more)
    host.library.refresh_open_game_page()


def settle(item):
    """Wait until an item stands still for three frames."""
    seen = []

    def still():
        seen.append(item.mapToScene(item.boundingRect().topLeft()).y())
        return item.height() > 0 and len(seen) > 3 and len(set(seen[-3:])) == 1

    wait_until(still)


def names(page):
    return [button["key"] for button in page._models["strip"].rows]


def pressed(host):
    return [name for name, _args in host.seen]


def question(answer=None, patch="/home/deck/patches/sample.zip", others=(TWO,)):
    return {
        "patch": patch, "name": "Sample Patch", "answer": answer, "one_of": 0,
        "candidates": [{"app_id": app_id, "name": f"Sample {app_id}"} for app_id in (ONE, *others)],
    }


# ---- small rules


@pytest.mark.parametrize("width,height", [(1280, 756), (1000, 566), (1920, 1036), (800, 476)])
def test_the_columns_and_the_picture_fit_the_page(width, height):
    layout = page_layout(width, height)
    assert layout.margin + layout.story <= layout.actions_at
    assert layout.actions_at + layout.actions + layout.margin == width
    assert 76 <= layout.banner(0) <= height - layout.strip


@pytest.mark.parametrize("before,now,running,wanted", [
    ((["a", "b"], 1), ["x", "b"], False, "b"),
    ((["a", "b", "c"], 1), ["a", "c"], False, "c"),
    ((["Apply patch", "b"], 1), ["Apply patch", "Play"], False, None),
    ((["b", "Apply patch", "c"], 0), ["Apply patch", "c"], False, "c"),
    ((["Apply patch"], 0), ["Apply patch"], False, "Apply patch"),
    ((["a"], 0), ["b"], True, None),
    ((["a"], 0), [], False, None),
])
def test_the_focus_goes_to_the_nearest_button_that_asks_first(before, now, running, wanted):
    index = next_focus(before, now, running)
    assert (now[index] if index >= 0 else None) == wanted


def test_the_parts_around_the_open_one_have_room():
    ids = [str(number) for number in range(12)]
    shown = parts_with_room(ids, "6", page_layout(1000, 566))
    assert "6" in shown and len(shown) == 5
    assert parts_with_room(ids, "11", page_layout(1000, 566))[-1] == "11"


def test_a_fix_on_trial_is_asked_about_in_words():
    assert fix_words.question(Try(VIDEO, GE_11, shown="GE-Proton 11")) == "You tried GE-Proton 11 because of the videos. Did it help?"
    assert fix_words.question(Try("slow", "graphics", shown="Older graphics mode")).startswith("You tried the older graphics mode")


# ---- the strip


@pytest.mark.parametrize("info,word,buttons", [
    (status(), "Ready to patch", ["Apply patch", "Play"]),
    (status(is_installed=False), "Ready to patch", ["Apply patch"]),
    (status("Patched"), "Patched", ["Play", "Re-apply"]),
    (status("Patched", no_patch_needed=True), "Patched", ["Play"]),
    (status("Missing"), "Patch missing", ["Get the patch", "Play"]),
    (status("Checking", checking=True), "Checking", ["Play"]),
    (status("Clean"), None, ["Play"]),
])
def test_the_strip_offers_what_comes_next(host, info, word, buttons):
    page = show(host, ONE)
    change(host, ONE, info)
    assert names(page) == buttons
    if word is not None:
        assert page.view.value("word") == word


def test_the_first_button_of_the_strip_has_the_focus_and_the_hints_say_so(host):
    page = show(host)
    assert page.focused_name() == "Apply patch"
    assert page.hints()[:2] == [("A", "Apply patch"), ("B", BACK)]


def test_a_patch_that_runs_shows_how_far_it_is(host):
    page = show(host)
    run = PatchRun(ONE, "Sample Lantern")
    host._show_run(run)
    assert page.view.value("running") is True and page.view.value("word") == "Patching"
    assert page._names() == [] and page.pose() == "patching"
    assert page.view.value("share") == -1
    host._patch_moved_on(Progress("Applying", PATCH_APPLY, done=400, total=1000))
    assert (page.view.value("count"), page.view.value("percent")) == ("400 of 1,000 files", "40%")
    bar, fill = find(host.box, "gameBar"), find(host.box, "gameBarFill")
    wait_until(lambda: abs(fill.width() - 0.4 * (bar.width() - 4)) < 1)
    assert [step["now"] for step in page._models["steps"].rows] == [False, True, False, False]
    host._show_run(None)
    assert page.view.value("running") is False and "Apply patch" in names(page)


def test_another_game_does_not_show_that_patch_and_the_footer_does(host):
    host._show_run(PatchRun(TWO, "Sample Birds"))
    page = show(host, ONE)
    host._patch_moved_on(Progress("Applying", PATCH_APPLY, done=1, total=2))
    assert page.run is None
    assert host.status.message.startswith("Patching Sample Birds")


def test_a_patch_that_failed_starts_on_its_details(host):
    host._selected_app_id = ONE
    host._patch_result = PatchRun(ONE, "Sample Lantern", step=2, ended=True, worked=False, problem="The archive could not be read.")
    page = show(host)
    assert page.view.value("word") == "Patch failed"
    assert [row["text"] for row in page._models["strip"].rows] == ["Try again", "Show details"]
    assert page.focused_name() == "problem" and page.pose() == "worried"
    assert page._models["picture"].rows == []
    page.press_focused()
    assert host.dialogs.top().title == "Patch failed"
    host.dialogs.top().choose(None)


def test_only_a_game_that_is_patched_is_called_patched(host):
    host._selected_app_id = ONE
    host._patch_result = PatchRun(ONE, "Sample Lantern", step=4, ended=True, worked=True, files=12)
    page = show(host)
    assert page.view.value("word") == "Ready to patch"
    change(host, ONE, status("Patched", has_clean_backup=True))
    assert page.view.value("word") == "All patched!" and page.view.value("line1") == "12 files done."
    assert page.pose() == "done" and page._models["picture"].rows == []


# ---- the lines, the story and the actions


def test_the_actions_stand_in_the_old_order(host, monkeypatch):
    page = show(host, ONE, has_clean_backup=True)
    assert [button.text for button in page.actions()] == [
        "Launch with LunaTranslator", "LunaTranslator in Steam", "Restore backup", "Restore via Steam", "Doesn't run right?",
        "Artwork", "Open on VNDB", "Saves", "Details",
    ]
    page = show(host, SHORTCUT)
    assert [button.text for button in page.actions()] == [
        "Launch with LunaTranslator", "LunaTranslator in Steam", "Doesn't run right?", "Artwork", "Open on VNDB",
        "Remove from Steam", "Saves", "Details",
    ]
    assert [row["text"] for row in page._models["picture"].rows] == [
        "Mark as patched", "Change title", "Change novel", "Hide in Steam", "Hide from library"]
    assert [row["text"] for row in show(host, ONE)._models["picture"].rows] == ["Hide in Steam", "Hide from library"]
    monkeypatch.setattr(host.repo, "questions", [question(answer=ONE)])
    assert "Change patch's game" in [button.text for button in show(host, ONE).actions()]


def test_luna_is_off_until_it_was_looked_up(host, monkeypatch):
    go = threading.Event()
    monkeypatch.setattr(luna_state, "read", lambda *_args: (go.wait(20), LunaState(True, True, True, "Off once Steam is closed"))[1])
    host.library.press_card(ONE)
    page = host.game_page
    launch, switch = page._models["actions"].rows[:2]
    assert (launch["enabled"], switch["enabled"], switch["note"]) == (False, False, "Checking…")
    go.set()
    wait_until(lambda: page._luna.can_launch)
    launch, switch = page._models["actions"].rows[:2]
    assert (launch["enabled"], switch["on"], switch["note"]) == (True, True, "Off once Steam is closed")


def test_notes_stand_below_the_strip(host, monkeypatch):
    monkeypatch.setattr(host.repo, "unused_note", lambda _app_id: "Only sample.zip is installed.")
    monkeypatch.setattr(host.repo, "questions", [question()])
    page = show(host, ONE, backup_unreadable=True)
    page._running = Running(trial=Try(VIDEO, GE_11, shown="GE-Proton 11"))
    page._show_left_copies(COPIES)
    rows = page._models["lines"].rows
    assert [row["key"] for row in rows] == ["question /home/deck/patches/sample.zip", "fix", "note", "backup", "copies"]
    assert rows[3]["line"] == BACKUP_UNREADABLE_NOTE
    assert rows[4]["button"]["text"] == "What is it?"
    page._press("copies")
    assert page.view.value("left") == "copies" and page.view.value("copies")[0]["title"] == "An older copy"
    page._show_left_copies([])
    assert page.view.value("left") == "story"


def test_a_long_story_is_cut_and_opens(host):
    page = show(host, ONE, vn={"description": STORY})
    page.status_info["vn_info"]["description"] = STORY
    page._changed(hold=False)
    text = find(host.box, "gameSynopsis")
    wait_until(lambda: text.property("truncated"))
    short = text.height()
    scroll = find(host.box, "gameScroll")
    wait_until(lambda: scroll.property("contentHeight") <= scroll.height())
    page._press("synopsis")
    wait_until(lambda: text.height() > 2 * short)
    wait_until(lambda: ("R-stick", "Scroll") in page.hints())
    host.handleAction("SCROLL_DOWN")
    wait_until(lambda: scroll.property("contentY") > 20)
    page._press("synopsis")
    wait_until(lambda: scroll.property("contentY") == 0 and text.property("truncated"))


def test_the_details_say_what_is_known(host):
    page = show(host)
    page._show_running(Running("KiriKiri", ProtonUse("GE-Proton 11-3", True), None, True, 2))
    assert page.view.value("runs") == "KiriKiri engine. Runs with GE-Proton 11-3."
    assert [row["note"] for row in page._models["actions"].rows if row["key"] == game_page.FIX] == ["2 fixes on"]
    page._press("details")
    shown = {row["label"]: row["value"] for row in page.view.value("details")}
    assert shown == {"Engine": "KiriKiri", "Proton": "GE-Proton 11-3", "App ID": ONE, "Install path": "/home/deck/Games/sample"}


# ---- changes while the page is looked at


def test_nothing_is_built_again_when_a_scan_ends(host):
    page = show(host)
    before = {name: find(host.box, name) for name in ("game Play", "game details", "gameTitle")}
    page.focus_index = page._names().index("details")
    inserted = []
    for model in page._models.values():
        model.rowsInserted.connect(lambda *_args: inserted.append(1))
        model.modelReset.connect(lambda: inserted.append(1))
    change(host, ONE, status(has_clean_backup=True))
    assert len(inserted) == 1  # Restore backup
    assert page.focused_name() == "details"
    assert all(find(host.box, name) == item for name, item in before.items())


def test_a_click_on_a_button_that_just_moved_does_nothing(host):
    page = show(host)
    change(host, ONE, status(has_clean_backup=True))
    wait_until(lambda: find(host.box, "game details").isVisible())
    click(find(host.box, "game details"))  # another button stood there
    assert page.view.value("left") == "story"
    page.focus_index = page._names().index("details")
    page.press_focused()  # the pad goes to what has the focus
    assert page.view.value("left") == "details"


def test_a_button_that_stays_works_at_once(host):
    page = show(host)
    page._show_running(Running(fixes=1))
    click(find(host.box, "game details"))
    assert page.view.value("left") == "details"


def test_a_double_press_on_a_card_does_not_start_the_patch(host):
    page = show(host, ready=False)
    click(find(host.box, "game Apply patch"))
    page.press_focused()
    assert host.seen == []
    page._ready_at.clear()
    click(find(host.box, "game Apply patch"))
    assert pressed(host) == ["run_patch"]


def test_an_apply_button_that_comes_up_waits(host):
    page = show(host, TWO)
    change(host, TWO, status())
    page._press("Apply patch")
    assert host.seen == []
    assert page.focused_name() not in game_page.AT_ONCE


def test_an_answer_for_a_page_that_was_left_is_dropped(host, monkeypatch):
    go = threading.Event()
    monkeypatch.setattr(game_page, "find_left_copies", lambda _path: COPIES if go.wait(20) else [])
    page = show(host, ONE)
    monkeypatch.setattr(game_page, "find_left_copies", lambda _path: [])
    show(host, TWO)
    go.set()
    wait_until(lambda: not any(thread.name.endswith("left copies") for thread in threading.enumerate()))
    host.box.app.processEvents()
    assert page._left_copies == []


def test_a_game_that_is_gone_closes_the_page_but_not_after_a_failed_scan(host, monkeypatch):
    show(host)
    gone = {key: value for key, value in host._all_supported_games.items() if key != ONE}
    monkeypatch.setattr(host, "_all_supported_games", gone)
    monkeypatch.setattr(host.repo, "scan_status", ScanStatus(FAILED, "The folder could not be read."), raising=False)
    host.library.refresh_open_game_page()
    assert host.pages.gameOpen is True
    monkeypatch.setattr(host.repo, "scan_status", None, raising=False)
    host.library.refresh_open_game_page()
    assert host.pages.gameOpen is False
    assert host.status.message == "Sample Lantern is no longer in the library."


# ---- questions


def test_remove_is_asked_in_the_strip(host):
    page = show(host, SHORTCUT)
    page.focus_index = page._names().index("Remove from Steam")
    page.press_focused()
    assert page.view.value("word") == "Remove from Steam?" and page.view.value("faded") is True
    assert page.hints() == [("A", "Keep it"), ("B", "Cancel")]
    click(find(host.box, "game details"))
    assert page.view.value("left") == "story"
    host.handleAction("BACK")
    assert host.pages.gameOpen is True and page.focused_name() == "Remove from Steam" and host.seen == []
    page.press_focused()
    host.handleAction("RIGHT")
    host.handleAction("SELECT")
    assert pressed(host) == ["run_remove_non_steam"]
    assert page.view.value("faded") is False


def test_the_question_which_game_a_patch_is_for(host, monkeypatch):
    stored = []
    monkeypatch.setattr(patch_question, "_store", lambda _app, _question, choice: choice is None or stored.append(choice))
    monkeypatch.setattr(host.repo, "questions", [question(others=(ONE,))])
    host.repo.questions[0]["candidates"] = [{"app_id": TWO, "name": "Sample Birds"}, {"app_id": ONE, "name": "Sample Lantern"}]
    page = show(host, TWO)
    assert page.view.value("word") == "Is this your patch?" and page.pose() == "question"
    host.handleAction("SELECT")
    assert page.view.value("choosing") is True
    assert page.focused_name() == f"cover {TWO}"
    assert [row["name"] for row in page._models["covers"].rows] == ["Sample Birds", "Sample Lantern", "None of these games"]
    host.handleAction("BACK")
    assert page.view.value("choosing") is False and host.seen == []
    host.handleAction("SELECT")
    click(find(host.box, "game cover "))
    assert stored == [""]


def test_library_works_behind_a_question(host):
    page = show(host, SHORTCUT)
    page._ask_remove()
    click(find(host.box, "gameBack"))
    assert host.pages.gameOpen is False and host.seen == [] and page.confirming is False


@pytest.mark.parametrize("gone", [False, True])
def test_news_waits_for_the_answer(host, monkeypatch, gone):
    page = show(host, ONE, has_clean_backup=True)
    page._press("Restore backup")
    dialog = host.dialogs.top()
    if gone:
        monkeypatch.setattr(host, "_all_supported_games", {})
        host.library.refresh_open_game_page()
    else:
        change(host, ONE, status("Patched", has_clean_backup=True))
    assert page.refresh_due is True and page.view.value("word") == "Ready to patch"
    dialog.press("Restore")
    if gone:
        assert host.dialogs.top().title == "Nothing was changed" and host.seen == []
        assert host.pages.gameOpen is False
        host.dialogs.top().choose(None)
    else:
        assert host.seen[0][1][0] is host._all_supported_games[ONE]
        assert page.view.value("word") == "Patched"


def test_the_measured_size_comes_into_the_open_question(host, monkeypatch):
    go = threading.Event()
    monkeypatch.setattr(game_page, "steam_restore_space_text", lambda _path: "It can need 2 GB." if go.wait(20) else "")
    page = show(host)
    page._press("Restore via Steam")
    dialog = host.dialogs.top()
    assert dialog.extra.startswith("Measuring")
    buttons = find(host.box, "dialogButton1")
    settle(buttons)
    before = buttons.mapToScene(buttons.boundingRect().topLeft()).y()
    go.set()
    wait_until(lambda: dialog.extra == "It can need 2 GB.")
    after = find(host.box, "dialogButton1")
    settle(after)
    assert after.mapToScene(after.boundingRect().topLeft()).y() == before
    dialog.choose(False)


def test_the_luna_switch_asks_and_stays_until_it_is_done(host):
    page = show(host)
    page._press(game_page.LUNA_SWITCH)
    assert host.dialogs.top().title == "Write launch option"
    host.dialogs.top().press("Write")
    assert host.seen[0][0] == "run_luna_steam_option" and host.seen[0][1][2] is True
    assert page._models["actions"].rows[1]["on"] is False


# ---- the parts of a novel, the pad and the picture


def test_the_page_leads_to_every_part(host, monkeypatch):
    novel = Novel("Sample", ((ONE, "Lantern"), (TWO, "Birds")))
    monkeypatch.setattr(host.library, "novel_of", lambda app_id: novel if app_id in (ONE, TWO) else None)
    page = show(host)
    assert [row["text"] for row in page._models["parts"].rows] == ["Lantern", "Birds"]
    assert ("L1 R1", "Other games") in page.hints()
    host.handleAction("NEXT_TAB")
    assert page.app_id == TWO
    click(find(host.box, f"game part {ONE}"))
    assert page.app_id == ONE and page.focused_name() == f"part {ONE}"
    page._reapply()
    host.game_page.next_part(1)
    assert page.app_id == ONE
    host.dialogs.top().choose(False)


@pytest.mark.parametrize("size", [(1280, 800), (1000, 610)])
def test_the_pad_reaches_every_button_and_it_is_large_enough(host, size):
    resize(host.box, *size)
    page = show(host, SHORTCUT)
    wait_until(lambda: page.layout.width == size[0])
    page.focus_index = 0
    reached = {page.focused_name()}
    for _press in range(len(page._names())):
        host.handleAction("RIGHT")
        reached.add(page.focused_name())
    assert reached == set(page._names())
    for name in page._names():
        item = find(host.box, f"game {name}")
        assert item.isVisible() and item.height() >= 44 and item.width() >= 44, name


def test_the_ring_scrolls_into_sight(host):
    page = show(host, ONE)
    page.status_info["vn_info"]["description"] = STORY
    page._synopsis_open = True
    page._changed(hold=False)
    scroll, more = find(host.box, "gameScroll"), find(host.box, "game synopsis")
    wait_until(lambda: scroll.property("contentHeight") > 2 * scroll.height())
    page.focus_index = page._names().index("synopsis") - 1
    host.handleAction("DOWN")
    assert page.focused_name() == "synopsis"
    wait_until(lambda: 0 <= more.mapToItem(scroll, more.boundingRect().topLeft()).y() <= scroll.height() - more.height())


def test_the_picture_is_made_away_from_the_window(host, monkeypatch, tmp_path):
    monkeypatch.setattr(host.cover_manager, "cache_dir", tmp_path)
    hero = host.cover_manager.get_cached_hero_path(ONE)
    hero.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (1920, 620), "#336699").save(hero, "JPEG")
    threads = []
    maker = host.game_page.banner._maker
    make = maker._make
    monkeypatch.setattr(maker, "_make", lambda wanted: (threads.append(threading.current_thread()), make(wanted))[1])
    page = show(host)
    wait_until(lambda: page.view.value("url") != "")
    assert threads and threading.main_thread() not in threads
    first = page.view.value("url")
    page.note_art(ONE)  # a newer file: another address, so Qt does not keep the old picture
    wait_until(lambda: page.view.value("url") != first)
    page._press("Restore via Steam")
    assert host.dialogs.top().backdrop.startswith("image://picture/behind")
    host.dialogs.top().choose(False)


def test_when_only_apply_is_left_nothing_has_the_focus_until_it_is_moved(host):
    page = show(host)
    page.focus_index = next_focus((["An action that is gone"], 0), ["Apply patch"], False)
    page._tell_focus()
    assert page.focused_name() == ""
    host.handleAction("SELECT")
    change(host, ONE, status(is_patched=False))  # a scan does not give it the focus either
    host.handleAction("SELECT")
    assert host.seen == []
    host.handleAction("DOWN")
    page.focus_index = page._names().index("Apply patch")
    host.handleAction("SELECT")
    assert pressed(host) == ["run_patch"]


def test_another_size_does_not_end_the_wait_of_a_new_apply(host):
    page = show(host, TWO)
    resize(host.box, 1280, 800)
    change(host, TWO, status())
    resize(host.box, 1000, 610)
    wait_until(lambda: page.layout.width == 1000)
    button = find(host.box, "game Apply patch")
    settle(button)
    page._ready_at = {name: ready + 60 for name, ready in page._ready_at.items()}  # the moment does not pass
    page._no_clicks_until = 0.0
    assert "Apply patch" in page._ready_at
    click(button)
    assert host.seen == []


def test_a_short_story_needs_no_button(host):
    page = show(host)
    text = find(host.box, "gameSynopsis")
    wait_until(lambda: text.property("text") == "A short story.")
    assert "synopsis" not in page._names() and not text.property("truncated")


@pytest.mark.parametrize("vn, there", [
    ({"vn_id": "", "vndb_url": ""}, False), ({"vn_id": "v900001", "vndb_url": ""}, True),
    ({"vn_id": "", "vndb_url": "https://vndb.org/v900001"}, True),
])
def test_vndb_is_only_offered_with_an_address(host, vn, there):
    page = show(host, TWO)
    change(host, TWO, status("Missing", vn=vn))
    texts = [button.text for button in page.actions()]
    assert ("Get the patch" in names(page)) is there and ("Open on VNDB" in texts) is there


def test_the_restore_via_steam_asks_without_a_folder_too(host):
    page = show(host)
    change(host, ONE, {**status(), "has_clean_backup": True}, path="")
    page._steam_restore()
    dialog = host.dialogs.top()
    assert dialog.title == "Restore via Steam" and dialog.extra == "" and "free" not in dialog.body
    assert host.seen == []


def test_the_free_space_is_named_and_when_it_is_short(tmp_path, monkeypatch):
    (tmp_path / "game.exe").write_bytes(b"x" * 4096)
    for free, short in ((1000, True), (10**9, False)):
        monkeypatch.setattr("shutil.disk_usage", lambda _path, free=free: SimpleNamespace(total=10**10, used=10**9, free=free))
        text = steam_restore_space_text(tmp_path)
        assert "4.0 KB" in text and "free now" in text and ("may not be enough" in text) is short
    monkeypatch.setattr("shutil.disk_usage", lambda _path: (_ for _ in ()).throw(OSError("no answer")))
    assert "free now" not in steam_restore_space_text(tmp_path) and steam_restore_space_text("") == ""


def test_a_size_that_comes_after_the_question_changes_nothing(host, monkeypatch):
    go, later, queued = threading.Event(), host.run_on_main_thread, []

    def slow(_path):
        go.wait(20)
        return "It can need 2 GB."

    def on_main_thread(call, *args):
        later(call, *args)
        queued.append(args)

    monkeypatch.setattr(game_page, "steam_restore_space_text", slow)
    page = show(host, status_word="Patched", is_patched=True)
    page._press("Restore via Steam")
    host.dialogs.top().choose(False)
    page._press("Re-apply")
    asked = host.dialogs.top()
    before = (asked.title, asked.extra)
    monkeypatch.setattr(host, "run_on_main_thread", on_main_thread)
    go.set()
    wait_until(lambda: ("It can need 2 GB.",) in queued and host._gui_queue.empty())
    assert host.dialogs.top() is asked and (asked.title, asked.extra) == before and page.confirming and host.seen == []


def test_nothing_known_about_how_it_runs_shows_nothing(host):
    page = show(host)
    page._press("details")
    words = " ".join(f"{row['label']} {row['value']}" for row in page.view.value("details")) + str(page.view.value("runs") or "")
    assert not any(word in words for word in ("ngine", "Runs with", "Last ran"))


def test_a_game_that_needs_no_patch_is_not_asked_about(host, monkeypatch):
    monkeypatch.setattr(host.repo, "questions", [question(others=(SHORTCUT,))])
    page = show(host, SHORTCUT)
    assert page.view.value("word") == "Is this your patch?"
    change(host, SHORTCUT, status("Patched", no_patch_needed=True), is_non_steam=True, shortcut_app_id=int(SHORTCUT))
    assert page.view.value("word") == "Patched" and names(page) == ["Play"]


@pytest.mark.parametrize("size", [(1280, 800), (1000, 610), (800, 520), (760, 500)])
@pytest.mark.parametrize("marked", [True, False])
def test_the_buttons_on_the_picture_fit(host, size, marked):
    resize(host.box, *size)
    host.config_manager.note_steam_hiding(int(SHORTCUT), "hidden")
    page = show(host, SHORTCUT)
    change(host, SHORTCUT, status("Patched" if marked else "Clean", no_patch_needed=marked),
           is_non_steam=True, shortcut_app_id=int(SHORTCUT))
    wait_until(lambda: page.layout.width == host.box.window.width())
    keys = [row["key"] for row in page._models["picture"].rows]
    assert len(keys) == 5
    settle(find(host.box, f"game {keys[-1]}"))
    places = [item.mapRectToScene(item.boundingRect()) for item in (find(host.box, name) for name in ("gameBack", *(f"game {key}" for key in keys)))]
    assert all(left.right() <= right.left() for left, right in zip(places, places[1:]))
    assert places[0].left() >= 0 and places[-1].right() <= host.box.window.width()


def test_the_link_to_vndb_and_the_search_for_a_fix(host, monkeypatch):
    opened, looked = [], []
    monkeypatch.setattr(game_page, "open_link", lambda _app, url: opened.append(url))
    monkeypatch.setattr(host, "find_fix", lambda: looked.append(1))
    page = show(host)
    page._open_vndb()
    page._find_fix()
    assert opened == ["https://vndb.org/v900001"] and looked == [1]


def test_turning_luna_off_says_what_stays(host, monkeypatch):
    monkeypatch.setattr(luna_state, "read", lambda *_args: LunaState(True, True, True, ""))
    page = show(host)
    page._switch_luna()
    asked = host.dialogs.top()
    assert asked.title == "Remove launch option" and "Other launch-option text stays." in asked.body
    asked.choose(True)
    assert pressed(host) == ["run_luna_steam_option"] and host.seen[0][1][2] is False


def test_a_very_long_title_gets_smaller_letters(host):
    page = show(host)
    large = page.view.value("titleSize")
    change(host, ONE, status())
    host._all_supported_games[ONE]["name"] = "A very long invented title that goes on and on " * 4
    host.library.refresh_open_game_page()
    assert page.view.value("titleSize") < large


def refuse(*_args, **_kw):
    raise OSError("the file is locked")


def test_what_luna_says_while_something_cannot_be_read(host, monkeypatch):
    monkeypatch.undo()
    monkeypatch.setattr(luna, "remember_protontricks_command", refuse)
    monkeypatch.setattr(luna, "can_launch_with_luna", refuse)
    monkeypatch.setattr(luna, "luna_is_installed", refuse)
    monkeypatch.setattr(steam_launch_options, "read_luna_launch_option", refuse)
    monkeypatch.setattr(host.steam_scanner, "get_steam_root", lambda: None)
    monkeypatch.setattr(steam_guard, "pending_for_app", refuse)
    sample = {"name": "Sample Lantern"}
    assert luna_state.read(host, ONE, sample) == LunaState(False, False, False, luna_state.UNREADABLE)
    monkeypatch.setattr(steam_guard, "pending_for_app", lambda *_a, **_kw: [{"enabled": True}])
    assert luna_state.read(host, ONE, sample).says == "On once Steam is closed"
    monkeypatch.setattr(steam_guard, "pending_for_app", lambda *_a, **_kw: [{"enabled": True}, {"enabled": False}])
    assert luna_state.read(host, ONE, sample).says == "Off once Steam is closed"
    assert luna_state.read(host, "sample", sample).option_on is False
