"""Steam ignores the case of key names: a shortcut spelled another way is found, and keeps its spelling."""

from pathlib import Path
from types import SimpleNamespace

import pytest
import vdf

from scripts import add_to_steam
from vnpatchmanager import steam_guard
from vnpatchmanager.non_steam_manager import NonSteamManager, calculate_shortcut_appid
from vnpatchmanager.steam_scanner import SteamScanner

LAUNCHER = Path("/vnpm/bin/vnpm")


@pytest.fixture
def steam(tmp_path, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    root = tmp_path / "Steam"
    user = root / "userdata" / "10001"
    (user / "config").mkdir(parents=True)
    game = tmp_path / "Sample"
    game.mkdir()
    (game / "start.exe").write_bytes(b"MZ")
    cover = SimpleNamespace(download_cover=lambda *a, **k: None)
    manager = NonSteamManager(root, SimpleNamespace(bundled_db={}), cover)
    return SimpleNamespace(root=root, user=user, game=game, exe=str(game / "start.exe"), manager=manager)


def _write(steam, entry: dict) -> None:
    (steam.user / "config" / "shortcuts.vdf").write_bytes(vdf.binary_dumps({"Shortcuts": {"0": entry}}))


def _read(steam) -> dict:
    """The one section of the file; a second spelling beside it fails here."""
    data = vdf.binary_loads((steam.user / "config" / "shortcuts.vdf").read_bytes())
    assert list(data) == ["Shortcuts"]
    return data["Shortcuts"]


def _entry(exe: str, name: str = "Sample VN") -> dict:
    return {"AppID": -7, "appname": name, "exe": f'"{exe}"', "startdir": '"/old/"', "Icon": "/old.png", "launchoptions": "-a"}


def test_register_updates_the_shortcut_and_keeps_its_spelling(steam):
    _write(steam, _entry(steam.exe))
    ok, message, _ = steam.manager.register_non_steam_game(steam.game, "New name")
    assert ok, message
    signed, _ = calculate_shortcut_appid(steam.exe, "New name")
    assert _read(steam) == {"0": {
        "AppID": signed, "appname": "New name", "exe": f'"{steam.exe}"', "startdir": f'"{steam.game}/"',
        "Icon": "/old.png", "launchoptions": "-a",
    }}


def test_the_first_of_two_spellings_counts(steam):
    """VNPM used to add ``Exe`` beside ``exe`` and an empty ``shortcuts`` beside ``Shortcuts``."""
    entry = {**_entry(steam.exe), "Exe": '"/second.exe"'}
    path = steam.user / "config" / "shortcuts.vdf"
    path.write_bytes(vdf.binary_dumps({"Shortcuts": {"0": entry}, "shortcuts": {}}))
    ok, message, _ = steam.manager.register_non_steam_game(steam.game, "Sample VN")
    assert ok, message
    data = vdf.binary_loads(path.read_bytes())
    assert data["shortcuts"] == {} and list(data["Shortcuts"]) == ["0"]


def test_register_sees_and_replaces_a_same_name_shortcut(steam):
    _write(steam, _entry("/other/start.exe"))
    found = steam.manager.find_same_name_shortcuts(steam.game, "Sample VN")
    assert [(item["AppName"], item["Exe"]) for item in found] == [("Sample VN", "/other/start.exe")]
    ok, message, _ = steam.manager.register_non_steam_game(steam.game, "Sample VN")
    assert not ok and "already exists" in message
    ok, message, appid = steam.manager.register_non_steam_game(steam.game, "Sample VN", replace_same_name=True)
    assert ok, message
    entry = _read(steam)["0"]
    assert sorted(entry) == sorted(_entry(""))
    assert entry["exe"] == f'"{steam.exe}"' and entry["Icon"].endswith(f"{appid}_icon.jpg")


@pytest.mark.parametrize("key", ["exe", "stored id", "computed id"])
def test_remove_finds_the_shortcut(steam, key):
    _write(steam, _entry(steam.exe))
    ids = {"stored id": 0x100000000 - 7, "computed id": calculate_shortcut_appid(steam.exe, "Sample VN")[1]}
    exe = steam.exe if key == "exe" else None
    ok, message = steam.manager.remove_non_steam_game("Sample VN", appid_32=ids.get(key), exe_path=exe)
    assert ok, message
    assert _read(steam) == {}


def test_the_installer_helper_updates_and_removes_its_own_shortcut(steam, tmp_path):
    _write(steam, _entry(str(LAUNCHER), "Old VNPM"))
    assert add_to_steam.register_shortcut(LAUNCHER, tmp_path / "assets", [steam.user]) == 1
    assert [(e["appname"], sorted(e)) for e in _read(steam).values()] == [(add_to_steam.APP_NAME, sorted(_entry("")))]
    assert add_to_steam.remove_shortcut(LAUNCHER, [steam.user]) == 1
    assert _read(steam) == {}
    _write(steam, _entry(str(LAUNCHER)))
    assert add_to_steam.remove_own_shortcuts(LAUNCHER, [steam.user]) == (1, [])
    assert _read(steam) == {}


def test_the_installer_helper_names_another_shortcut_with_its_name(steam, tmp_path, capsys):
    _write(steam, _entry("/old/vnpm", add_to_steam.APP_NAME))
    assert add_to_steam.register_shortcut(LAUNCHER, tmp_path / "assets", [steam.user]) == 1
    assert "it starts /old/vnpm" in capsys.readouterr().out
    assert len(_read(steam)) == 2


def test_the_library_scan_lists_the_shortcut(steam, monkeypatch):
    _write(steam, _entry(steam.exe))
    (steam.root / "steamapps").mkdir()
    (steam.root / "steamapps" / "libraryfolders.vdf").write_text('"libraryfolders"\n{\n}\n', encoding="utf-8")
    monkeypatch.setattr(SteamScanner, "get_steam_root", staticmethod(lambda: steam.root))
    games = SteamScanner.get_installed_games()
    assert [(game["name"], game["exe_path"]) for game in games.values()] == [("Sample VN", steam.exe)]
