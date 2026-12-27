"""Without LunaTranslator installed, Furokuya downloads nothing and changes nothing in Steam or in its own folder."""

import socket
import stat
import sys
from pathlib import Path

import pytest
import requests
import vdf

from tests._window import APP_ID, make_game, only_dialog, open_window, pump, show_library
from furokuya import cli, luna, steam_launch_options, steam_paths
from furokuya.gui import dialogs

USER = "100000001"
OPTIONS = {"UserLocalConfigStore": {"Software": {"Valve": {"Steam": {"apps": {APP_ID: {"LaunchOptions": "gamemoderun %command%"}}}}}}}


def _files(root: Path) -> dict:
    return {
        str(path.relative_to(root)): (path.lstat().st_mtime_ns, stat.S_IFMT(path.lstat().st_mode), path.is_file() and path.read_bytes())
        for path in root.rglob("*")
    }


@pytest.fixture
def computer(tmp_path, monkeypatch):
    """A Steam with one account and a Proton prefix, protontricks, and a list of everything asked of the network."""
    steam = tmp_path / "Steam"
    config = steam / "userdata" / USER / "config"
    config.mkdir(parents=True)
    (config / "localconfig.vdf").write_text(vdf.dumps(OPTIONS), encoding="utf-8")
    (config / "shortcuts.vdf").write_bytes(b"\0shortcuts\0\x08\x08")
    (steam / "steamapps" / "compatdata" / APP_ID / "pfx").mkdir(parents=True)
    (steam / "config").mkdir()
    login = {"users": {str(steam_paths.STEAM_ID64_BASE + int(USER)): {"MostRecent": "1", "Timestamp": "2"}}}
    (steam / "config" / "loginusers.vdf").write_text(vdf.dumps(login), encoding="utf-8")
    asked = []

    def refuse(*args, **_kw):
        asked.append(args)
        raise OSError("no network in this test")

    monkeypatch.setattr(requests.Session, "request", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(luna, "protontricks_launch_command", lambda: ("path", ["protontricks-launch"]))
    return steam, asked


def test_using_furokuya_without_luna_downloads_nothing_and_leaves_steam_alone(computer, tmp_path, monkeypatch):
    steam, asked = computer
    share = luna.furokuya_share_dir()
    share.mkdir(parents=True, exist_ok=True)
    game = {**make_game(tmp_path), "library_path": str(steam)}
    before = _files(steam), _files(share)

    # What starting Furokuya does for the wrapper.
    luna.refresh_wrapper()
    with open_window() as app:
        app.steam_scanner.get_steam_root = lambda: steam
        show_library(app, {APP_ID: game})
        app._refresh_luna_settings()
        # Both ways to use it on a game, also when the button that should be off is pressed.
        app.run_luna_launch(APP_ID, game)
        pump(app, lambda: dialogs.open_dialogs(app))
        assert "Install LunaTranslator in Settings first." in app.lbl_status.cget("text")
        only_dialog(app).close()
        app.run_luna_steam_option(APP_ID, game, True)
        pump(app, lambda: dialogs.open_dialogs(app))
        assert not app._luna_launching

    assert (_files(steam), _files(share)) == before
    assert asked == []
    # The same Steam folder does take the option as soon as Furokuya is asked to write it.
    result = steam_launch_options.apply_luna_launch_option(
        APP_ID, True, wrapper_path=luna.luna_wrapper_path(), steam_root=steam, prepare=lambda: None,
    )
    assert result["success"], result
    assert _files(steam) != before[0]


@pytest.mark.parametrize("argument", ["--list", "--help"])
def test_the_command_line_does_not_fetch_it_either(computer, monkeypatch, argument, capsys):
    steam, asked = computer
    before = _files(steam)
    fetched = []
    monkeypatch.setattr(luna, "fetch_release_asset", lambda *_a, **_kw: fetched.append(1))
    monkeypatch.setattr(sys, "argv", ["furokuya", argument])
    try:
        cli.main()
    except SystemExit:
        pass
    assert capsys.readouterr().out
    assert fetched == [] and _files(steam) == before
    assert not any("LunaTranslator" in str(args) for args in asked)
    assert not luna.luna_install_dir().exists()
