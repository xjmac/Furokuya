"""A non-Steam game added with Furokuya is in the library, also when no catalogue knows its title."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import vdf

from tests._library import listed
from furokuya import steam_guard
from furokuya.config_manager import ConfigManager
from furokuya.service import FurokuyaService
from furokuya.non_steam_manager import NonSteamManager
from furokuya.steam_scanner import SteamScanner

TITLE = "A Title Nobody Catalogued"


@pytest.fixture
def steam(tmp_path, monkeypatch, temp_config_dir):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    root = tmp_path / "Steam"
    (root / "steamapps").mkdir(parents=True)
    (root / "userdata" / "10001" / "config").mkdir(parents=True)
    monkeypatch.setattr(SteamScanner, "get_steam_root", staticmethod(lambda: root))
    game = tmp_path / "Sample"
    game.mkdir()
    (game / "start.exe").write_bytes(b"MZ")
    return SimpleNamespace(root=root, game=game, file=root / "userdata" / "10001" / "config" / "shortcuts.vdf")


def _write(steam, **fields):
    entry = {"appid": 5, "AppName": TITLE, "Exe": f'"{steam.game / "start.exe"}"', **fields}
    steam.file.write_bytes(vdf.binary_dumps({"shortcuts": {"0": entry}}))


def _service():
    service = FurokuyaService(config_manager=ConfigManager())
    service.repo.refresh_patches = MagicMock()
    return service


def _listed(service=None):
    return [game["name"] for game in listed(service or _service()).values()]


def _manager(steam):
    return NonSteamManager(steam.root, SimpleNamespace(cache={}, catalog_state=lambda: (), get_cached_vns=dict), MagicMock(), ConfigManager())


def test_a_shortcut_the_user_made_in_steam_is_listed_once_it_is_added_here(steam):
    _write(steam, tags={"0": "Mine"})
    service = _service()
    assert _listed(service) == []
    ok, message, appid = _manager(steam).register_non_steam_game(steam.game, TITLE)
    assert (ok, appid) == (True, 5), message
    (entry,) = vdf.binary_loads(steam.file.read_bytes())["shortcuts"].values()
    assert entry["tags"] == {"0": "Mine"}
    assert _listed(service) == [TITLE]  # a service that was made before sees it too


def test_a_game_furokuya_added_is_listed_by_its_tag(steam):
    _write(steam, tags={"0": "Visual Novel", "1": "Furokuya"})
    assert _listed() == [TITLE]


def test_a_removed_game_is_forgotten(steam):
    _write(steam)
    manager = _manager(steam)
    assert manager.register_non_steam_game(steam.game, TITLE)[0]
    assert ConfigManager().added_shortcuts() == {"5": TITLE}
    assert manager.remove_non_steam_game(TITLE, appid_32=5)[0]
    assert ConfigManager().added_shortcuts() == {}


def test_a_game_that_needs_no_patch_counts_as_patched(steam):
    _write(steam, tags={"0": "Visual Novel", "1": "Furokuya"})
    (game,) = listed(_service()).values()
    assert not game["status_info"]["no_patch_needed"] and not game["status_info"]["is_patched"]
    ConfigManager().note_no_patch_needed(5, True)
    (game,) = listed(_service()).values()
    assert game["status_info"]["no_patch_needed"] and game["status_info"]["is_patched"]
