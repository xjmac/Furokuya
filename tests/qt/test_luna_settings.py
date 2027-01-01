"""LunaTranslator in Settings: installing, updating and removing it, and the settings a removal kept."""

import subprocess
import threading
from unittest.mock import MagicMock

import pytest
import vdf

from furokuya import luna, steam_guard
from furokuya.config_manager import ConfigManager
from furokuya.controller_manager import ACTION_BACK
from furokuya.exceptions import LunaError
from furokuya.qt import closing, dialogs, jobs
from furokuya.qt.action_state import WAITING_FOR_STEAM_MESSAGE
from furokuya.qt.luna_jobs import CONFIG_NOT_SAVED_NOTE
from furokuya.qt.theme import COLOR_ERROR, COLOR_SUCCESS
from tests.qt.helpers import wait_until
from tests.qt.test_settings_page import card, names, opened, press, said, setting
from tests.qt.test_steam_changes import ONE, footer, host, options, steam, still, top  # noqa: F401 - fixtures too


@pytest.fixture
def app(host):  # noqa: F811
    host._input.app_focused = True
    host._pad_in_hand = True
    host.shown = host.box
    return host


@pytest.fixture
def install(app):
    """An installed LunaTranslator with settings."""
    exe = luna.luna_exe_path()
    for path in (exe, exe.parent / "userconfig" / "history.db", exe.parent / "cache" / "model.bin"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
    app.config_manager.update_and_save({"luna": {"version": "10.4.2"}})
    return luna.luna_install_dir()


def wrapped(steam):  # noqa: F811
    """The game starts with the wrapper, as the switch on its page writes it."""
    file = steam.config / "localconfig.vdf"
    data = vdf.loads(file.read_text())
    apps = data["UserLocalConfigStore"]["Software"]["Valve"]["Steam"]["apps"]
    apps[ONE]["LaunchOptions"] = f'"{luna.luna_wrapper_path()}" gamemoderun %command%'
    file.write_text(vdf.dumps(data, pretty=True))


# ------------------------------------------------------------ installing and updating


def test_an_install_runs_beside_the_window_and_keeps_its_record(app, monkeypatch):
    may_end = threading.Event()

    def install_luna(config, log_callback):
        assert threading.current_thread() is not threading.main_thread()
        log_callback("Downloading LunaTranslator 40%")
        assert may_end.wait(30)
        assert config is not app.config_manager.config  # that one is changed on the main thread only
        config["luna"] = {"version": "10.5"}
        return {"version": "10.5"}

    monkeypatch.setattr(luna, "install_luna", install_luna)
    page = opened(app, "luna")
    setting(page, "Install").press()
    wait_until(lambda: footer(app) == "Downloading LunaTranslator 40%")
    assert "luna" not in app.config_manager.config or not app.config_manager.config["luna"]  # not from the thread
    setting(page, "Install").press()  # a second one is refused
    assert "still running" in footer(app)
    monkeypatch.setattr(luna, "luna_is_installed", lambda *_a: True)
    may_end.set()
    still(app)
    assert footer(app) == "LunaTranslator 10.5 installed." and app.lbl_status.cget("text_color") == COLOR_SUCCESS
    assert ConfigManager().config["luna"] == {"version": "10.5"} and card(page)["end"] == "Version 10.5"


def test_an_install_that_fails_says_why_and_changes_no_record(app, monkeypatch):
    monkeypatch.setattr(luna, "install_luna", MagicMock(side_effect=LunaError("The download was damaged.")))
    kept_open = MagicMock()
    monkeypatch.setattr(closing, "keep_open", kept_open)
    page = opened(app, "luna")
    setting(page, "Install").press()
    still(app)
    assert top(app).body == "The download was damaged." and footer(app) == top(app).body
    assert not app.config_manager.config.get("luna") and kept_open.called and card(page)["name"] == "Not installed"


def test_a_record_that_cannot_be_saved_is_told(app, monkeypatch):
    monkeypatch.setattr(luna, "update_luna", lambda config, log_callback: {"version": "10.5"})
    monkeypatch.setattr(app.config_manager, "update_and_save", lambda *_a, **_kw: False)
    app.run_luna_update()
    still(app)
    assert footer(app).startswith("LunaTranslator 10.5 installed. Furokuya's settings could not be saved")
    assert app.lbl_status.cget("text_color") == COLOR_ERROR


@pytest.mark.parametrize("action", ["update", "removal"])
def test_settings_that_were_found_are_named_in_a_dialog(app, monkeypatch, action):
    result = {"version": "v2", "removed": True, "notes": ["/home/deck/found has other settings."]}
    monkeypatch.setattr(luna, "update_luna", lambda **_kw: result)
    monkeypatch.setattr(luna, "remove_luna", lambda **_kw: result)
    monkeypatch.setattr(luna, "luna_is_running", lambda *_a: False)
    app.run_luna_update() if action == "update" else app.run_luna_remove(wipe_userconfig=False)
    assert "/home/deck/found has other settings." in top(app).body


# ------------------------------------------------------------ removing it


@pytest.mark.parametrize("answers, wiped", [
    (["Cancel"], None), ([None], None), (["Remove", "Cancel"], None), (["Remove", None], None),
    (["Remove", "Keep settings"], False), (["Remove", "Delete settings"], True),
])
def test_removing_asks_twice_and_either_question_stops_it(app, install, monkeypatch, answers, wiped):
    run = MagicMock()
    monkeypatch.setattr(app, "run_luna_remove", run)
    setting(opened(app, "luna"), "Remove").press()
    titles = ["Remove LunaTranslator?", "Delete LunaTranslator settings?"]
    for title, given in zip(titles, answers):
        dialog = app.dialogs.top()
        assert dialog.title == title and dialog.focus_index == 0
        if title == titles[1]:
            assert dialog.button_texts() == ["Keep settings", "Delete settings", "Cancel"]
            assert "userconfig and cache" in dialog.body
            assert '"Delete settings" also deletes the translation history' in dialog.body
        press(app, ACTION_BACK) if given is None else dialog.press(given)
    assert not dialogs.open_dialogs(app)
    assert [call.kwargs["wipe_userconfig"] for call in run.call_args_list] == ([] if wiped is None else [wiped])


def test_a_removal_clears_steam_first_and_keeps_the_settings(app, steam, install):  # noqa: F811
    wrapped(steam)
    page = opened(app, "luna")
    app.run_luna_remove(wipe_userconfig=False)
    still(app)
    assert options(steam) == "gamemoderun %command%" and not luna.luna_is_installed() and luna.has_kept_settings()
    assert footer(app) == "LunaTranslator removed. Cleared its launch option from 1 Steam file(s)."
    assert not ConfigManager().config["luna"]["installed"] and names(page) == ["Install", "Delete settings", "Official project"]
    assert luna.luna_wrapper_path().is_file()  # an option that Steam brings back still starts its game


def test_a_file_that_cannot_be_cleared_is_named(app, install, monkeypatch):
    monkeypatch.setattr(
        "furokuya.steam_launch_options.clear_luna_launch_options",
        lambda **_kw: {"success": False, "changed": 0, "errors": ["localconfig.vdf: read-only"]},
    )
    app.run_luna_remove(wipe_userconfig=False)
    still(app)
    assert "1 Steam file(s) could not be cleared" in footer(app) and "localconfig.vdf: read-only" in top(app).body


def test_nothing_happens_while_luna_runs(app, steam, install, monkeypatch):  # noqa: F811
    steam.running = steam.game_mode = True
    monkeypatch.setattr(luna, "luna_is_running", lambda *_a: True)
    queue = MagicMock()
    monkeypatch.setattr(steam_guard, "queue_change", queue)
    app.run_luna_remove(wipe_userconfig=False)
    assert "LunaTranslator is running" in top(app).body
    assert not queue.called and steam_guard.load_pending() == [] and luna.luna_is_installed() and not jobs.running(app)


def test_in_game_mode_the_change_in_steam_waits(app, steam, install):  # noqa: F811
    steam.running = steam.game_mode = True
    app.run_luna_remove(wipe_userconfig=False)
    still(app)
    assert [change["kind"] for change in steam_guard.load_pending()] == ["clear_luna"]
    assert not luna.luna_is_installed() and footer(app).startswith("LunaTranslator removed. ")


def test_a_removal_that_fails_takes_its_queued_clear_back(app, steam, install, monkeypatch):  # noqa: F811
    steam.running = steam.game_mode = True
    other = steam_guard.queue_change({"kind": "add_shortcut", "game_path": "/home/deck/vn", "app_name": "Sample VN"})

    def fails(**_kw):
        assert [change["kind"] for change in steam_guard.load_pending()] == ["add_shortcut", "clear_luna"]
        raise OSError("read-only file system")

    monkeypatch.setattr(luna, "remove_luna", fails)
    app.run_luna_remove(wipe_userconfig=False)
    still(app)
    assert [change["id"] for change in steam_guard.load_pending()] == [other["id"]]
    assert "read-only file system" in footer(app) and app.config_manager.config["luna"] == {"version": "10.4.2"}


# ------------------------------------------------------------ settings that were kept


def test_the_button_deletes_kept_settings_after_its_own_question(app, install):
    luna.remove_luna(config=app.config_manager.config)
    page = opened(app, "luna")
    assert "still kept" in said(page)
    wrapper = luna.luna_wrapper_path().read_bytes()
    setting(page, "Delete settings").press()
    dialog = app.dialogs.top()
    assert dialog.title == "Delete LunaTranslator settings?" and "translation history too" in dialog.body
    assert dialog.button_texts() == ["Cancel", "Delete settings"] and dialog.focus_index == 0
    dialog.press("Cancel")
    assert luna.has_kept_settings()
    setting(page, "Delete settings").press()
    app.dialogs.top().press("Delete settings")
    still(app)
    assert not install.exists() and footer(app) == "LunaTranslator settings deleted."
    assert names(page) == ["Install", "Official project"] and "luna" not in app.config_manager.config
    assert luna.luna_wrapper_path().read_bytes() == wrapper


def test_a_failure_is_shown_and_keeps_the_button(app, install, monkeypatch):
    luna.remove_luna(config=app.config_manager.config)
    page = opened(app, "luna")
    monkeypatch.setattr(luna, "luna_is_running", lambda *_a: True)
    app.run_luna_delete_settings()
    still(app)
    assert "running" in top(app).body and install.exists() and setting(page, "Delete settings")


def test_a_new_install_is_not_deleted(app, install):
    app.run_luna_delete_settings()
    still(app)
    assert "installed again" in footer(app) and luna.luna_is_installed()


def test_the_start_remembers_where_protontricks_is(app, monkeypatch):
    asked = MagicMock()
    monkeypatch.setattr(luna, "remember_protontricks_command", asked)
    app.remember_protontricks()
    assert not asked.called
    monkeypatch.setattr(luna, "luna_is_installed", lambda *_a: True)
    app.schedule_first_scan()
    asked.assert_called_once_with()


def test_luna_started_while_the_removal_was_getting_ready(app, install, monkeypatch):
    remove = MagicMock()
    monkeypatch.setattr(luna, "remove_luna", remove)
    answers = iter([False, True])
    monkeypatch.setattr(luna, "luna_is_running", lambda *_a: next(answers, True))
    app.run_luna_remove(wipe_userconfig=True)
    still(app)
    remove.assert_not_called()
    assert "Close it before removing it" in top(app).body and "Close it before removing it" in footer(app)


def test_a_removal_that_is_not_remembered_is_said(app, install, monkeypatch):
    monkeypatch.setattr(luna, "remove_luna", lambda **_kw: {"removed": True})
    monkeypatch.setattr(app.config_manager, "update_and_save", lambda *_a, **_kw: False)
    app.run_luna_remove(wipe_userconfig=False)
    still(app)
    assert footer(app) == "LunaTranslator removed." + CONFIG_NOT_SAVED_NOTE


def test_luna_does_not_start_a_game_while_furokuya_waits_for_steam(app, install, monkeypatch):
    launch = MagicMock()
    monkeypatch.setattr(luna, "launch_game_with_luna", launch)
    app._steam_gate_busy = True
    app.run_luna_launch("900001", {"name": "Sample VN"})
    app._steam_gate_busy = False
    assert footer(app) == WAITING_FOR_STEAM_MESSAGE and not launch.called


def test_a_removal_clears_shortcuts_too_and_leaves_a_wrapper_that_starts_games(app, steam, install):  # noqa: F811
    wrapper = luna.write_wrapper()
    wrapped(steam)
    file = steam.config / "shortcuts.vdf"
    data = vdf.binary_loads(file.read_bytes())
    data["shortcuts"]["0"]["LaunchOptions"] = f'"{wrapper}" %command%'
    file.write_bytes(vdf.binary_dumps(data))
    app.run_luna_remove(wipe_userconfig=False)
    still(app)
    assert options(steam) == "gamemoderun %command%"
    assert vdf.binary_loads(file.read_bytes())["shortcuts"]["0"]["LaunchOptions"] == ""
    assert "2 Steam file(s)" in footer(app)
    assert wrapper.read_text(encoding="utf-8") == luna.PASSTHROUGH_SCRIPT
    assert [subprocess.run([str(wrapper), "sh", "-c", f"exit {code}"], timeout=30).returncode for code in (0, 3)] == [0, 3]


def test_without_luna_the_window_downloads_nothing_and_changes_nothing(app, steam, monkeypatch):  # noqa: F811
    asked = []
    monkeypatch.setattr(luna, "fetch_release_asset", lambda *_a, **_kw: asked.append("asset"))
    monkeypatch.setattr(luna, "protontricks_launch_command", lambda: ("path", ["protontricks-launch"]))
    share = luna.furokuya_share_dir()
    share.mkdir(parents=True, exist_ok=True)

    def files():
        return {path: (path.lstat().st_mtime_ns, path.is_file() and path.read_bytes())
                for root in (steam.root, share) for path in root.rglob("*")}

    before = files()
    luna.refresh_wrapper()  # as every start does
    opened(app, "luna")
    game = {"name": "Sample Lantern", "path": str(steam.root), "library_path": str(steam.root), "steam_app_id": ONE}
    app.run_luna_launch(ONE, game)
    assert "Install LunaTranslator in Settings first." in top(app).body
    top(app).close()
    app.run_luna_steam_option(ONE, game, True)
    still(app)
    assert "Install LunaTranslator in Settings before" in top(app).body
    assert files() == before and asked == [] and not app._game_starting
