"""Which pictures are called animated, and that an animated one reaches Steam as it is."""

import io
import time
import tkinter
from unittest.mock import MagicMock, patch

import pytest
from PIL import Image

from vnpatchmanager import VNPatchManagerApp
from vnpatchmanager.cover_art_manager import CoverArtManager
from vnpatchmanager.gui.modals.artwork_browser import show_artwork_browser_modal
from vnpatchmanager.steamgriddb_client import SteamGridDBClient

APP_ID = "900001"


def _picture(fmt="PNG", frames=1) -> bytes:
    buffer = io.BytesIO()
    pages = [Image.new("RGBA", (60, 90), (index * 90, 60, 200, 255)) for index in range(frames)]
    pages[0].save(buffer, format=fmt, **({"save_all": True, "append_images": pages[1:], "duration": 90} if frames > 1 else {}))
    return buffer.getvalue()


def _assets(items, **choice):
    response = MagicMock(status_code=200)
    response.json.return_value = {"success": True, "data": items}
    session = MagicMock()
    session.get.return_value = response
    return SteamGridDBClient("key", session=session).get_assets(7, "capsule", **choice), session.get.call_args.args[0]


@pytest.mark.parametrize(
    "item, animated",
    [
        ({"mime": "image/png", "thumb": "https://art.invalid/1.jpg"}, False),
        ({"mime": "image/webp", "thumb": "https://art.invalid/1.jpg"}, False),
        ({"mime": "image/png", "thumb": "https://art.invalid/1.webm"}, True),
        ({"mime": "image/webp", "types": "animated"}, True),
        ({"mime": "image/webp", "animated": True}, True),
        ({"mime": "image/gif"}, True),
    ],
)
def test_the_format_alone_does_not_make_a_picture_animated(item, animated):
    found, _url = _assets([{"id": 1, "url": "https://art.invalid/1", **item}])
    assert found[0]["is_animated"] is animated


@pytest.mark.parametrize("animated, types", [(True, "static,animated"), (False, "static")])
def test_animated_art_is_only_asked_for_when_it_is_wanted(animated, types):
    _found, url = _assets([], animated=animated)
    assert f"types={types}&" in url


@pytest.mark.parametrize("fmt", ["PNG", "WEBP"])
@pytest.mark.parametrize("slot", ["capsule", "wide", "hero", "logo", "icon"])
def test_an_animated_picture_is_written_unchanged(tmp_path, slot, fmt):
    grid = tmp_path / "Steam" / "userdata" / "10001" / "config" / "grid"
    grid.mkdir(parents=True)
    data = _picture(fmt, frames=3)
    assert CoverArtManager(tmp_path / "covers").set_specific_grid_asset(APP_ID, slot, data, tmp_path / "Steam") is True
    assert [path.read_bytes() for path in grid.iterdir()] == [data]


@pytest.fixture
def app(temp_config_dir):
    with patch.object(VNPatchManagerApp, "refresh_data"):
        instance = VNPatchManagerApp()
    instance.withdraw()
    tkinter._default_root = instance
    yield instance
    instance.destroy()


@pytest.mark.parametrize(
    "asset, thumb, animated, downloads",
    [
        ({"thumb": "https://art.invalid/1.png"}, _picture(), False, []),
        ({"thumb": "https://art.invalid/1.png"}, _picture("WEBP", frames=3), True, ["full"]),
        # A video cannot be shown. The card is there all the same, and moves once it has the focus.
        ({"thumb": "https://art.invalid/1.webm", "is_animated": True}, b"video", True, ["full"]),
    ],
    ids=["still", "moving thumbnail", "video thumbnail"],
)
def test_the_browser_labels_what_moves(app, asset, thumb, animated, downloads):
    client, asked = app.steamgriddb_client, []

    def download(url, timeout=12):
        asked.append(url)
        return _picture("WEBP", frames=3) if url.endswith("full") else thumb

    with patch.object(client, "get_fallback_assets", return_value=[{"url": "https://art.invalid/full", **asset}]), \
         patch.object(client, "download_image_bytes", side_effect=download):
        modal = show_artwork_browser_modal(app, APP_ID, {"name": "Sample VN"})
        modal._fetch_and_render_assets()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not (
            modal._card_widgets and bool(modal._animation_timers) is animated
        ):
            app.update()
            time.sleep(0.01)
        assert [card["animated"] for card in modal._card_widgets] == [animated]
        assert bool(modal._animation_timers) is animated
        assert "https://art.invalid/1.webm" not in asked
        assert [url.rsplit("/", 1)[1] for url in asked if url.endswith("full")] == downloads
        modal._close_modal()
