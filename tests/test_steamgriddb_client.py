from unittest.mock import patch, MagicMock

import pytest
import requests

from furokuya.steamgriddb_client import SteamGridDBClient


def _client_with_response(token, resp):
    session = MagicMock()
    session.get.return_value = resp
    return SteamGridDBClient(token, session=session), session


def test_steamgriddb_client_init_and_key():
    client = SteamGridDBClient("test_token_123", session=MagicMock())
    assert client.has_api_key() is True
    assert client.api_key == "test_token_123"

    client.set_api_key("")
    assert client.has_api_key() is False


def test_default_session_is_a_real_requests_session():
    client = SteamGridDBClient("")
    assert isinstance(client._session, requests.Session)


def test_steamgriddb_search_games():
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "success": True,
        "data": [{"id": 1001, "name": "Synthetic Visual Novel"}]
    }
    client, session = _client_with_response("fake_token", mock_resp)

    res = client.search_games("Synthetic Visual Novel")
    assert len(res) == 1
    assert res[0]["id"] == 1001
    session.get.assert_called_once()
    assert session.get.call_args.kwargs["headers"]["Authorization"] == "Bearer fake_token"


def test_steamgriddb_get_game_by_steam_appid():
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "success": True,
        "data": {"id": 5555}
    }
    client, _session = _client_with_response("fake_token", mock_resp)

    game_id = client.get_game_by_steam_appid("900001")
    assert game_id == 5555


def test_steamgriddb_get_assets():
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "success": True,
        "data": [
            {
                "id": 101,
                "url": "https://cdn.steamgriddb.com/grid/101.png",
                "thumb": "https://cdn.steamgriddb.com/thumb/101.jpg",
                "width": 600,
                "height": 900,
                "author": {"name": "ArtistAlpha"}
            }
        ]
    }
    client, mock_session = _client_with_response("fake_token", mock_resp)
    mock_get = mock_session.get

    assets = client.get_assets(5555, "hero", nsfw=True, animated=True)
    assert len(assets) == 1
    assert assets[0]["id"] == 101
    assert assets[0]["author"] == "ArtistAlpha"
    assert "nsfw=any" in mock_get.call_args[0][0]
    assert "types=static,animated" in mock_get.call_args[0][0]
    assert "epilepsy=any" in mock_get.call_args[0][0]

    client.get_assets(5555, "capsule", nsfw=False, animated=False)
    assert "nsfw=false" in mock_get.call_args[0][0]
    assert "types=static" in mock_get.call_args[0][0]
    assert "epilepsy=any" in mock_get.call_args[0][0]


def test_get_uses_injected_session_even_when_requests_is_patched():
    """Production always talks through the session; a patched requests.get is ignored (A4-M1)."""
    resp = MagicMock(status_code=200, content=b"image bytes")
    client, session = _client_with_response("", resp)

    with patch("requests.get", side_effect=AssertionError("module requests.get used")) as mod_get:
        assert client.download_image_bytes("https://example.invalid/a.png") == b"image bytes"

    mod_get.assert_not_called()
    session.get.assert_called_once()


def test_steamgriddb_get_fallback_assets_uses_injected_cover_manager():
    """The VNDB cover lookup goes through the given cover manager, never a fresh one (A4-H2)."""
    client = SteamGridDBClient("", session=MagicMock())  # No API key
    cover_manager = MagicMock()
    cover_manager.fetch_vndb_cover.return_value = "https://t.vndb.org/cv/00/900001.jpg"

    with patch(
        "furokuya.cover_art_manager.CoverArtManager",
        side_effect=AssertionError("a default CoverArtManager was built"),
    ):
        fallbacks = client.get_fallback_assets(
            app_id="900001",
            game_name="Sample VN",
            asset_type="capsule",
            vndb_meta={"matched_app_id": "900001", "vn_id": "v123"},
            cover_manager=cover_manager,
        )

    cover_manager.fetch_vndb_cover.assert_called_once_with(vn_id="v123", title="Sample VN")
    sources = [f["source"] for f in fallbacks]
    assert sources.count("Steam CDN") == 2
    assert "VNDB" in sources
    vndb = next(f for f in fallbacks if f["source"] == "VNDB")
    assert vndb["url"] == "https://t.vndb.org/cv/00/900001.jpg"


def test_steamgriddb_get_fallback_assets_default_manager_shares_client_session():
    """Without an injected manager, the VNDB lookup reuses the client's own session."""
    session = MagicMock()
    post_resp = MagicMock(status_code=200)
    post_resp.json.return_value = {
        "results": [{"id": "v123", "title": "Sample VN", "image": {"url": "https://t.vndb.org/cv/00/1.jpg"}}]
    }
    session.post.return_value = post_resp
    client = SteamGridDBClient("", session=session)

    fallbacks = client.get_fallback_assets(
        app_id="900001",
        game_name="Sample VN",
        asset_type="capsule",
        vndb_meta={"matched_app_id": "900001", "vn_id": "v123"},
    )

    session.post.assert_called_once()
    assert any(f["source"] == "VNDB" and f["url"] == "https://t.vndb.org/cv/00/1.jpg" for f in fallbacks)


@pytest.mark.parametrize("nsfw", [True, False])
def test_the_choice_of_the_page_about_adult_covers_reaches_vndb(nsfw):
    cover_manager = MagicMock()
    cover_manager.fetch_vndb_cover.return_value = None
    SteamGridDBClient("").get_fallback_assets(
        app_id="900001", game_name="Sample VN", asset_type="capsule", vndb_meta={"vn_id": "v123"}, cover_manager=cover_manager, nsfw=nsfw,
    )
    cover_manager.fetch_vndb_cover.assert_called_once_with(vn_id="v123", title="Sample VN", nsfw=nsfw)
