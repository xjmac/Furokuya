"""A picture is downloaded from its address and put in its place."""

from unittest.mock import patch, MagicMock

from furokuya.steamgriddb_client import SteamGridDBClient
from furokuya.cover_art_manager import CoverArtManager


def test_steamgriddb_client_download_image_bytes():
    """Tests download_image_bytes on SteamGridDBClient."""
    client = SteamGridDBClient(api_key="test_key")

    # Empty URL returns None
    assert client.download_image_bytes("") is None

    # Success case
    mock_resp = MagicMock(status_code=200, content=b"fake_image_data")
    with patch.object(client, "_get", return_value=mock_resp):
        data = client.download_image_bytes("https://example.com/art.jpg")
        assert data == b"fake_image_data"

    # HTTP Error case
    mock_err_resp = MagicMock(status_code=404, content=b"")
    with patch.object(client, "_get", return_value=mock_err_resp):
        assert client.download_image_bytes("https://example.com/missing.jpg") is None

    # Exception case
    with patch.object(client, "_get", side_effect=RuntimeError("Network offline")):
        assert client.download_image_bytes("https://example.com/err.jpg") is None


def test_cover_art_manager_download_and_set_specific_asset(tmp_path):
    """Tests download_image_bytes and download_and_set_specific_asset on CoverArtManager."""
    cm = CoverArtManager(cache_dir=tmp_path / "covers")

    # Empty URL
    assert cm.download_image_bytes("") is None

    # Successful download
    mock_resp = MagicMock(status_code=200, content=b"cover_bytes")
    with patch.object(cm, "_get", return_value=mock_resp):
        assert cm.download_image_bytes("https://example.com/cover.jpg") == b"cover_bytes"

    # download_and_set_specific_asset with client
    mock_client = MagicMock()
    mock_client.download_image_bytes.return_value = b"client_bytes"
    with patch.object(cm, "set_specific_grid_asset", return_value=True) as mock_set:
        success = cm.download_and_set_specific_asset(
            app_id="12345",
            asset_type="capsule",
            url="https://example.com/cap.png",
            steamgriddb_client=mock_client,
        )
        assert success is True
        mock_set.assert_called_once_with(
            app_id="12345",
            asset_type="capsule",
            image_bytes=b"client_bytes",
            steam_root=None,
        )
