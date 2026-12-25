"""SteamGridDB that does not answer is something else than SteamGridDB without art, and the key stays out of the log."""

import io
import json
import logging
import time
import tkinter
from unittest.mock import patch

import pytest
import requests
from PIL import Image

from vnpatchmanager import VNPatchManagerApp
from vnpatchmanager.config_manager import ConfigManager
from vnpatchmanager.cover_art_manager import CoverArtManager
from vnpatchmanager.gui import settings_tab
from vnpatchmanager.gui.modals.artwork_browser import show_artwork_browser_modal
from vnpatchmanager.steamgriddb_client import SteamGridDBClient
from tests.test_config_save_safety import _settings_host

APP_ID = "900001"
KEY = "placeholder-key"


class Response:
    def __init__(self, status=200, data=None, text=None):
        self.status_code, self._data, self._text, self.content = status, data, text, b""

    def json(self):
        return json.loads(self._text) if self._text is not None else {"success": True, "data": self._data}


class Session:
    """``api`` is what SteamGridDB does; every other server has nothing."""

    def __init__(self, api):
        self.api, self.asked = api, 0

    def get(self, url, headers=None, timeout=None, json=None):
        if "steamgriddb.com" not in url:
            return Response(404)
        self.asked += 1
        if isinstance(self.api, Exception):
            raise self.api
        return self.api

    post = get


PROBLEMS = [
    pytest.param(Response(401), "key", "refused the API key", id="401"),
    pytest.param(Response(403), "key", "refused the API key", id="403"),
    pytest.param(Response(429), "busy", "too many requests", id="429"),
    pytest.param(Response(500), "server", "has a problem", id="500"),
    pytest.param(Response(text="<html>"), "server", "has a problem", id="no JSON"),
    pytest.param(Response(text='{"success": false}'), "server", "has a problem", id="no success"),
    pytest.param(requests.exceptions.ConnectionError("offline"), "network", "could not be reached", id="offline"),
    pytest.param(requests.exceptions.ReadTimeout("slow"), "network", "could not be reached", id="timeout"),
]
ASK = {
    "search": lambda client: client.search_games("Sample VN"),
    "game": lambda client: client.get_game_by_steam_appid(APP_ID),
    "art": lambda client: client.get_assets(7, "capsule"),
}


@pytest.mark.parametrize("ask", ASK)
@pytest.mark.parametrize("answer, kind, text", PROBLEMS)
def test_each_problem_is_told_apart_and_logged_once(ask, answer, kind, text, caplog):
    client = SteamGridDBClient(KEY, session=Session(answer))
    for _ in range(3):
        assert not ASK[ask](client)
        assert client.last_problem.kind == kind and text in client.last_problem.text
    assert len([record for record in caplog.records if "SteamGridDB" in record.getMessage()]) == 1

    client._session.api = Response(404)
    assert not ASK[ask](client)
    assert client.last_problem is None


def test_a_problem_belongs_to_the_thread_that_asked():
    import threading

    client = SteamGridDBClient(KEY, session=Session(Response(500)))
    thread = threading.Thread(target=lambda: client.search_games("Sample VN"))
    thread.start()
    thread.join(5)
    assert client.last_problem is None


# ------------------------------------------------------------ the key


@pytest.mark.parametrize("key", ["placeholder\nkey", "placeholder key", "placeholder\u00a0key", "pläceholder", "a\tb"])
def test_a_key_that_cannot_be_one_is_refused_and_not_logged(key, caplog):
    caplog.set_level(logging.DEBUG)
    client = SteamGridDBClient(key, session=Session(Response(data=[])))
    assert client.has_api_key() is False
    assert client.set_api_key(key) is False
    assert client.search_games("Sample VN") == [] and client._session.asked == 0
    assert key not in caplog.text and repr(key)[1:-1] not in caplog.text
    assert client.set_api_key(f"  {KEY}\n") is True and client.api_key == KEY


def test_the_key_is_removed_from_an_error(caplog):
    client = SteamGridDBClient(KEY, session=Session(requests.exceptions.InvalidHeader(f"bad value 'Bearer {KEY}'")))
    client.search_games("Sample VN")
    assert "bad value" in caplog.text and KEY not in caplog.text


def test_settings_say_that_a_key_is_refused_and_keep_the_stored_one(temp_config_dir, monkeypatch):
    _, cfg_file = temp_config_dir
    said = []
    monkeypatch.setattr(settings_tab.dialogs, "notify", lambda app, title, body, **k: said.append(body))
    config = ConfigManager()
    config.config["steamgriddb_api_key"] = KEY
    config.save_config()
    host = _settings_host(config)
    host.entry_sgdb_key.get = lambda: "placeholder key 2"
    host.save_settings()
    saved = json.loads(cfg_file.read_text())
    assert saved["steamgriddb_api_key"] == KEY and saved["local_path"] == "/home/user/patches"
    host.steamgriddb_client.set_api_key.assert_not_called()
    assert len(said) == 1 and "not saved" in said[0] and "spaces" in said[0]
    assert host._settings_save_error == said[0]  # the rescan does not write over it


# ------------------------------------------------------------ automatic art


def _scan(manager, games=6):
    for number in range(games):
        manager.download_cover(str(900001 + number), game_data={"name": "Sample VN"})
        manager.download_hero(str(900001 + number), game_data={"name": "Sample VN"})


@pytest.mark.parametrize("status", [401, 403, 429])
def test_the_rest_of_a_scan_does_not_ask_in_vain(tmp_path, status):
    session = Session(Response(status))
    manager = CoverArtManager(tmp_path / "covers", session, SteamGridDBClient(KEY, session=session))
    _scan(manager)
    assert session.asked == 1
    manager.begin_scan()
    _scan(manager)
    assert session.asked == 2


def test_a_new_key_is_tried_at_once(tmp_path):
    session = Session(Response(401))
    manager = CoverArtManager(tmp_path / "covers", session, SteamGridDBClient(KEY, session=session))
    _scan(manager)
    manager.steamgriddb_client.set_api_key("placeholder-key-2")
    _scan(manager)
    assert session.asked == 2


# ------------------------------------------------------------ the artwork browser


@pytest.fixture
def app(temp_config_dir):
    with patch.object(VNPatchManagerApp, "refresh_data"):
        instance = VNPatchManagerApp()
    instance.withdraw()
    tkinter._default_root = instance
    yield instance
    instance.destroy()


def _texts(widget):
    found = []
    for child in widget.winfo_children():
        try:
            found.append(str(child.cget("text")))
        except (ValueError, tkinter.TclError):
            pass
        found += _texts(child)
    return found


@pytest.mark.parametrize("fallbacks", [1, 0])
def test_the_browser_says_what_is_wrong_and_shows_the_other_pictures(app, fallbacks):
    picture = io.BytesIO()
    Image.new("RGB", (60, 90)).save(picture, format="PNG")
    client = app.steamgriddb_client
    client.set_api_key(KEY)
    client._session = Session(Response(401))
    asset = {"url": "https://art.invalid/1.png", "source": "Steam CDN", "author": "Steam"}
    with patch.object(client, "get_fallback_assets", side_effect=lambda **_k: [dict(asset)] * fallbacks), \
         patch.object(client, "download_image_bytes", return_value=picture.getvalue()):
        modal = show_artwork_browser_modal(app, APP_ID, {"name": "Sample VN"})
        for asked in (1, 2):  # an answer with a problem is not kept for the next look at the tab
            modal._fetch_and_render_assets()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not any("refused the API key" in text for text in _texts(modal._body)):
                app.update()
                time.sleep(0.01)
            texts = _texts(modal._body)
            assert any("SteamGridDB refused the API key. Check it in Settings." in text for text in texts)
            assert not any("No artwork found" in text for text in texts)
            assert len(modal._card_widgets) == fallbacks
            assert client._session.asked == asked
        modal._close_modal()
