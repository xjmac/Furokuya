"""Which Proton prefix belongs to a game, when Steam has more than one library."""

from pathlib import Path
from types import SimpleNamespace

import pytest
import vdf

from furokuya import luna
from furokuya.steam_scanner import SteamScanner

APP_ID = "900001"


@pytest.fixture
def steam(tmp_path, monkeypatch):
    root, card = tmp_path / "Steam", tmp_path / "card"
    (root / "steamapps").mkdir(parents=True)
    (card / "steamapps").mkdir(parents=True)
    libraries = {"libraryfolders": {"0": {"path": str(root)}, "1": {"path": str(card)}}}
    (root / "steamapps" / "libraryfolders.vdf").write_text(vdf.dumps(libraries), encoding="utf-8")
    monkeypatch.setattr(SteamScanner, "get_steam_root", staticmethod(lambda: root))
    return SimpleNamespace(root=root, card=card)


def _prefix(library: Path) -> Path:
    prefix = library / "steamapps" / "compatdata" / APP_ID / "pfx"
    prefix.mkdir(parents=True)
    (prefix / "user.reg").write_text("WINE REGISTRY Version 2\n", encoding="utf-8")
    return prefix


def _installed_in(library: Path) -> None:
    (library / "steamapps" / f"appmanifest_{APP_ID}.acf").write_text("", encoding="utf-8")


def test_a_prefix_left_in_the_main_library_is_not_the_one_in_use(steam):
    _prefix(steam.root)
    own = _prefix(steam.card)
    _installed_in(steam.card)
    assert luna.find_game_prefix(APP_ID) == own
    assert luna.find_compatdata_path(APP_ID) == own.parent


@pytest.mark.parametrize("library", ["root", "card"])
def test_the_only_prefix_is_found_in_any_library(steam, library):
    only = _prefix(getattr(steam, library))
    assert luna.find_game_prefix(APP_ID) == only
    _installed_in(steam.card)
    assert luna.find_game_prefix(APP_ID) == only


def test_a_game_that_was_never_started_has_none(steam, monkeypatch):
    assert luna.find_game_prefix(APP_ID) is None
    (_prefix(steam.root) / "user.reg").unlink()  # Proton never finished it
    assert luna.find_game_prefix(APP_ID) is None
    monkeypatch.setattr(SteamScanner, "get_steam_root", staticmethod(lambda: None))
    assert luna.find_game_prefix(APP_ID) is None
