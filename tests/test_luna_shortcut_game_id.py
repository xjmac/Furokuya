"""Steam starts a non-Steam shortcut by its 64-bit game id. protontricks and the prefix use the 32-bit app id."""

import os
import subprocess

import pytest

from vnpatchmanager import luna
from vnpatchmanager.exceptions import LunaError
from vnpatchmanager.steam_scanner import SteamScanner

# (app id << 32) | 0x02000000 for a shortcut, worked out apart from the script (Python integers do not overflow).
GAME_IDS = [("900001", "900001"), ("2596069104", "11150031899869577216"), ("4294967289", "18446744043678334976")]


def _script(path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/bash\n" + body, encoding="utf-8")
    path.chmod(0o755)


@pytest.fixture
def installed(tmp_path, monkeypatch):
    exe = luna.luna_exe_path()
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"MZ")
    bin_dir = tmp_path / "bin"
    record = tmp_path / "started"
    for name in ("steam", "xdg-open"):
        _script(bin_dir / name, f'echo "{name} $*" >>"{record}"\n')
    _script(bin_dir / "protontricks-launch", f'echo "protontricks $*" >>"{record}"\n')
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    root = tmp_path / "Steam"
    monkeypatch.setattr(SteamScanner, "get_steam_root", staticmethod(lambda: root))
    return root, record


@pytest.mark.parametrize("app_id, game_id", GAME_IDS)
def test_steam_gets_the_game_id_and_protontricks_the_app_id(installed, app_id, game_id):
    result = luna.launch_game_with_luna(app_id, {}, dry_run=True)
    assert f"game:  steam steam://rungameid/{game_id}\nappid: {app_id}\n" in result.stdout
    assert f"--appid {app_id} " in result.stdout


@pytest.mark.parametrize("app_id, game_id", GAME_IDS)
def test_the_started_command_has_the_game_id(installed, app_id, game_id):
    _root, record = installed
    wrapper = luna.write_wrapper()
    env = {**os.environ, "LUNA_OFF": "1"}
    subprocess.run([str(wrapper), "--steam-appid", app_id], env=env, check=True, timeout=20)
    assert record.read_text(encoding="utf-8") == f"steam steam://rungameid/{game_id}\n"


def test_a_shortcut_listed_under_another_id_is_started_by_its_own(installed):
    root, _record = installed
    prefix = root / "steamapps" / "compatdata" / "2596069104" / "pfx"
    prefix.mkdir(parents=True)
    (prefix / "user.reg").write_text("", encoding="utf-8")
    game = {"shortcut_app_id": "2596069104"}
    assert luna.find_compatdata_path("3000000000", game) == prefix.parent
    assert "rungameid/11150031899869577216" in luna.launch_game_with_luna("3000000000", game, dry_run=True).stdout


def test_an_older_full_wrapper_is_replaced_before_it_is_used(installed):
    old = luna.WRAPPER_SCRIPT.replace("rungameid/${game_id}", "rungameid/${appid}")
    wrapper = luna.write_wrapper()
    wrapper.write_text(old, encoding="utf-8")
    assert "rungameid/11150031899869577216" in luna.launch_game_with_luna("2596069104", {}, dry_run=True).stdout
    wrapper.write_text(old, encoding="utf-8")
    luna.ensure_wrapper_for_option(wrapper)
    assert luna.wrapper_is_full()


def test_the_stub_stays_while_luna_is_not_installed(installed):
    luna.luna_exe_path().unlink()
    stub = luna.write_passthrough_wrapper()
    for use in (lambda: luna.launch_game_with_luna("2596069104", {}, dry_run=True), lambda: luna.ensure_wrapper_for_option(stub)):
        with pytest.raises(LunaError):
            use()
    assert stub.read_text(encoding="utf-8") == luna.PASSTHROUGH_SCRIPT
