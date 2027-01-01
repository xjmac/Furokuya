"""Without LunaTranslator installed, Furokuya downloads nothing and changes nothing in Steam or in its own folder."""

import socket
import stat
import sys
from pathlib import Path

import pytest
import requests
import vdf

from tests._games import APP_ID
from furokuya import cli, luna, steam_paths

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
