"""Art is only called applied when it is in Steam's folder."""

import io
from unittest.mock import MagicMock

import pytest
from PIL import Image

from furokuya import steam_scanner
from furokuya.cover_art_manager import CoverArtManager

APP_ID = "900001"
SLOTS = {"capsule": "p.jpg", "wide": ".jpg", "hero": "_hero.jpg", "logo": "_logo.png", "icon": "_icon.png"}


def _picture(size=(600, 900)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, (20, 60, 200)).save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.fixture
def steam(tmp_path, monkeypatch):
    root = tmp_path / "Steam"
    grid = root / "userdata" / "10001" / "config" / "grid"
    grid.mkdir(parents=True)
    monkeypatch.setattr(steam_scanner.SteamScanner, "get_steam_root", staticmethod(lambda: root))
    return root, grid


def _second_account(root):
    """Two accounts, and nothing says which one is in use."""
    (root / "userdata" / "10002").mkdir()


@pytest.mark.parametrize("source", ["steamgriddb", "vndb", "matched"])
def test_automatic_art_of_a_shortcut_is_in_steam(tmp_path, steam, source):
    """With pictures that can be decoded: a test with other bytes saw that nothing was written, and passed."""
    places = {"steamgriddb": "art.invalid", "vndb": "t.vndb.org", "matched": "/900002/library_600x900"}

    def get(url, headers=None, timeout=None):
        found = places[source] in url
        return MagicMock(status_code=200 if found else 404, content=_picture() if found else b"", json=dict)

    session = MagicMock(get=get)
    session.post.return_value = MagicMock(
        status_code=200, json=lambda: {"results": [{"id": "v1", "title": "Sample VN", "image": {"url": "https://t.vndb.org/1.jpg"}}]}
    )
    client = MagicMock(last_problem=None)
    client.get_assets.return_value = [{"url": "https://art.invalid/1.png"}]
    manager = CoverArtManager(tmp_path / "covers", session, client)
    game = {"name": "Sample VN", "is_non_steam": True, "vndb": {"vn_id": "v1", "matched_app_id": "900002"}}
    assert manager.download_cover(APP_ID, game_data=game) is True
    _root, grid = steam
    assert sorted(path.name for path in grid.iterdir()) == sorted(APP_ID + SLOTS[slot] for slot in SLOTS if slot != "logo")
    with Image.open(grid / f"{APP_ID}p.jpg") as cover:
        assert cover.size == (600, 900) and cover.getpixel((300, 450))[2] > 150


@pytest.mark.parametrize("slot", SLOTS)
@pytest.mark.parametrize("problem", [None, "account", "folder"])
def test_every_slot_says_whether_it_reached_steam(tmp_path, steam, slot, problem):
    root, grid = steam
    if problem == "account":
        _second_account(root)
    if problem == "folder":
        grid.rmdir()
        grid.write_text("not a folder")
    manager = CoverArtManager(tmp_path / "covers")
    assert manager.set_specific_grid_asset(APP_ID, slot, _picture()) is (problem is None)
    if problem is None:
        assert [path.name for path in grid.iterdir()] == [APP_ID + SLOTS[slot]]
    elif problem == "account":
        assert "which account is in use" in manager.asset_problem(APP_ID, slot)
