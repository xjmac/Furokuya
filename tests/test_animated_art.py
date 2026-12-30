"""Which pictures are called animated, and that an animated one reaches Steam as it is."""

import io
import tkinter
from unittest.mock import MagicMock, patch

import pytest
from PIL import Image

from tests._window import artwork_page, pump, searched
from furokuya import FurokuyaApp
from furokuya.cover_art_manager import CoverArtManager
from furokuya.steamgriddb_client import SteamGridDBClient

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
@pytest.mark.parametrize("slot", ["capsule", "wide", "hero", "logo"])
def test_an_animated_picture_is_written_unchanged(tmp_path, slot, fmt):
    grid = tmp_path / "Steam" / "userdata" / "10001" / "config" / "grid"
    grid.mkdir(parents=True)
    data = _picture(fmt, frames=3)
    assert CoverArtManager(tmp_path / "covers").set_specific_grid_asset(APP_ID, slot, data, tmp_path / "Steam") is True
    assert [path.read_bytes() for path in grid.iterdir()] == [data]


def test_an_icon_stands_still(tmp_path):
    """Steam gets it as a small PNG and draws it at 20 pixels."""
    grid = tmp_path / "Steam" / "userdata" / "10001" / "config" / "grid"
    grid.mkdir(parents=True)
    covers = CoverArtManager(tmp_path / "covers")
    assert covers.set_specific_grid_asset(APP_ID, "icon", _picture("WEBP", frames=3), tmp_path / "Steam") is True
    [icon] = grid.iterdir()
    with Image.open(icon) as picture:
        assert (icon.name, picture.size, getattr(picture, "n_frames", 1)) == (f"{APP_ID}_icon.png", (64, 64), 1)


@pytest.fixture
def app(temp_config_dir):
    with patch.object(FurokuyaApp, "refresh_data"):
        instance = FurokuyaApp()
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
        page = artwork_page(app)
        searched(app, page)
        if animated:
            pump(app, lambda: page._moving and page._moving.frames)
        assert ["moving" in item.widget.name for item in page.items] == [animated]
        assert bool(page._moving) is animated
        assert "https://art.invalid/1.webm" not in asked
        assert [url.rsplit("/", 1)[1] for url in asked if url.endswith("full")] == downloads
        page.close()
