"""Steam's art for a non-Steam game: complete when the game is added again, gone when it is removed."""

from pathlib import Path
from types import SimpleNamespace

import pytest
import vdf
from PIL import Image

from furokuya import steam_guard
from furokuya.cover_art_manager import CoverArtManager
from furokuya.non_steam_manager import NonSteamManager

SLOTS = ("{}.jpg", "{}p.jpg", "{}_hero.jpg", "{}_icon.png")


@pytest.fixture
def steam(tmp_path, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    root = tmp_path / "Steam"
    config = root / "userdata" / "10001" / "config"
    grid = config / "grid"
    grid.mkdir(parents=True)
    game = tmp_path / "Sample VN" / "sample.exe"
    game.parent.mkdir()
    game.write_bytes(b"MZ")
    cover = CoverArtManager(cache_dir=tmp_path / "covers")

    def _no_network(*_args, **_kwargs):
        raise OSError("no network in this test")

    monkeypatch.setattr(cover, "_get", _no_network)
    monkeypatch.setattr(cover, "_post", _no_network)
    manager = NonSteamManager(root, SimpleNamespace(cache={}, catalog_state=lambda: (), get_cached_vns=dict), cover)
    return SimpleNamespace(root=root, config=config, grid=grid, game=game, cover=cover, manager=manager)


def _picture(path: Path, colour: tuple[int, int, int], size: tuple[int, int]) -> None:
    Image.new("RGB", size, colour).save(path, "JPEG")


def _names(steam) -> list[str]:
    return sorted(path.name for path in steam.grid.iterdir())


def _colour(path: Path) -> str:
    with Image.open(path) as picture:
        red, green, blue = picture.convert("RGB").resize((1, 1)).getpixel((0, 0))
    return {red: "red", green: "green", blue: "blue"}[max(red, green, blue)]


def _add(steam) -> int:
    ok, message, app_id = steam.manager.register_non_steam_game(steam.game, "Sample VN")
    assert ok, message
    return app_id


def test_a_game_that_is_added_again_gets_its_art_back(steam):
    app_id = _add(steam)
    _picture(steam.cover.get_cached_path(str(app_id)), (200, 0, 0), (600, 900))
    _picture(steam.cover.get_cached_hero_path(str(app_id)), (0, 0, 200), (1920, 620))
    assert steam.manager.remove_non_steam_game("Sample VN", app_id)[0]
    assert _names(steam) == []

    assert _add(steam) == app_id
    assert _names(steam) == sorted(name.format(app_id) for name in SLOTS)
    assert _colour(steam.grid / f"{app_id}p.jpg") == "red"
    assert _colour(steam.grid / f"{app_id}_hero.jpg") == "blue"
    assert _colour(steam.grid / f"{app_id}.jpg") == "blue"


def test_adding_again_keeps_the_art_that_is_there(steam):
    app_id = _add(steam)
    _picture(steam.cover.get_cached_path(str(app_id)), (200, 0, 0), (600, 900))
    (steam.grid / f"{app_id}p.png").write_bytes(b"picked by the user")
    _add(steam)
    assert (steam.grid / f"{app_id}p.png").read_bytes() == b"picked by the user"
    assert not (steam.grid / f"{app_id}p.jpg").exists()
    assert (steam.grid / f"{app_id}_hero.jpg").is_file()


def test_a_damaged_hero_in_the_cache_does_not_leave_the_slot_empty(steam):
    app_id = _add(steam)
    _picture(steam.cover.get_cached_path(str(app_id)), (200, 0, 0), (600, 900))
    steam.cover.get_cached_hero_path(str(app_id)).write_bytes(b"not a picture")
    _add(steam)
    assert _colour(steam.grid / f"{app_id}_hero.jpg") == "red"


def test_removing_deletes_every_format_of_this_game_only(steam):
    app_id = _add(steam)
    own = [f"{app_id}p.png", f"{app_id}.png", f"{app_id}.webp", f"{app_id}_hero.webp", f"{app_id}_logo.jpg",
           f"{app_id}_icon.png", f"{app_id}_icon.ico", f"{app_id}p.jpg"]
    others = [f"{app_id}9p.png", f"9{app_id}_hero.png", "900001p.png", "900001.jpg"]
    for name in own + others:
        (steam.grid / name).write_bytes(b"art")
    assert steam.manager.remove_non_steam_game("Sample VN", app_id)[0]
    assert _names(steam) == sorted(others)


def test_art_another_shortcut_still_uses_is_kept(steam):
    app_id = _add(steam)
    shortcuts = steam.config / "shortcuts.vdf"
    data = vdf.binary_loads(shortcuts.read_bytes())
    first = data["shortcuts"]["0"]
    data["shortcuts"]["1"] = {"appid": first["appid"], "AppName": "Other VN", "Exe": '"/home/user/other/start.exe"'}
    shortcuts.write_bytes(vdf.binary_dumps(data))
    (steam.grid / f"{app_id}p.png").write_bytes(b"art")
    assert steam.manager.remove_non_steam_game("Sample VN", app_id, exe_path=str(steam.game))[0]
    assert _names(steam) == [f"{app_id}p.png"]
