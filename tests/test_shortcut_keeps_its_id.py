"""Steam names a shortcut's Proton prefix, art and settings after its stored app id.

Changing that id gives the game an empty prefix, and its saves seem lost. An
update keeps the id, and the art goes to it.
"""

from types import SimpleNamespace

import pytest
import vdf

from scripts import add_to_steam
from furokuya import steam_guard
from furokuya.non_steam_manager import NonSteamManager, calculate_shortcut_appid

STEAMS_OWN_ID = 0x9ABCDEF0


@pytest.fixture
def steam(tmp_path, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    root = tmp_path / "Steam"
    config = root / "userdata" / "10001" / "config"
    config.mkdir(parents=True)
    game = tmp_path / "Sample"
    game.mkdir()
    (game / "start.exe").write_bytes(b"MZ")
    fetched = []
    cover = SimpleNamespace(download_cover=lambda appid, **_kw: fetched.append(appid))
    manager = NonSteamManager(root, SimpleNamespace(cache={}, catalog_state=lambda: (), get_cached_vns=dict), cover)
    return SimpleNamespace(root=root, config=config, game=game, exe=str(game / "start.exe"), manager=manager, fetched=fetched)


def _write(steam, *entries: dict) -> None:
    data = {"shortcuts": {str(index): entry for index, entry in enumerate(entries)}}
    (steam.config / "shortcuts.vdf").write_bytes(vdf.binary_dumps(data))


def _entries(steam) -> list:
    return list(vdf.binary_loads((steam.config / "shortcuts.vdf").read_bytes())["shortcuts"].values())


def _entry(exe: str, name: str = "Sample VN", appid: int = STEAMS_OWN_ID, **more) -> dict:
    return {"appid": appid - 0x100000000 if appid > 0x7FFFFFFF else appid, "AppName": name, "Exe": f'"{exe}"', **more}


def test_updating_a_shortcut_keeps_its_id_and_uses_it_for_the_art(steam):
    _write(steam, _entry(steam.exe, icon="/mine.png"))
    ok, message, appid = steam.manager.register_non_steam_game(steam.game, "Sample VN")
    assert ok, message
    assert appid == STEAMS_OWN_ID
    entry = _entries(steam)[0]
    assert entry["appid"] & 0xFFFFFFFF == STEAMS_OWN_ID and entry["icon"] == "/mine.png"
    assert steam.fetched == [str(STEAMS_OWN_ID)]


def test_a_new_title_keeps_the_id_so_a_game_added_in_steam_keeps_its_saves(steam):
    _write(steam, _entry(steam.exe, "start"))
    ok, message, appid = steam.manager.register_non_steam_game(steam.game, "Sample VN")
    assert ok, message
    entry = _entries(steam)[0]
    assert appid == entry["appid"] & 0xFFFFFFFF == STEAMS_OWN_ID
    assert entry["AppName"] == "Sample VN"
    assert steam.fetched == [str(STEAMS_OWN_ID)]


def test_picked_art_goes_to_the_stored_id(steam, tmp_path):
    _write(steam, _entry(steam.exe))
    picture = tmp_path / "picked.jpg"
    picture.write_bytes(b"picked")
    assert steam.manager.register_non_steam_game(steam.game, "Sample VN", custom_artwork={"portrait": picture})[0]
    assert [path.name for path in (steam.config / "grid").iterdir()] == [f"{STEAMS_OWN_ID}p.jpg"]


def test_a_replaced_shortcut_keeps_its_id_so_a_moved_game_keeps_its_saves(steam):
    _write(steam, _entry("/old/place/start.exe"))
    ok, message, appid = steam.manager.register_non_steam_game(steam.game, "Sample VN", replace_same_name=True)
    assert ok, message
    entry = _entries(steam)[0]
    assert appid == entry["appid"] & 0xFFFFFFFF == STEAMS_OWN_ID
    assert entry["Exe"] == f'"{steam.exe}"' and entry["icon"].endswith(f"/{STEAMS_OWN_ID}_icon.png")


@pytest.mark.parametrize("entry", [None, {"appid": 0}, {"appid": "none"}], ids=["new", "zero", "not a number"])
def test_only_a_shortcut_without_an_id_gets_a_computed_one(steam, entry):
    if entry is not None:
        _write(steam, {**_entry(steam.exe), **entry})
    computed = calculate_shortcut_appid(steam.exe, "Sample VN")[1]
    ok, message, appid = steam.manager.register_non_steam_game(steam.game, "Sample VN")
    assert ok, message
    assert [item["appid"] & 0xFFFFFFFF for item in _entries(steam)] == [computed] == [appid]


def test_the_installer_keeps_the_id_of_furokuyas_own_shortcut(steam, tmp_path):
    launcher = tmp_path / "bin" / "furokuya"
    _write(steam, _entry(str(launcher), "Renamed by the user"))
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "steam_grid_portrait.jpg").write_bytes(b"portrait")
    assert add_to_steam.register_shortcut(launcher, assets, [steam.config.parent]) == 1
    assert [entry["appid"] & 0xFFFFFFFF for entry in _entries(steam)] == [STEAMS_OWN_ID]
    assert [path.name for path in (steam.config / "grid").iterdir()] == [f"{STEAMS_OWN_ID}p.jpg"]
