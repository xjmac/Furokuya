"""The video fix goes to the Proton prefix the game really uses."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import vdf

from vnpatchmanager import luna
from vnpatchmanager.codec_fixer import CodecFixer
from vnpatchmanager.ipc_service import VNPMService
from vnpatchmanager.steam_scanner import SteamScanner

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


def _prefix(library: Path, app_id: str = APP_ID) -> Path:
    prefix = library / "steamapps" / "compatdata" / app_id / "pfx"
    prefix.mkdir(parents=True)
    (prefix / "user.reg").write_text("WINE REGISTRY Version 2\n", encoding="utf-8")
    return prefix


def _installed_in(library: Path) -> None:
    (library / "steamapps" / f"appmanifest_{APP_ID}.acf").write_text("", encoding="utf-8")


def _fixed(prefix: Path) -> bool:
    return "DllOverrides" in (prefix / "user.reg").read_text(encoding="utf-8")


def test_a_prefix_left_in_the_main_library_is_not_the_one_in_use(steam):
    old, own = _prefix(steam.root), _prefix(steam.card)
    _installed_in(steam.card)
    ok, message = CodecFixer.apply_video_fixes(APP_ID)
    assert ok is True
    assert (_fixed(own), _fixed(old)) == (True, False)
    assert "own Steam library" not in message


def test_a_prefix_in_another_library_is_used_and_named(steam):
    old = _prefix(steam.root)
    _installed_in(steam.card)
    for expected in ("Successfully applied", "No change needed"):
        ok, message = CodecFixer.apply_video_fixes(APP_ID)
        assert ok is True
        assert _fixed(old)
        assert expected in message
        assert str(old.parent) in message
        assert "start the game once" in message


def test_the_luna_launch_finds_the_same_prefix(steam):
    _prefix(steam.root)
    own = _prefix(steam.card)
    _installed_in(steam.card)
    assert luna.find_compatdata_path(APP_ID) == own.parent


def test_a_shortcut_listed_under_another_id_gets_the_prefix_steam_uses(steam, tmp_path):
    listed, stored = _prefix(steam.root, "3000000002"), _prefix(steam.root, "3000000001")
    folder = tmp_path / "Sample VN"
    folder.mkdir()
    service = VNPMService(config_manager=MagicMock(config={}))
    service._scanned_game = lambda _app_id: {
        "name": "Sample VN", "path": str(folder), "is_non_steam": True, "shortcut_app_id": "3000000001",
    }
    assert service.fix_codecs("3000000002")["success"] is True
    assert (_fixed(stored), _fixed(listed)) == (True, False)
