"""What the page of a game changes in Steam, on the files of a small Steam folder."""

import os
import socket
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import vdf

from furokuya import game_starter, luna, steam_connection, steam_guard, steam_live
from furokuya.config_manager import ConfigManager
from furokuya.controller_manager import ACTION_BACK
from furokuya.exceptions import LunaError, SteamFileError, SteamLiveError
from furokuya.non_steam_manager import calculate_shortcut_appid
from furokuya.qt import closing, connection_question, how_it_runs, jobs, links, luna_state, outside, steam_gate
from furokuya.qt.action_state import RESCAN_BUSY_MESSAGE, WAITING_FOR_STEAM_MESSAGE, game_action_blocked
from furokuya.qt.how_it_runs import Running
from furokuya.qt.luna_state import LunaState
from furokuya.qt.start_settings import LANGUAGE, Change, Recording
from furokuya.qt.theme import COLOR_ERROR, COLOR_SUCCESS
from furokuya.steam_compat import Place
from tests.qt.helpers import wait_until

ONE, SHORTCUT, OTHER = "900001", "3000000001", "3000000002"
ACCOUNT = 10001


@pytest.fixture
def steam(tmp_path, monkeypatch):
    """Steam's folder, and a Steam that runs or not. ``stays``: it does not exit when it is asked to."""
    root = tmp_path / "Steam"
    config = root / "userdata" / str(ACCOUNT) / "config"
    (config / "grid").mkdir(parents=True)
    (root / "config").mkdir()
    users = {"users": {str(76561197960265728 + ACCOUNT): {"AccountName": "sample", "MostRecent": "1"}}}
    (root / "config" / "loginusers.vdf").write_text(vdf.dumps(users))
    apps = {ONE: {"LaunchOptions": "gamemoderun %command%"}}
    (config / "localconfig.vdf").write_text(
        vdf.dumps({"UserLocalConfigStore": {"Software": {"Valve": {"Steam": {"apps": apps}}}}}, pretty=True))
    entries = {
        str(place): {"appid": int(app_id) - 0x100000000, "AppName": name, "Exe": f'"/games/{name}/game.exe"', "LaunchOptions": ""}
        for place, (app_id, name) in enumerate(((SHORTCUT, "Sample Driftwood"), (OTHER, "Sample Harbor")))
    }
    (config / "shortcuts.vdf").write_bytes(vdf.binary_dumps({"shortcuts": entries}))
    share = tmp_path / "share"
    share.mkdir()
    monkeypatch.setenv("FUROKUYA_SHARE_DIR", str(share))
    state = SimpleNamespace(root=root, config=config, share=share, running=False, stays=False, asked=[], game_mode=False)
    client = steam_guard.SteamClient(pid=4242, flatpak=False)

    def run(command, **_more):
        state.asked.append(command)
        state.running = state.stays

    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: state.running)
    monkeypatch.setattr(steam_guard, "running_steam_clients", lambda **_kw: [client] if state.running else [])
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: state.game_mode)
    monkeypatch.setattr(steam_guard, "steam_shutdown_command", lambda flatpak=False: ["steam", "-shutdown"])
    monkeypatch.setattr(steam_guard, "subprocess", SimpleNamespace(
        run=run, SubprocessError=steam_guard.subprocess.SubprocessError, TimeoutExpired=steam_guard.subprocess.TimeoutExpired,
        DEVNULL=steam_guard.subprocess.DEVNULL))
    monkeypatch.setattr(steam_live, "connect", lambda: None)
    return state


@pytest.fixture
def host(empty, steam, monkeypatch):
    monkeypatch.setattr(how_it_runs, "read", lambda *_args: Running())
    monkeypatch.setattr(luna_state, "read", lambda *_args: LunaState(False, False, True, ""))
    host = empty.host
    monkeypatch.setattr(host.vndb_scanner, "details_outdated", lambda _vn: False)
    monkeypatch.setattr(host.vndb_scanner, "stored_details", lambda _vn: {})
    monkeypatch.setattr(host.steam_scanner, "get_steam_root", lambda: steam.root)
    monkeypatch.setattr(host.non_steam_manager, "steam_root", steam.root)
    monkeypatch.setattr(host.non_steam_manager, "is_hidden_in_steam", host.config_manager.hidden_in_steam)
    host.config_manager.config["local_path"] = "/home/deck/patches"
    host.config_manager.config[connection_question.ASKED_KEY] = True
    host.scans = []
    monkeypatch.setattr(host, "refresh_data", lambda manual=False: host.scans.append(manual))
    host.box = empty
    return host


def shown(host, app_id=SHORTCUT, name="Sample Driftwood", word="Missing"):
    """The page of a game that is not from Steam, or of one from Steam."""
    own = app_id != ONE
    info = {"status_word": word, "status_text": word, "is_installed": True, "is_patched": word == "Patched",
            "vn_info": {}, "has_local_patch": word == "Ready", "has_vndb_18_patch": word == "Missing", "has_clean_backup": False}
    game = {"steam_app_id": app_id, "name": name, "path": f"/games/{name}", "status_info": info, "is_installed": True}
    if own:
        game.update(is_non_steam=True, shortcut_app_id=int(app_id), exe_path=f"/games/{name}/game.exe")
    host.library.populate({app_id: game})
    host.library.press_card(app_id)
    page = host.game_page
    wait_until(lambda: page._luna.can_switch)
    page._ready_at.clear()
    page._no_clicks_until = 0.0
    return page


def options(steam):
    data = vdf.loads((steam.config / "localconfig.vdf").read_text())
    return data["UserLocalConfigStore"]["Software"]["Valve"]["Steam"]["apps"][ONE]["LaunchOptions"]


def shortcuts(steam):
    return [entry["AppName"] for entry in vdf.binary_loads((steam.config / "shortcuts.vdf").read_bytes())["shortcuts"].values()]


def have_luna(steam):
    exe = luna.luna_exe_path(steam.share)
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"MZ")


def footer(host):
    return host.lbl_status.cget("text")


def top(host):
    wait_until(lambda: host.dialogs.top() is not None)
    return host.dialogs.top()


def still(host):
    wait_until(lambda: not jobs.running(host) and host._gui_queue.empty())


def remove(host, name="Sample Driftwood", app_id=SHORTCUT):
    host.run_remove_non_steam(app_id, {"name": name, "shortcut_app_id": int(app_id), "exe_path": f"/games/{name}/game.exe"})


# ---- the gate


def test_with_steam_closed_the_change_is_written_at_once(host, steam):
    remove(host)
    still(host)
    assert shortcuts(steam) == ["Sample Harbor"] and host.dialogs.top() is None
    assert footer(host).startswith("✅ ") and host.scans == [False]
    assert host._rescan_pending and game_action_blocked(host)  # until the scan shows the new library


def test_on_the_desktop_a_no_changes_nothing(host, steam):
    steam.running = True
    before = (steam.config / "shortcuts.vdf").read_bytes()
    remove(host)
    asked = top(host)
    wait_until(lambda: not jobs.busy(host))
    assert asked.title == "Steam is running" and asked.body.count("Removing this shortcut changes Steam's config files.") == 1
    assert asked.button_texts() == ["Cancel", "Exit Steam and apply"]
    assert game_action_blocked(host) and footer(host) == WAITING_FOR_STEAM_MESSAGE
    host._handle_controller_action(ACTION_BACK)
    assert footer(host) == "Steam is running, so nothing was changed." and steam.asked == []
    assert (steam.config / "shortcuts.vdf").read_bytes() == before and steam_guard.load_pending() == []
    assert not closing.steam_wait_active(host)


def test_exit_steam_and_apply_writes_only_after_steam_is_gone(host, steam):
    steam.running = steam.stays = True
    remove(host)
    top(host).press("Exit Steam and apply")
    waiting = top(host)
    assert waiting.title == "Waiting for Steam to exit" and waiting.button_texts() == ["Stop waiting"]
    wait_until(lambda: steam.asked == [["steam", "-shutdown"]])
    assert len(shortcuts(steam)) == 2
    steam.running = False
    wait_until(lambda: shortcuts(steam) == ["Sample Harbor"])
    still(host)
    assert host.dialogs.top() is None and not closing.steam_wait_active(host)


def test_stop_waiting_leaves_the_files_alone(host, steam):
    steam.running = steam.stays = True
    remove(host)
    top(host).press("Exit Steam and apply")
    wait_until(lambda: steam.asked)
    top(host).press("Stop waiting")
    assert footer(host) == steam_guard.STOPPED_WAITING_MESSAGE and not closing.steam_wait_active(host)
    wait_until(lambda: not [thread for thread in threading.enumerate() if thread.name == "FurokuyaSteamShutdown"])
    steam.running = False
    still(host)
    assert len(shortcuts(steam)) == 2


@pytest.mark.parametrize("answer, reason", [
    (lambda **_kw: (False, "Steam did not close in time."), "Steam did not close in time."),
    (lambda **_kw: (_ for _ in ()).throw(OSError("no steam command")), "no steam command"),
], ids=["steam stays open", "steam cannot be asked"])
def test_a_steam_that_stays_open_is_said(host, steam, monkeypatch, answer, reason):
    steam.running = True
    monkeypatch.setattr(steam_guard, "shutdown_steam", answer)
    given_up = []
    steam_gate.gate_steam_write(
        host, {"kind": "clear_luna"}, lambda: pytest.fail("written"), action="Removing", on_cancel=lambda: given_up.append(1))
    top(host).press("Exit Steam and apply")
    wait_until(lambda: given_up)
    assert host.dialogs.top().title == "Steam is still running" and host.dialogs.top().body == footer(host) == reason
    assert not closing.steam_wait_active(host)


def test_a_second_change_is_refused_while_one_waits(host, steam):
    steam.running = True
    change = {"kind": "clear_luna", "wrapper_path": "/w/luna-launch"}
    assert steam_gate.gate_steam_write(host, change, lambda: None, action="One") == steam_gate.ASKING
    refused = []
    assert steam_gate.gate_steam_write(host, change, lambda: None, action="Two", on_cancel=lambda: refused.append(1)) == steam_gate.BUSY
    assert refused == [1] and footer(host) == WAITING_FOR_STEAM_MESSAGE and len(host._open_overlays) == 1


def test_a_steam_that_closes_right_after_stop_waiting_changes_nothing(host, steam, monkeypatch):
    steam.running = True
    ended = threading.Event()

    def shutdown_steam(stop, **_kw):
        stop.wait(30)
        ended.set()
        return True, ""

    monkeypatch.setattr(steam_guard, "shutdown_steam", shutdown_steam)
    remove(host)
    top(host).press("Exit Steam and apply")
    top(host).press("Stop waiting")
    wait_until(lambda: ended.is_set() and "FurokuyaSteamShutdown" not in [thread.name for thread in threading.enumerate()])
    still(host)
    assert len(shortcuts(steam)) == 2 and host.dialogs.top() is None and not host._steam_gate_busy


@pytest.mark.parametrize("waiting", [False, True])
def test_closing_gives_the_change_up_and_says_so_to_its_caller(host, steam, waiting):
    steam.running = steam.stays = True
    given_up = []
    steam_gate.gate_steam_write(
        host, {"kind": "clear_luna"}, lambda: pytest.fail("written"), action="Removing", on_cancel=lambda: given_up.append(1))
    if waiting:
        top(host).press("Exit Steam and apply")
        wait_until(lambda: steam.asked)
    host.close_from_signal()
    assert host._destroyed and given_up == [1]


def test_the_start_looks_for_changes_that_waited(host, monkeypatch):
    planned = []
    monkeypatch.setattr(host, "after", lambda delay, act: planned.append((delay, act.__name__)))
    host.schedule_first_scan()
    assert (800, "_apply_pending_steam_changes") in planned


def test_in_game_mode_the_change_waits_in_the_queue(host, steam):
    steam.running = steam.game_mode = True
    remove(host)
    wait_until(lambda: steam_guard.load_pending())
    still(host)
    assert [change["kind"] for change in steam_guard.load_pending()] == ["remove_shortcut"]
    assert footer(host).endswith(f"{steam_guard.PENDING_LABEL}.") and host.dialogs.top() is None
    assert len(shortcuts(steam)) == 2
    # Once Steam is closed the window applies it, and reads the library again.
    steam.running = False
    host._apply_pending_steam_changes()
    wait_until(lambda: steam_guard.load_pending() == [] and host.scans)
    assert shortcuts(steam) == ["Sample Harbor"] and footer(host) == "Applied 1 pending Steam change(s)."


def test_a_waiting_change_that_fails_is_told_once_and_leaves_nothing_running(host, steam):
    steam_guard.queue_change({"kind": "remove_shortcut", "app_name": "Sample Harbor", "appid_32": int(OTHER)}, steam_root=steam.root)
    (steam.config / "shortcuts.vdf").write_bytes(b"broken")
    host.lbl_status.configure(text="Something else")
    host._apply_pending_steam_changes()
    assert footer(host) == "Something else"  # nobody pressed anything
    assert top(host).title == "Pending Steam changes"
    still(host)
    assert not host.progress_bar.busy and (steam.config / "shortcuts.vdf").read_bytes() == b"broken"
    top(host).press("OK")
    host._apply_pending_steam_changes()
    still(host)
    assert host.dialogs.top() is None


def test_off_takes_back_an_on_that_still_waits(host, steam):
    have_luna(steam)
    steam.running = steam.game_mode = True
    host.run_luna_steam_option(ONE, {}, True)
    host.run_luna_steam_option(ONE, {}, False)
    assert [change["enabled"] for change in steam_guard.load_pending()] == [False]
    steam.running = False
    host._apply_pending_steam_changes()
    wait_until(lambda: steam_guard.load_pending() == [])
    still(host)
    assert options(steam) == "gamemoderun %command%"


def test_steam_that_starts_again_keeps_the_change_waiting(host, steam, monkeypatch):
    """It was closed when the window looked, and runs again when the worker comes to it."""
    steam_guard.queue_change({"kind": "remove_shortcut", "app_name": "Sample Harbor", "appid_32": int(OTHER)}, steam_root=steam.root)
    begin = host._start_mutation

    def late(task):
        steam.running = True
        begin(task)

    monkeypatch.setattr(host, "_start_mutation", late)
    host._apply_pending_steam_changes()
    still(host)
    assert len(shortcuts(steam)) == 2 and len(steam_guard.load_pending()) == 1


def test_a_shortcut_is_removed_once_for_two_presses(host, steam, monkeypatch):
    calls, go_on = [], threading.Event()

    def slow(**_kw):
        calls.append(1)
        go_on.wait(30)
        return True, "Removed."

    monkeypatch.setattr(host.non_steam_manager, "remove_non_steam_game", slow)
    remove(host)
    remove(host)
    remove(host, "Sample Harbor", OTHER)
    go_on.set()
    still(host)
    assert calls == [1]


def test_an_older_change_that_waits_goes_first(host, steam):
    steam_guard.queue_change({"kind": "remove_shortcut", "app_name": "Sample Harbor", "appid_32": int(OTHER)}, steam_root=steam.root)
    remove(host)
    still(host)
    assert shortcuts(steam) == [] and steam_guard.load_pending() == []


def test_changes_that_belong_together_wait_together(host, steam):
    steam.running = steam.game_mode = True
    first, second = ({"kind": "remove_shortcut", "app_name": name, "appid_32": int(app_id)}
                     for app_id, name in ((SHORTCUT, "Sample Driftwood"), (OTHER, "Sample Harbor")))
    done = steam_gate.gate_steam_write(host, first, lambda: pytest.fail("written"), action="Removing", more=(second,))
    assert done == steam_gate.QUEUED
    assert [change["app_name"] for change in steam_guard.load_pending()] == ["Sample Driftwood", "Sample Harbor"]


def test_what_waits_is_only_named_while_steam_runs(host, steam):
    steam_guard.queue_change({"kind": "remove_shortcut", "app_name": "Sample Harbor", "appid_32": int(OTHER)}, steam_root=steam.root)
    steam.running = True
    host._apply_pending_steam_changes()
    assert footer(host) == f"1 Steam change(s) {steam_guard.PENDING_LABEL}." and not jobs.busy(host)


def test_waiting_changes_are_tried_once_each_time_steam_closes(host, steam, monkeypatch):
    steam_guard.queue_change({"kind": "remove_shortcut", "app_name": "Sample Harbor", "appid_32": int(OTHER)}, steam_root=steam.root)
    tries = []
    monkeypatch.setattr(host, "_apply_pending_steam_changes", lambda: tries.append(1))

    def look():
        outside.apply_when_closed(host)
        wait_until(lambda: not host._looking_at_steam)

    look()
    look()
    assert len(tries) == 1
    steam.running = True
    look()
    steam.running = False
    look()
    assert len(tries) == 2


def test_a_scan_that_began_while_steam_closed_is_not_overtaken(host, steam):
    steam.running = steam.stays = True
    remove(host)
    top(host).press("Exit Steam and apply")
    wait_until(lambda: steam.asked)
    host._rescan_pending = True
    steam.running = False
    wait_until(lambda: not closing.steam_wait_active(host))
    assert footer(host) == RESCAN_BUSY_MESSAGE and not jobs.busy(host) and len(shortcuts(steam)) == 2


# ---- removing a game


@pytest.mark.parametrize("same", ["title", "title and file"])
def test_only_the_shortcut_that_was_chosen_goes(host, steam, same):
    data = vdf.binary_loads((steam.config / "shortcuts.vdf").read_bytes())
    other = data["shortcuts"]["1"]
    other["AppName"] = "Sample Driftwood"
    if same == "title and file":
        other["Exe"] = data["shortcuts"]["0"]["Exe"]
    (steam.config / "shortcuts.vdf").write_bytes(vdf.binary_dumps(data))
    remove(host)
    still(host)
    left = vdf.binary_loads((steam.config / "shortcuts.vdf").read_bytes())["shortcuts"]
    assert [entry["appid"] % 0x100000000 for entry in left.values()] == [int(OTHER)]


def test_a_removal_that_waited_is_dropped_when_steam_does_it_itself(host, steam, monkeypatch):
    change = {"kind": "remove_shortcut", "app_name": "Sample Driftwood", "appid_32": int(SHORTCUT),
              "exe_path": "/games/Sample Driftwood/game.exe"}
    steam_guard.queue_change(change, steam_root=steam.root)
    steam.running = True
    monkeypatch.setattr(host.non_steam_manager, "remove_from_running_steam", lambda **_kw: "Removed.")
    remove(host)
    wait_until(lambda: host.scans)
    assert steam_guard.load_pending() == []


def test_a_removal_that_fails_is_said(host, monkeypatch):
    monkeypatch.setattr(host.non_steam_manager, "remove_non_steam_game", lambda **_kw: (False, "No such shortcut"))
    remove(host)
    assert top(host).title == "Could not remove the shortcut" and top(host).body == "No such shortcut"
    still(host)
    assert footer(host) == "❌ No such shortcut" and host.lbl_status.cget("text_color") == COLOR_ERROR and host.scans == []


def test_the_running_steam_removes_it_itself(host, steam, monkeypatch):
    steam.running = True
    monkeypatch.setattr(host.non_steam_manager, "remove_from_running_steam", lambda **_kw: "Removed Sample Driftwood.")
    remove(host)
    wait_until(lambda: host.scans)
    assert footer(host) == "✅ Removed Sample Driftwood." and host.dialogs.top() is None and steam.asked == []


def test_the_question_says_why_steam_has_to_close(host, steam, monkeypatch):
    steam.running = True
    monkeypatch.setattr(host.non_steam_manager, "remove_from_running_steam", MagicMock(side_effect=SteamLiveError("Steam said no.")))
    remove(host)
    assert top(host).title == "Steam is running" and top(host).body.startswith("Steam said no.\n\n")


def test_the_page_asks_before_it_removes(host, steam):
    page = shown(host)
    page._ask_remove()
    assert page.confirming and len(shortcuts(steam)) == 2
    page.answer(True)
    still(host)
    assert shortcuts(steam) == ["Sample Harbor"]


# ---- the option for LunaTranslator


def test_the_option_is_written_beside_what_the_user_has_and_taken_out_again(host, steam):
    have_luna(steam)
    host.run_luna_steam_option(ONE, {"name": "Sample VN"}, True)
    still(host)
    assert options(steam) == f'gamemoderun "{luna.luna_wrapper_path()}" %command%' and host.lbl_status.cget("text_color") == COLOR_SUCCESS
    host.run_luna_steam_option(ONE, {"name": "Sample VN"}, False)
    still(host)
    assert options(steam) == "gamemoderun %command%"


def test_without_luna_nothing_is_written(host, steam):
    host.run_luna_steam_option(ONE, {}, True)
    assert "Install LunaTranslator in Settings" in top(host).body and options(steam) == "gamemoderun %command%"


def test_a_wrapper_that_cannot_be_written_stops_it_before_the_queue(host, steam, monkeypatch):
    have_luna(steam)
    steam.running = steam.game_mode = True
    monkeypatch.setattr(luna, "ensure_wrapper_for_option", MagicMock(side_effect=LunaError("The drive is full.")))
    host.run_luna_steam_option(ONE, {}, True)
    assert top(host).body == footer(host) == "The drive is full." and steam_guard.load_pending() == []


def test_flatpak_steam_is_refused_for_on_and_not_for_off(host, steam, monkeypatch):
    from furokuya import steam_launch_options

    have_luna(steam)
    monkeypatch.setattr(steam_launch_options, "luna_unsupported_reason", lambda _root: "Not with Flatpak.")
    host.run_luna_steam_option(ONE, {}, True)
    assert top(host).body == "Not with Flatpak." and "do not work with Flatpak Steam" in footer(host)
    top(host).press("OK")
    host.run_luna_steam_option(ONE, {}, False)
    still(host)
    assert host.dialogs.top() is None and host.lbl_status.cget("text_color") == COLOR_SUCCESS


def test_options_that_cannot_be_read_are_a_failure(host, steam):
    have_luna(steam)
    (steam.config / "localconfig.vdf").write_text("{")
    host.run_luna_steam_option(ONE, {}, True)
    assert top(host).title == "Steam launch option"
    still(host)
    assert (steam.config / "localconfig.vdf").read_text() == "{"


@pytest.mark.parametrize("action", ["remove", "option"])
def test_a_change_waits_for_the_rescan(host, steam, action):
    have_luna(steam)
    host._rescan_pending = True
    remove(host) if action == "remove" else host.run_luna_steam_option(ONE, {}, True)
    assert footer(host) == RESCAN_BUSY_MESSAGE and not jobs.busy(host)
    assert len(shortcuts(steam)) == 2 and options(steam) == "gamemoderun %command%"


# ---- the question about the connection


@pytest.fixture
def unasked(host, steam, monkeypatch):
    steam.running = True
    host.config_manager.config[connection_question.ASKED_KEY] = False
    monkeypatch.setattr(steam_connection, "state", lambda where, _runs: "restart" if steam_connection.is_on(where) else "off")
    return host


@pytest.mark.parametrize("answer", ["Turn on", "Not now", None])
def test_the_connection_is_asked_about_once(unasked, steam, answer):
    go = MagicMock()
    connection_question.before_change(unasked, go)
    asked = top(unasked)
    assert asked.title == connection_question.TITLE and "Keep Furokuya open" in asked.body
    assert asked.button_texts() == ["Not now", "Open the guide", "Turn on"]
    go.assert_not_called()
    asked.press(answer) if answer else unasked._handle_controller_action(ACTION_BACK)
    go.assert_called_once()
    assert steam_connection.is_on(steam.root) is (answer == "Turn on")
    assert ConfigManager().config[connection_question.ASKED_KEY] is True
    (steam.root / steam_connection.SWITCH).unlink(missing_ok=True)
    connection_question.before_change(unasked, go)
    assert go.call_count == 2


@pytest.mark.parametrize("case", ["closed", "on already", "no steam"])
def test_the_connection_is_not_asked_about_without_need(unasked, steam, monkeypatch, case):
    if case == "closed":
        steam.running = False
    elif case == "on already":
        (steam.root / steam_connection.SWITCH).touch()
    else:
        monkeypatch.setattr(unasked.non_steam_manager, "steam_root", None)
    go = MagicMock()
    connection_question.before_change(unasked, go)
    go.assert_called_once()


def test_a_connection_that_cannot_be_turned_on_is_said_before_the_change(unasked, monkeypatch):
    monkeypatch.setattr(steam_connection, "turn_on", MagicMock(side_effect=PermissionError("read-only")))
    go = MagicMock()
    connection_question.before_change(unasked, go)
    top(unasked).press("Turn on")
    assert top(unasked).title == "Could not turn it on" and "read-only" in top(unasked).body
    go.assert_not_called()
    top(unasked).press("OK")
    go.assert_called_once()


def test_the_guide_opens_over_the_question(unasked, monkeypatch):
    monkeypatch.setattr(links.SteamOSHelper, "is_game_mode", lambda: True)
    monkeypatch.setattr(links.SteamOSHelper, "open_url_in_steam", MagicMock(return_value=True))
    go = MagicMock()
    connection_question.before_change(unasked, go)
    top(unasked).press("Open the guide")
    assert len(unasked._open_overlays) == 2 and connection_question.GUIDE in top(unasked).body
    unasked._handle_controller_action(ACTION_BACK)
    assert top(unasked).title == connection_question.TITLE
    go.assert_not_called()


def test_removing_a_game_asks_about_the_connection_first(unasked, steam):
    remove(unasked)
    assert top(unasked).title == connection_question.TITLE and not jobs.busy(unasked) and len(shortcuts(steam)) == 2


# ---- hiding in Steam


def answers(host, monkeypatch, answer):
    def hide_in_steam(app_id, hide):
        if isinstance(answer, Exception):
            raise answer
        host.config_manager.note_steam_hiding(app_id, "hidden" if hide else None)
        return answer

    monkeypatch.setattr(host.non_steam_manager, "hide_in_steam", hide_in_steam)


def press(host, text):
    page = host.game_page
    page._ready_at.clear()
    page._press(next(row["key"] for row in page._models["picture"].rows if row["text"] == text))


def on_picture(host):
    return [row["text"] for row in host.game_page._models["picture"].rows]  # what is on the screen


def test_a_game_from_steam_is_hidden_there_too(host, steam, monkeypatch):
    (steam.root / steam_connection.SWITCH).touch()
    answers(host, monkeypatch, True)
    shown(host, ONE, "Sample Lantern")
    press(host, "Hide in Steam")
    wait_until(lambda: "Show in Steam" in on_picture(host) and not host._hiding_in_steam)
    assert host.config_manager.steam_hiding() == {ONE: "hidden"}
    press(host, "Show in Steam")
    wait_until(lambda: "Hide in Steam" in on_picture(host) and not host._hiding_in_steam)
    assert host.config_manager.steam_hiding() == {}


def test_hide_in_steam_and_show_again(host, steam, monkeypatch):
    (steam.root / steam_connection.SWITCH).touch()
    answers(host, monkeypatch, True)
    shown(host)
    press(host, "Hide in Steam")
    wait_until(lambda: "Show in Steam" in on_picture(host) and not host._hiding_in_steam)
    assert footer(host) == "Sample Driftwood is hidden in Steam."
    press(host, "Show in Steam")
    wait_until(lambda: "Hide in Steam" in on_picture(host) and not host._hiding_in_steam)
    assert footer(host) == "Sample Driftwood is back in your Steam library."


@pytest.mark.parametrize("answer, line, button", [
    (False, "Sample Driftwood will be hidden in Steam the next time Steam runs, while Furokuya is open.", "Show in Steam"),
    (SteamLiveError("no"), "Steam did not hide Sample Driftwood, so nothing was changed.", "Hide in Steam"),
    (OSError("full"), "Nothing was changed: full", "Hide in Steam")])
def test_hiding_that_waits_or_fails_says_so(host, steam, monkeypatch, answer, line, button):
    (steam.root / steam_connection.SWITCH).touch()
    answers(host, monkeypatch, answer)
    shown(host)
    press(host, "Hide in Steam")
    wait_until(lambda: footer(host) == line)
    assert button in on_picture(host)


def test_hiding_offers_the_debugger_first(host, steam, monkeypatch):
    answers(host, monkeypatch, True)
    shown(host)
    press(host, "Hide in Steam")
    assert top(host).title == "Turn on the Steam debugger?"
    top(host).press("Not now")
    assert not steam_connection.is_on(steam.root) and host.config_manager.steam_hiding() == {}
    press(host, "Hide in Steam")
    top(host).press("Turn on")
    wait_until(lambda: "Show in Steam" in on_picture(host))
    assert steam_connection.is_on(steam.root)


# ---- the mark


def test_a_mark_makes_the_game_patched_and_can_be_taken_back(host, monkeypatch):
    shown(host)
    page = host.game_page
    host.mark_patched(SHORTCUT, page.game_data, True)
    assert footer(host) == "Sample Driftwood is marked as patched."
    assert page.status_info["no_patch_needed"] and page.view.value("word") == "Patched"
    assert ConfigManager().no_patch_needed() == [SHORTCUT]
    wait_until(lambda: not host._scan_running)
    assert host.library.listed_games()[SHORTCUT]["status_info"]["status_word"] == "Patched"
    host.mark_patched(SHORTCUT, page.game_data, False)
    assert footer(host) == "Sample Driftwood is not marked as patched any more."
    assert ConfigManager().no_patch_needed() == [] and not page.status_info["no_patch_needed"]


def test_a_mark_that_cannot_be_saved_changes_nothing(host, monkeypatch):
    page = shown(host)
    monkeypatch.setattr(host.config_manager, "note_no_patch_needed", lambda *_a: False)
    host.mark_patched(SHORTCUT, page.game_data, True)
    assert footer(host) == "The mark could not be saved, so nothing was changed."
    assert not page.status_info.get("no_patch_needed")


def test_every_game_of_a_cover_is_hidden_when_one_cannot_be_saved(host, monkeypatch):
    from furokuya.qt import hidden

    tried = []
    monkeypatch.setattr(host.config_manager, "note_hidden_game", lambda app_id, _title: tried.append(app_id))
    hidden._change(host, {"1": "One", "2": "Two"}, "Hidden.")
    assert tried == ["1", "2"] and footer(host).endswith("could not be saved and counts until Furokuya closes.")


# ---- how a game starts


def change(host, steam, on=True, what=LANGUAGE, cls=Change):
    result = []
    more = () if cls is Recording else (what,)
    cls(host, Place(steam.root, ONE, steam.root, steam.root / "steamapps" / "compatdata" / ONE), "Sample VN", False, *more, on, result.append).begin()
    return result


def test_the_language_goes_into_the_launch_options_and_out_again(host, steam):
    result = change(host, steam)
    wait_until(lambda: result)
    still(host)
    assert os.access(game_starter.path(), os.X_OK)
    assert result == [steam_gate.WRITTEN_NOW] and options(steam) == f'gamemoderun "{game_starter.path()}" %command%'
    assert footer(host) == "✅ Sample VN starts with the Japanese language and time." and game_starter.settings(ONE)
    result = change(host, steam, on=False)
    wait_until(lambda: result)
    still(host)
    assert options(steam) == "gamemoderun %command%" and game_starter.settings(ONE) == {}


def test_a_starter_that_cannot_be_written_leaves_steam_alone(host, steam, monkeypatch):
    """Launch options that name a file that is not there would keep the game from starting."""
    before = (steam.config / "localconfig.vdf").read_bytes()
    monkeypatch.setattr(game_starter, "ensure", MagicMock(side_effect=SteamFileError("The drive is full.")))
    result = change(host, steam)
    assert top(host).title == "Could not change the language" and top(host).body == "The drive is full."
    wait_until(lambda: result)
    assert result == [steam_gate.FAILED] and game_starter.settings(ONE) == {}
    assert (steam.config / "localconfig.vdf").read_bytes() == before


def test_a_no_on_the_desktop_leaves_the_language_off(host, steam):
    steam.running = True
    result = change(host, steam)
    top(host).press("Cancel")
    assert result == [steam_gate.CANCELLED] and game_starter.settings(ONE) == {} and steam_guard.load_pending() == []


def test_in_game_mode_the_language_waits_for_steam(host, steam):
    steam.running = steam.game_mode = True
    result = change(host, steam)
    wait_until(lambda: result)
    assert result == [steam_gate.QUEUED] and footer(host).endswith("once Steam was closed.")
    assert options(steam) == "gamemoderun %command%" and steam_guard.pending_starter(ONE)


def test_a_language_that_cannot_be_set_is_said_and_taken_back(host, steam):
    (steam.config / "localconfig.vdf").write_text("{")
    result = change(host, steam)
    assert top(host).title == "Could not change the language"
    wait_until(lambda: result)
    assert result == [steam_gate.FAILED] and game_starter.settings(ONE) == {}
    assert footer(host) == "❌ The launch options were not changed."


def test_the_next_start_can_be_recorded(host, steam):
    result = change(host, steam, cls=Recording)
    wait_until(lambda: result)
    assert footer(host) == "✅ The next start is recorded."


def test_a_no_keeps_luna_and_its_options(host, steam):
    have_luna(steam)
    wrapper = luna.write_wrapper()
    file = steam.config / "localconfig.vdf"
    file.write_text(file.read_text().replace("gamemoderun", f'\\"{wrapper}\\" gamemoderun'))
    steam.running = True
    host.run_luna_remove(wipe_userconfig=False)
    top(host).choose(False)
    still(host)
    assert luna.luna_is_installed() and str(wrapper) in options(steam) and steam_guard.load_pending() == []


def luna_change(app_id):
    return {"kind": "luna_option", "app_id": app_id, "enabled": True, "wrapper_path": "/w/luna-launch"}


def test_what_failed_in_the_service_is_shown_once_also_while_steam_runs(host, steam):
    for app_id in ("1", "2"):
        steam_guard.queue_change(luna_change(app_id))
    steam_guard.apply_pending_changes(handlers={"luna_option": lambda _change: (False, "No such app")})
    steam_guard.queue_change(luna_change("3"))
    steam.running = True
    host._apply_pending_steam_changes()
    dialog = top(host)
    assert dialog.title == "Pending Steam changes" and dialog.body.count("No such app") == 2
    assert "2 pending Steam change(s) failed" in footer(host)
    assert [change["app_id"] for change in steam_guard.load_pending()] == ["3"]
    dialog.press("OK")
    host._apply_pending_steam_changes()
    still(host)
    assert host.dialogs.top() is None


def test_a_queue_that_cannot_be_read_is_said(host, steam, monkeypatch):
    def unreadable(*_args, **_kwargs):
        raise OSError("Furokuya could not read the Steam changes that wait: no permission")

    monkeypatch.setattr(steam_guard, "load_pending", unreadable)
    monkeypatch.setattr(steam_guard, "load_failures", unreadable)
    host._apply_pending_steam_changes()
    assert "could not read the Steam changes" in top(host).body == footer(host)


def test_an_older_change_that_fails_does_not_stop_the_new_one(host, steam):
    steam_guard.queue_change({**luna_change("999999"), "wrapper_path": str(steam.share / "luna-launch")}, steam_root=steam.root)
    remove(host)
    dialog = top(host)
    still(host)
    assert shortcuts(steam) == ["Sample Harbor"] and steam_guard.load_pending() == []
    assert "999999" in dialog.body and "Sample Driftwood" not in dialog.body


def with_scans(host, monkeypatch):
    """The scans that were asked for run, and find nothing. They are counted in the list."""
    scans = []
    monkeypatch.delattr(host, "refresh_data")
    monkeypatch.setattr(host.steam_scanner, "get_installed_games", lambda *_a, **_kw: scans.append(1) or {}, raising=False)
    return scans


def test_what_was_applied_stays_said_when_the_share_is_away(host, steam, monkeypatch):
    """The scan after it has something to say too, and it is less."""
    with_scans(host, monkeypatch)
    monkeypatch.setattr(host.repo, "refresh_patches", lambda *_a, **_kw: setattr(host.repo, "smb_offline", True))
    steam_guard.queue_change({"kind": "remove_shortcut", "app_name": "Sample Harbor", "appid_32": int(OTHER)}, steam_root=steam.root)
    host._apply_pending_steam_changes()
    wait_until(lambda: host.repo.smb_offline and not host._scan_running and not host._rescan_pending)
    still(host)
    assert footer(host) == "Applied 1 pending Steam change(s)."


def test_what_was_removed_stays_said_after_the_scan(host, steam, monkeypatch):
    scans = with_scans(host, monkeypatch)
    remove(host)
    wait_until(lambda: scans and not host._scan_running and not host._rescan_pending)
    still(host)
    assert shortcuts(steam) == ["Sample Harbor"] and "Sample Driftwood" in footer(host)


@pytest.mark.parametrize("deck, service, desktop, keep", [(True, False, True, True), (False, True, False, False)])
def test_what_to_do_without_the_connection_fits_the_device_and_the_service(host, monkeypatch, deck, service, desktop, keep):
    monkeypatch.setattr(connection_question.SteamOSHelper, "is_steam_deck", staticmethod(lambda: deck))
    monkeypatch.setattr(connection_question.SteamOSHelper, "is_game_mode", staticmethod(lambda: False))
    path = connection_question.ipc_service._current_socket_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with socket.socket(socket.AF_UNIX) as listening:
        if service:
            listening.bind(str(path))
            listening.listen()
        text = connection_question.without_it()
    assert ("Desktop Mode" in text) is desktop and ("Keep Furokuya open" in text) is keep


def test_of_two_shortcuts_with_one_number_the_right_one_goes(host, steam):
    data = vdf.binary_loads((steam.config / "shortcuts.vdf").read_bytes())
    data["shortcuts"]["1"]["appid"] = data["shortcuts"]["0"]["appid"]
    (steam.config / "shortcuts.vdf").write_bytes(vdf.binary_dumps(data))
    remove(host, "Sample Harbor")  # the number of the first one, the program of the second
    still(host)
    assert shortcuts(steam) == ["Sample Driftwood"]


# ---- an older change that waits never undoes a newer one


@pytest.mark.parametrize("older, newer", [(True, False), (False, True)])
def test_a_switch_that_is_written_wins_over_an_older_one_that_waits(host, steam, older, newer):
    have_luna(steam)
    wrapper = str(luna.luna_wrapper_path())
    steam_guard.queue_change({**luna_change(ONE), "enabled": older, "wrapper_path": wrapper}, steam_root=steam.root)
    host.run_luna_steam_option(ONE, {}, newer)
    still(host)
    assert (wrapper in options(steam)) is newer and steam_guard.load_pending() == []
    host._apply_pending_steam_changes()  # as the next start does
    still(host)
    assert (wrapper in options(steam)) is newer


def test_removing_a_shortcut_wins_over_an_older_addition_that_waits(host, steam, tmp_path, monkeypatch):
    monkeypatch.setattr(host.non_steam_manager, "_fetch_art", lambda *_args: None)
    game = tmp_path / "Sample Lantern"
    game.mkdir()
    (game / "start.exe").write_bytes(b"MZ")
    steam_guard.queue_change({"kind": "add_shortcut", "game_path": str(game), "app_name": "Sample Lantern"}, steam_root=steam.root)
    _signed, app_id = calculate_shortcut_appid(str(game / "start.exe"), "Sample Lantern")
    host.run_remove_non_steam(str(app_id), {"name": "Sample Lantern"})
    still(host)
    host._apply_pending_steam_changes()
    still(host)
    assert shortcuts(steam) == ["Sample Driftwood", "Sample Harbor"] and steam_guard.load_pending() == []


def test_removing_luna_takes_the_waiting_switch_of_another_account_along(host, steam):
    have_luna(steam)
    wrapper = str(luna.luna_wrapper_path())
    steam_guard.queue_change({**luna_change(ONE), "enabled": True, "wrapper_path": wrapper}, steam_root=steam.root)
    (steam.root / "userdata" / "10002" / "config").mkdir(parents=True)
    users = {"users": {str(76561197960265728 + 10002): {"AccountName": "second", "MostRecent": "1"}}}
    (steam.root / "config" / "loginusers.vdf").write_text(vdf.dumps(users))
    host.run_luna_remove(wipe_userconfig=True)
    still(host)
    assert steam_guard.load_pending() == [] and not luna.luna_is_installed()


def test_a_switch_that_waits_has_its_wrapper_already(host, steam):
    have_luna(steam)
    luna.write_passthrough_wrapper()  # left by an earlier removal
    steam.running = steam.game_mode = True
    host.run_luna_steam_option(ONE, {}, True)
    assert [change["enabled"] for change in steam_guard.load_pending()] == [True] and luna.wrapper_is_full()
