"""The library lists a shortcut under the id Steam uses for it.

Steam gives shortcuts added in its own window a random id. VNPM used to list
them under a computed one, so its launch option switch, art, video fix and
Proton installers went to an id Steam does not know.
"""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import vdf
from PIL import Image

from vnpatchmanager import steam_guard, steam_launch_options
from vnpatchmanager.cover_art_manager import CoverArtManager
from vnpatchmanager.non_steam_manager import calculate_shortcut_appid
from vnpatchmanager.patch_repository import PatchRepository
from vnpatchmanager.steam_scanner import SteamScanner

STORED = 0x9ABCDEF0


@pytest.fixture
def steam(tmp_path, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    root = tmp_path / "Steam"
    (root / "steamapps").mkdir(parents=True)
    (root / "steamapps" / "libraryfolders.vdf").write_text('"libraryfolders"\n{\n}\n', encoding="utf-8")
    monkeypatch.setattr(SteamScanner, "get_steam_root", staticmethod(lambda: root))
    exes = []
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "start.exe").write_bytes(b"MZ")
        exes.append(str(tmp_path / name / "start.exe"))
    return SimpleNamespace(root=root, a=exes[0], b=exes[1])


def _write(steam, *entries: tuple, account: str = "10001"):
    data = {}
    for index, (appid, name, exe, *options) in enumerate(entries):
        signed = appid - 0x100000000 if appid > 0x7FFFFFFF else appid
        data[str(index)] = {"appid": signed, "AppName": name, "Exe": f'"{exe}"', "LaunchOptions": "".join(options)}
    path = steam.root / "userdata" / account / "config" / "shortcuts.vdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(vdf.binary_dumps({"shortcuts": data}))
    return path


def _options(path) -> list:
    return [entry["LaunchOptions"] for entry in vdf.binary_loads(path.read_bytes())["shortcuts"].values()]


def _computed(exe: str, name: str = "Sample VN") -> str:
    return str(calculate_shortcut_appid(exe, name)[1])


def test_a_shortcut_is_listed_under_its_stored_id(steam):
    _write(steam, (STORED, "Sample VN", steam.a))
    game = SteamScanner.get_installed_games()[str(STORED)]
    assert (game["name"], game["exe_path"], game["shortcut_app_id"]) == ("Sample VN", steam.a, str(STORED))
    assert game["old_app_id"] == _computed(steam.a)


def test_a_shortcut_without_a_stored_id_gets_the_computed_one(steam):
    _write(steam, (0, "Sample VN", steam.a))
    games = SteamScanner.get_installed_games()
    assert list(games) == [_computed(steam.a)]
    assert games[_computed(steam.a)]["old_app_id"] == ""


def test_shortcuts_that_share_a_stored_id_are_both_listed(steam, caplog):
    _write(steam, (STORED, "Sample VN", steam.a), (STORED, "Other VN", steam.b), (STORED, "Other VN", steam.b))
    games = SteamScanner.get_installed_games()
    assert [game["name"] for game in games.values()] == ["Sample VN", "Other VN", "Other VN"]
    assert len({*games}) == 3 and all(key.isdigit() for key in games)
    assert {game["shortcut_app_id"] for game in games.values()} == {str(STORED)}
    assert "shares its app id" in caplog.text


def test_the_same_shortcut_of_two_accounts_is_one_game(steam):
    _write(steam, (STORED, "Sample VN", steam.a))
    _write(steam, (STORED + 1, "Sample VN", steam.a), account="10002")
    assert len(SteamScanner.get_installed_games()) == 1


def test_the_old_id_is_not_offered_when_another_game_has_it(steam):
    """VNPM added the second one, so that id is really its own."""
    _write(steam, (STORED, "Sample VN", steam.a), (int(_computed(steam.a)), "Renamed VN", steam.b))
    games = SteamScanner.get_installed_games()
    assert games[str(STORED)]["old_app_id"] == ""


# ------------------------------------------------------------------ what was stored under the old id


def _picture(path, colour: str) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (60, 90), color=colour).save(path)
    return path.read_bytes()


def test_cached_covers_and_grid_art_follow_the_shortcut(steam, tmp_path):
    grid = _write(steam, (STORED, "Sample VN", steam.a)).parent / "grid"
    old, new = _computed(steam.a), str(STORED)
    covers = CoverArtManager(cache_dir=tmp_path / "covers")
    cover = _picture(tmp_path / "covers" / f"{old}.jpg", "red")
    hero = _picture(tmp_path / "covers" / f"{old}_hero.jpg", "blue")
    logo = _picture(grid / f"{old}_logo.png", "green")
    _picture(grid / f"{old}p.jpg", "red")
    kept = _picture(grid / f"{new}p.png", "white")

    covers.adopt_art(new, old)

    assert covers.get_cached_path(new).read_bytes() == cover
    assert covers.get_cached_hero_path(new).read_bytes() == hero
    assert (grid / f"{new}_logo.png").read_bytes() == logo
    assert (grid / f"{new}p.png").read_bytes() == kept and not (grid / f"{new}p.jpg").exists()

    newer = _picture(tmp_path / "covers" / f"{new}.jpg", "black")
    covers.adopt_art(new, old)
    assert covers.get_cached_path(new).read_bytes() == newer, "a cover of its own is never replaced"


def test_a_patch_file_that_names_the_old_id_still_belongs_to_the_shortcut(steam, tmp_path):
    _write(steam, (STORED, "Sample VN", steam.a))
    folder = tmp_path / "patches" / "sample"
    folder.mkdir(parents=True)
    (folder / "patch.json").write_text(json.dumps({"steam_app_id": int(_computed(steam.a)), "actions": []}), encoding="utf-8")
    repo = PatchRepository(MagicMock(config={"mode": "local", "local_path": str(tmp_path / "patches")}))
    repo.refresh_patches()
    assert repo.available_patches[str(STORED)]["steam_app_id"] == str(STORED)
    assert repo.available_patches[str(STORED)]["patch_source_dir"] == str(folder)


# ------------------------------------------------------------------ the launch option


def _switch(steam, app_id: str, wrapper, enabled: bool = True) -> dict:
    return steam_launch_options.apply_luna_launch_option(
        app_id, enabled, wrapper_path=wrapper, is_non_steam=True, steam_root=steam.root
    )


def test_the_launch_option_reaches_the_listed_shortcut(steam, tmp_path):
    path = _write(steam, (STORED, "Sample VN", steam.a), (STORED, "Other VN", steam.b), (5, "Third VN", steam.b))
    wrapper = tmp_path / "luna-launch"
    for app_id, game in SteamScanner.get_installed_games().items():
        if game["name"] == "Other VN":
            assert _switch(steam, app_id, wrapper)["success"]
            assert steam_launch_options.read_luna_launch_option(
                app_id, wrapper_path=wrapper, is_non_steam=True, steam_root=steam.root
            )
    assert _options(path) == ["", f'"{wrapper}" %command%', ""]


def test_a_launch_option_queued_by_an_older_version_finds_its_shortcut(steam, tmp_path):
    wrapper = tmp_path / "luna-launch"
    path = _write(steam, (STORED, "Sample VN", steam.a, f'"{wrapper}" %command%'), (5, "Other VN", steam.b))
    old = _computed(steam.a)
    steam_guard.queue_change(
        {"kind": "luna_option", "app_id": old, "enabled": False, "is_non_steam": True, "wrapper_path": str(wrapper)},
        steam_root=steam.root,
    )
    assert steam_guard.pending_for_app(str(STORED)) == []
    assert len(steam_guard.pending_for_app(str(STORED), old_app_id=old)) == 1
    assert len(steam_guard.apply_pending_changes(steam_root=steam.root)["applied"]) == 1
    assert _options(path) == ["", ""]
