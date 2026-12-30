"""The Japanese language for one game: Furokuya's starter, Steam's launch options, and the page that switches it."""

import json
import re
import subprocess
import threading
from unittest.mock import MagicMock

import pytest
import vdf

from tests._window import APP_ID, footer, make_game, only_dialog, open_window, pump, texts
from tests.test_proton_change import root  # noqa: F401
from tests.test_steam_live import Debugger, steam as running_steam  # noqa: F401
from furokuya import game_starter, steam_guard, steam_live
from furokuya.exceptions import SteamLiveError
from furokuya.game_starter import GRAPHICS, JAPANESE, LANGUAGE
from furokuya.gui import advanced_page, connection_question, jobs
from furokuya.gui.dialogs import open_dialogs, open_overlays
from furokuya.gui.start_settings import NAMES
from furokuya.launch_option_words import strip_wrapper
from furokuya.steam_launch_options import insert_wrapper

ACCOUNT = 1001
SHOW = 'printf "%s|%s|%s" "$HOST_LC_ALL" "$TZ" "$1"; exit 7'


# ------------------------------------------------------------ the script


def start(tmp_path, *game, **env):
    game_starter.ensure(tmp_path)
    return subprocess.run(
        [str(game_starter.path(tmp_path)), *(game or ("sh", "-c", SHOW, "sh", "a b"))],
        env={"PATH": "/usr/bin:/bin", "HOST_LC_ALL": "en_US.UTF-8", **env}, capture_output=True, text=True, timeout=20,
    )


@pytest.mark.parametrize("env", [
    {"STEAM_COMPAT_DATA_PATH": f"/x y/compatdata/{APP_ID}"}, {"STEAM_COMPAT_DATA_PATH": f"/x/compatdata/{APP_ID}/"},
    {"SteamAppId": APP_ID},
])
def test_a_game_gets_its_settings(tmp_path, env):
    game_starter.change(APP_ID, JAPANESE, tmp_path)
    result = start(tmp_path, **env)
    assert (result.stdout, result.returncode) == ("ja_JP.UTF-8|Asia/Tokyo|a b", 7)


@pytest.mark.parametrize("env", [{}, {"SteamAppId": "900002"}, {"SteamAppId": "../launch/900001"}, {"STEAM_COMPAT_DATA_PATH": "/x/pfx"}])
def test_every_other_game_starts_as_before(tmp_path, env):
    game_starter.change(APP_ID, JAPANESE, tmp_path)
    result = start(tmp_path, **env)
    assert (result.stdout, result.returncode) == ("en_US.UTF-8||a b", 7)


def test_a_damaged_file_never_keeps_a_game_from_starting(tmp_path):
    (tmp_path / "launch").mkdir()
    (tmp_path / "launch" / APP_ID).write_text("\x00\nno\n=x\n1A=b\nA B=c\n$(touch x)=y\na-b=1\nTZ=$(touch x)`touch x`; exit 3")
    result = start(tmp_path, SteamAppId=APP_ID)
    assert (result.stdout, result.returncode) == ("en_US.UTF-8|$(touch x)`touch x`; exit 3|a b", 7)


def test_settings_are_kept_beside_others_and_leave_no_file_behind(tmp_path):
    assert game_starter.change(APP_ID, {"OTHER": "1"}, tmp_path) == {"OTHER": "1"}
    game_starter.change(APP_ID, JAPANESE, tmp_path)
    assert game_starter.settings(APP_ID, tmp_path) == {"OTHER": "1", **JAPANESE}
    assert game_starter.change(APP_ID, dict.fromkeys(JAPANESE), tmp_path) == {"OTHER": "1"}
    assert game_starter.change(APP_ID, {"OTHER": None}, tmp_path) == {} and not (tmp_path / "launch" / APP_ID).exists()


def test_an_old_starter_is_brought_up_to_date_and_none_is_made(tmp_path):
    game_starter.refresh(tmp_path)
    path = game_starter.path(tmp_path)
    assert not path.exists()
    path.parent.mkdir()
    path.write_text("#!/bin/sh\n")
    game_starter.refresh(tmp_path)
    assert path.read_text() == game_starter.SCRIPT and path.stat().st_mode & 0o777 == 0o755


# ------------------------------------------------------------ the launch options


@pytest.mark.parametrize("own", ["", "%command%", "gamemoderun %command% -a", "PROTON_LOG=1 %command%"])
def test_both_wrappers_go_in_and_out_in_any_order(tmp_path, own):
    luna, starter = tmp_path / "bin" / "luna-launch", tmp_path / "bin" / "furokuya-launch"
    plain = "" if own == "%command%" else own
    for first, second in ((luna, starter), (starter, luna)):
        both = insert_wrapper(insert_wrapper(own, first), second)
        for one, other in ((luna, starter), (starter, luna)):
            assert strip_wrapper(strip_wrapper(both, one), other) == plain


@pytest.mark.parametrize("options, found", [
    ("HOST_LC_ALL=ja_JP.UTF-8 %command%", {"HOST_LC_ALL": "ja_JP.UTF-8"}),
    ("gamemoderun env LANG='ja_JP.utf8' TZ=Asia/Tokyo %command% A=b", {"LANG": "ja_JP.utf8", "TZ": "Asia/Tokyo"}),
    ("-lang=ja LANG=ja", {}), ("LANG='ja %command%", {}), ("", {}),
])
def test_what_the_user_set_is_read(options, found):
    assert game_starter.set_by_user(options) == found


# ------------------------------------------------------------ the page


@pytest.fixture
def steam(root):  # noqa: F811
    users = {"users": {str(76561197960265728 + ACCOUNT): {"AccountName": "sample", "MostRecent": "1"}}}
    (root / "config" / "loginusers.vdf").write_text(vdf.dumps(users))
    (root / "userdata" / str(ACCOUNT) / "config").mkdir(parents=True)
    write_options(root, "gamemoderun %command%")
    return root


def local(root):  # noqa: F811
    return root / "userdata" / str(ACCOUNT) / "config" / "localconfig.vdf"


def write_options(root, text):  # noqa: F811
    apps = {APP_ID: {"LaunchOptions": text, "playtime": "3"}}
    local(root).write_text(vdf.dumps({"UserLocalConfigStore": {"Software": {"Valve": {"Steam": {"apps": apps}}}}}, pretty=True))


def options(root):  # noqa: F811
    return vdf.loads(local(root).read_text())["UserLocalConfigStore"]["Software"]["Valve"]["Steam"]["apps"][APP_ID]["LaunchOptions"]


def with_starter():
    return f'gamemoderun "{game_starter.path()}" %command%'


@pytest.fixture
def app(steam_question_answered, steam):
    with open_window() as window:
        window.steam_scanner.get_steam_root = lambda: steam
        yield window


def open_page(app, tmp_path, steam, **more):
    game = {**make_game(tmp_path), "library_path": str(steam), **more}
    app._selected_app_id, app._selected_game, app._selected_status = APP_ID, game, game["status_info"]
    app._mount_game_page()
    advanced_page.show(app, APP_ID, app._game_page.game_data)
    page = open_overlays(app)[-1]
    pump(app, lambda: page.found is not None)
    return page


def switch(app, page, name=NAMES[LANGUAGE]):
    page.found = None
    next(item for item in page.items if item.name == name).press()
    pump(app, lambda: page.found is not None and not jobs.busy(app))
    app.update()


def test_on_and_off_while_steam_is_closed(app, tmp_path, steam):
    page = open_page(app, tmp_path, steam)
    assert advanced_page.WHAT_FOR[LANGUAGE] in texts(page.scrim) and "gamemoderun %command%" in texts(page.scrim)
    switch(app, page)
    assert options(steam) == with_starter() and game_starter.settings(APP_ID) == JAPANESE
    assert "Turned on by Furokuya" in texts(page.scrim) and with_starter() in texts(page.scrim)
    assert "starts with the Japanese language" in footer(app)
    switch(app, page)
    assert options(steam) == "gamemoderun %command%" and game_starter.settings(APP_ID) == {}
    assert advanced_page.WHAT_FOR[LANGUAGE] in texts(page.scrim) and "no longer" in footer(app)


def test_what_the_user_set_is_shown_and_left_alone(app, tmp_path, steam):
    write_options(steam, "LANG=ja_JP.UTF-8 %command%")
    page = open_page(app, tmp_path, steam)
    assert advanced_page.BY_USER in texts(page.scrim)
    assert [item.name for item in page.items] == [advanced_page.PROTON, NAMES[GRAPHICS], advanced_page.VIDEO]


def test_a_starter_the_user_took_out_counts_as_off(app, tmp_path, steam):
    game_starter.change(APP_ID, JAPANESE)
    assert not open_page(app, tmp_path, steam).found.state.on


def test_unreadable_launch_options_are_not_changed(app, tmp_path, steam):
    local(steam).write_text("{")
    page = open_page(app, tmp_path, steam)
    assert page.found.state is None and "They could not be read" in texts(page.scrim)


def test_a_failed_change_leaves_it_off(app, tmp_path, steam):
    (steam / "userdata" / "1002" / "config").mkdir(parents=True)
    (steam / "config" / "loginusers.vdf").unlink()  # it is not known whose launch options to change
    page = open_page(app, tmp_path, steam)
    switch(app, page)
    assert [dialog.title for dialog in open_dialogs(app)] == ["Could not change the language"]
    assert game_starter.settings(APP_ID) == {} and options(steam) == "gamemoderun %command%" and not page.found.state.on


@pytest.fixture
def game_mode(monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: True)
    monkeypatch.setattr(steam_live, "connect", lambda: None)


def test_in_game_mode_only_the_first_time_waits(app, tmp_path, steam, game_mode, monkeypatch):
    page = open_page(app, tmp_path, steam)
    switch(app, page)
    assert "On once Steam is closed" in texts(page.scrim) and "once Steam was closed" in " ".join(texts(page.scrim))
    switch(app, page)
    assert steam_guard.load_pending() == [] and not page.found.state.on and game_starter.settings(APP_ID) == {}
    switch(app, page)
    with monkeypatch.context() as closed:
        closed.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
        assert steam_guard.apply_pending_changes(steam_root=steam)["failed"] == []
    assert options(steam) == with_starter()
    # From here on Furokuya's own file is enough. Taking the starter out waits, and nobody is asked to close Steam.
    switch(app, page)
    assert not page.found.state.on and steam_guard.pending_starter(APP_ID) is False and game_starter.settings(APP_ID) == {}
    switch(app, page)
    assert page.found.state.on and steam_guard.load_pending() == [] and "Turned on by Furokuya" in texts(page.scrim)


def test_on_the_desktop_a_no_leaves_it_off(app, tmp_path, steam, game_mode, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: False)
    page = open_page(app, tmp_path, steam)
    next(item for item in page.items if item.name == NAMES[LANGUAGE]).press()
    pump(app, lambda: getattr(app, "_steam_gate_busy", False))
    page.found = None
    app._steam_gate_cancel()
    pump(app, lambda: page.found is not None)
    assert game_starter.settings(APP_ID) == {} and not page.found.state.on and steam_guard.load_pending() == []


def test_the_flatpak_version_is_said_beforehand(app, tmp_path, steam, monkeypatch):
    monkeypatch.setattr(advanced_page, "unsupported_reason", lambda _root: "no")
    page = open_page(app, tmp_path, steam)
    assert advanced_page.NOT_IN_FLATPAK in texts(page.scrim)


def test_fix_video_is_there(app, tmp_path, steam):
    app.run_fix_video = MagicMock()
    page = open_page(app, tmp_path, steam)
    page.items[-1].press()
    assert only_dialog(app).title == "Fix video"
    app._game_page._accept_confirm()
    app.run_fix_video.assert_called_once()


def test_a_game_that_is_not_installed_has_no_such_page(app, tmp_path):
    game = make_game(tmp_path, is_installed=False)
    names = [button._action_name for button in app._open_game_page(APP_ID, game, game["status_info"])._action_buttons]
    assert "Fix video" in names and "Advanced settings" not in names


# ------------------------------------------------------------ the Steam that runs


class OptionsDebugger(Debugger):
    """Steam's page, which knows the launch options of each game and writes its file later."""

    options: dict = {}
    refuses = False

    def run(self, code):
        kind = "strShortcutLaunchOptions" if "strShortcutLaunchOptions" in code else "strLaunchOptions"
        if kind not in code:
            return super().run(code)
        app_id = re.search(r"RegisterForAppDetails\((\d+)", code).group(1)
        change = re.search(r"Set(App|Shortcut)LaunchOptions\((\d+), (\".*\")\);", code)
        if change is None:
            return self.options.get((kind, app_id), "")
        assert change.group(2) == app_id and (change.group(1) == "Shortcut") == ("Shortcut" in kind)
        if not self.refuses:
            self.options[kind, app_id] = json.loads(change.group(3))
        return not self.refuses


@pytest.fixture
def live(running_steam, monkeypatch, steam):  # noqa: F811
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    with OptionsDebugger(running_steam) as server:
        server.options = {("strLaunchOptions", APP_ID): "gamemoderun %command%"}
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        yield server
        server.shutdown()


def test_a_running_steam_changes_it_at_once(live, app, tmp_path, steam):
    page = open_page(app, tmp_path, steam)
    switch(app, page)
    assert live.options == {("strLaunchOptions", APP_ID): with_starter()} and options(steam) == "gamemoderun %command%"
    assert "Turned on by Furokuya" in texts(page.scrim) and steam_guard.load_pending() == []
    switch(app, page)
    assert live.options == {("strLaunchOptions", APP_ID): "gamemoderun %command%"} and not page.found.state.on


def test_a_shortcut_has_launch_options_of_its_own(live):
    game_starter.tell_steam("2988863485", True, True)
    assert live.options["strShortcutLaunchOptions", "2988863485"] == f'"{game_starter.path()}" %command%'


def test_a_steam_that_refuses_is_no_success(live):
    live.refuses = True
    with pytest.raises(SteamLiveError):
        game_starter.tell_steam(APP_ID, True, False)


@pytest.mark.parametrize("what", ["language", "Proton"])
def test_the_debugger_is_offered_before_anyone_has_to_exit_steam(tmp_path, steam, game_mode, monkeypatch, what):
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: False)
    with open_window() as app:
        app.steam_scanner.get_steam_root = lambda: steam
        app.non_steam_manager.steam_root = steam
        page = open_page(app, tmp_path, steam)
        if what == "language":
            page.items[1].press()
        else:
            page.items[0].press()
            choice = open_overlays(app)[-1]
            pump(app, lambda: choice.choice is not None)
            next(item for item in choice.items if item.name == "proton_9").press()
        (question,) = open_dialogs(app)
        assert question.title == connection_question.TITLE and "change how they look and start" in connection_question.what_it_does()
        question.press("Not now")
        pump(app, lambda: getattr(app, "_steam_gate_busy", False))  # as before, and it is not asked again
        assert app.config_manager.config[connection_question.ASKED_KEY]
        app._steam_gate_cancel()
        app.update()
