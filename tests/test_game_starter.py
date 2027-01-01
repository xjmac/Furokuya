"""The Japanese language for one game: Furokuya's starter and Steam's launch options."""

import json
import re
import subprocess
import threading

import pytest
import vdf

from tests._games import APP_ID
from tests.test_proton_change import root  # noqa: F401
from tests.test_steam_live import Debugger, steam as running_steam  # noqa: F401
from furokuya import game_starter, steam_compat, steam_guard, steam_live
from furokuya.exceptions import SteamLiveError
from furokuya.game_starter import JAPANESE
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


def test_a_shortcut_has_launch_options_of_its_own(live):
    game_starter.tell_steam("2988863485", True, True)
    assert live.options["strShortcutLaunchOptions", "2988863485"] == f'"{game_starter.path()}" %command%'


def test_a_steam_that_refuses_is_no_success(live):
    live.refuses = True
    with pytest.raises(SteamLiveError):
        game_starter.tell_steam(APP_ID, True, False)


def test_the_running_steam_is_asked_first_because_its_file_is_late(live, steam):
    live.options["strLaunchOptions", APP_ID] = "-chosen-just-now"
    assert game_starter._options_of_running_steam(steam, APP_ID, False) == "-chosen-just-now"
    live.run = lambda _code: (_ for _ in ()).throw(RuntimeError("it broke"))
    assert game_starter._options_of_running_steam(steam, APP_ID, False) is None  # then the file counts


def test_a_steam_with_the_connection_takes_a_proton_version(live):
    assert steam_compat.steam_takes_it()


def test_a_steam_without_the_connection_does_not(monkeypatch):
    monkeypatch.setattr(steam_live, "connect", lambda: None)
    assert not steam_compat.steam_takes_it()
