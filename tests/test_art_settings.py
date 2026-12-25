"""The settings for adult and animated art count for every picture VNPM fetches by itself."""

import re
import time
import tkinter
from unittest.mock import patch

import pytest

from vnpatchmanager import VNPatchManagerApp
from vnpatchmanager.config_manager import ConfigManager
from vnpatchmanager.cover_art_manager import CoverArtManager
from vnpatchmanager.gui.modals.artwork_browser import show_artwork_browser_modal
from vnpatchmanager.ipc_service import VNPMService
from vnpatchmanager.steamgriddb_client import SteamGridDBClient

EXPLICIT = "https://t.vndb.org/explicit.jpg"


class Response:
    def __init__(self, status=404, data=None):
        self.status_code, self._data, self.content = status, data, b""

    def json(self):
        return self._data


class Session:
    def __init__(self, sexual=2.0):
        self.sexual, self.asked = sexual, []

    def get(self, url, headers=None, timeout=None):
        self.asked.append(url)
        if "/games/steam/" in url:
            return Response(200, {"success": True, "data": {"id": 7}})
        return Response(200, {"success": True, "data": []}) if "steamgriddb.com" in url else Response()

    def post(self, url, json=None, headers=None, timeout=None):
        assert "image.sexual" in json["fields"]
        image = {"url": EXPLICIT, "sexual": self.sexual}
        return Response(200, {"results": [{"id": "v1", "title": "Sample VN", "image": image}]})


def _manager(tmp_path, settings, session):
    return CoverArtManager(tmp_path / "covers", session, SteamGridDBClient("key", session=session), lambda: settings)


@pytest.mark.parametrize("kind", ["cover", "hero"])
def test_steamgriddb_is_asked_for_what_is_wanted_at_that_moment(tmp_path, kind):
    settings, session = {}, Session()
    manager = _manager(tmp_path, settings, session)
    for choice, nsfw, types in (
        ({}, "any", "static,animated"),
        ({"steamgriddb_nsfw": False}, "false", "static,animated"),
        ({"steamgriddb_nsfw": True, "steamgriddb_animated": False}, "any", "static"),
    ):
        settings.update(choice)
        session.asked.clear()
        for marker in manager.cache_dir.glob("*.hero-miss"):
            marker.unlink()
        getattr(manager, f"download_{kind}")("900001")
        art = [url for url in session.asked if "/game/7" in url]
        assert art and all(f"nsfw={nsfw}&" in url and f"types={types}&" in url for url in art)


@pytest.mark.parametrize("ask", [{"vn_id": "v1"}, {"title": "Sample VN"}])
@pytest.mark.parametrize(
    "wanted, sexual, shown",
    [(True, 2.0, True), (False, 2.0, False), (False, 1.31, False), (False, 1.3, True), (False, 0, True), (False, None, True)],
)
def test_an_explicit_vndb_cover_is_left_out_when_adult_art_is_off(tmp_path, ask, wanted, sexual, shown):
    manager = _manager(tmp_path, {"steamgriddb_nsfw": wanted}, Session(sexual))
    assert manager.fetch_vndb_cover(**ask) == (EXPLICIT if shown else None)
    manager.download_cover("900001", game_data={"name": "Sample VN", "vndb": {"vn_id": "v1"}})
    assert (EXPLICIT in manager._session.asked) is shown


@pytest.fixture
def app(temp_config_dir):
    with patch.object(VNPatchManagerApp, "refresh_data"):
        instance = VNPatchManagerApp()
    instance.withdraw()
    tkinter._default_root = instance
    yield instance
    instance.destroy()


def test_the_window_and_new_shortcuts_follow_the_settings(app):
    """A shortcut had a cover manager of its own, without settings or SteamGridDB."""
    assert app.non_steam_manager.cover_manager is app.cover_manager
    app.cover_manager._session = Session()
    for wanted in (False, True):
        app.config_manager.update_and_save({"steamgriddb_nsfw": wanted})
        assert app.cover_manager.fetch_vndb_cover(vn_id="v1") == (EXPLICIT if wanted else None)


def test_a_shortcut_the_daemon_adds_follows_the_settings(temp_config_dir, tmp_path, monkeypatch):
    from vnpatchmanager import steam_guard

    config = ConfigManager()
    config.update_and_save({"steamgriddb_nsfw": False})
    service = VNPMService(config_manager=config)
    made = []
    monkeypatch.setattr(steam_guard, "default_handlers", lambda _root, manager: made.append(manager()) or {})
    monkeypatch.setattr(steam_guard, "apply_pending_changes", lambda **_kwargs: {})
    service.apply_pending_steam_changes()
    covers = made[0].cover_manager
    covers._session = Session()
    assert covers.fetch_vndb_cover(vn_id="v1") is None


def test_the_browser_follows_its_own_switch(app):
    session = app.cover_manager._session = Session()
    app.steamgriddb_client._session = session
    app.config_manager.config["steamgriddb_nsfw"] = True
    modal = show_artwork_browser_modal(app, "900001", {"name": "Sample VN", "vndb": {"vn_id": "v1"}})
    switch = next(widget for widget in _all(modal._body) if re.search("18", _text(widget)) and hasattr(widget, "deselect"))
    for wanted in (True, False):
        session.asked.clear()
        switch.select() if wanted else switch.deselect()
        modal._fetch_and_render_assets()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and "No items" not in " ".join(map(_text, _all(modal._body))):
            app.update()
            time.sleep(0.01)
        assert (EXPLICIT in session.asked) is wanted
    modal._close_modal()


def _all(widget):
    return [widget, *(inner for child in widget.winfo_children() for inner in _all(child))]


def _text(widget):
    try:
        return str(widget.cget("text"))
    except (ValueError, tkinter.TclError):
        return ""
