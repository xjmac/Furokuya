"""Art is only called applied when it is in Steam's folder."""

import io
import tkinter
from unittest.mock import MagicMock, patch

import pytest
from PIL import Image

from vnpatchmanager import VNPatchManagerApp, steam_scanner
from vnpatchmanager.cover_art_manager import CoverArtManager
from vnpatchmanager.gui import jobs
from vnpatchmanager.gui.artwork_page import KINDS
from tests._window import artwork_page, pump, searched, texts

APP_ID = "900001"
SLOTS = {"capsule": "p.jpg", "wide": ".jpg", "hero": "_hero.jpg", "logo": "_logo.png", "icon": "_icon.jpg"}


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


@pytest.fixture
def app(temp_config_dir):
    with patch.object(VNPatchManagerApp, "refresh_data"):
        instance = VNPatchManagerApp()
    instance.withdraw()
    tkinter._default_root = instance
    yield instance
    instance.destroy()


@pytest.mark.parametrize("problem", [None, "account", "folder"])
@pytest.mark.parametrize("source", ["download", "local file"])
def test_the_browser_says_so_for_every_slot(app, tmp_path, steam, problem, source):
    root, grid = steam
    if problem == "account":
        _second_account(root)
    if problem == "folder":
        grid.rmdir()
        grid.write_text("not a folder")
    chosen = tmp_path / "chosen.png"
    chosen.write_bytes(_picture())
    client = app.steamgriddb_client
    with patch.object(client, "get_fallback_assets", return_value=[]), \
         patch.object(client, "download_image_bytes", return_value=_picture()):
        page = artwork_page(app)
        for kind in KINDS:
            page.open_kind(kind)
            assert searched(app, page) == []
            if source == "download":
                page.use("https://art.invalid/1.png")
            else:
                page.use_file(str(chosen))
            pump(app, lambda: not jobs.running(app))
            assert page.strip.word.cget("text") == (f"{kind.name} changed" if problem is None else "That did not work"), texts(page.strip)
            assert (grid / (APP_ID + SLOTS[kind.key])).exists() is (problem is None)
        page.close()
