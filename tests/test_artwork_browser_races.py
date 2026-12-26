"""Artwork browser: a slow fetch for an old tab is dropped, animation keeps one
timer per card, and a failed local upload says so."""

import io
import threading
import time
import tkinter
from unittest.mock import patch

import pytest
from PIL import Image

from vnpatchmanager import VNPatchManagerApp
from vnpatchmanager.gui.modals.artwork_browser import show_artwork_browser_modal

APP_ID = "900001"


@pytest.fixture
def app(temp_config_dir):
    with patch.object(VNPatchManagerApp, "refresh_data"):
        instance = VNPatchManagerApp()
    instance.withdraw()
    yield instance
    try:
        instance.destroy()
    except Exception:
        pass


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (10, 10), color="blue").save(buf, format="PNG")
    return buf.getvalue()


def _gif() -> bytes:
    frames = [Image.new("RGB", (10, 10), color=c) for c in ("red", "green")]
    buf = io.BytesIO()
    frames[0].save(buf, format="GIF", save_all=True, append_images=frames[1:], duration=30, loop=0)
    return buf.getvalue()


def _pump(app, seconds):
    end = time.time() + seconds
    while time.time() < end:
        app.update()
        time.sleep(0.02)


def _wait_for_cards(app, modal):
    deadline = time.time() + 5
    while not modal._card_widgets and time.time() < deadline:
        _pump(app, 0.05)


def _wait_for_text(app, modal, found):
    """The browser's texts, once one of them is what the test waits for, or after ten seconds."""
    deadline = time.time() + 10
    texts = _all_label_texts(modal)
    while not any(found(text) for text in texts) and time.time() < deadline:
        _pump(app, 0.05)
        texts = _all_label_texts(modal)
    return texts


def _asset(url):
    return {"id": 1, "url": url, "thumb": url, "width": 600, "height": 900}


def _open_browser(app, get_assets, download=_png):
    # Thumbnails are built on the worker thread and need a default Tk root.
    tkinter._default_root = app
    client = app.steamgriddb_client
    patches = [
        patch.object(client, "has_api_key", return_value=True),
        patch.object(client, "get_game_by_steam_appid", return_value=100),
        patch.object(client, "get_assets", side_effect=get_assets),
        patch.object(client, "get_fallback_assets", return_value=[]),
        patch.object(client, "download_image_bytes", side_effect=lambda *a, **k: download()),
    ]
    for p in patches:
        p.start()
    modal = show_artwork_browser_modal(app, APP_ID, {"name": "Sample VN", "is_non_steam": False})
    return modal, patches


def _close(modal, patches):
    for p in patches:
        p.stop()
    modal._close_modal()


def _all_label_texts(widget):
    out = []
    try:
        out.append(str(widget.cget("text")))
    except Exception:
        pass
    for child in widget.winfo_children():
        out.extend(_all_label_texts(child))
    return out


def test_slow_fetch_for_an_old_tab_does_not_fill_the_new_tab(app):
    release = threading.Event()

    def get_assets(_game_id, asset_type, **_kwargs):
        if asset_type == "hero":
            release.wait(10)
            return [_asset("https://example.com/old-hero.png")]
        return [_asset("https://example.com/new-wide.png")]

    modal, patches = _open_browser(app, get_assets)
    try:
        _pump(app, 0.3)
        modal._set_tab("Hero Banner")
        modal._set_tab("Wide Header")
        _wait_for_cards(app, modal)
        _pump(app, 0.3)
        assert [c["url"] for c in modal._card_widgets] == ["https://example.com/new-wide.png"]
        release.set()
        _pump(app, 0.6)
        assert [c["url"] for c in modal._card_widgets] == ["https://example.com/new-wide.png"]
    finally:
        release.set()
        _close(modal, patches)


def test_animation_keeps_one_timer_per_card(app):
    def get_assets(_game_id, _asset_type, **_kwargs):
        return [{**_asset("https://example.com/anim.gif"), "is_animated": True}]

    modal, patches = _open_browser(app, get_assets, download=_gif)
    try:
        modal._fetch_and_render_assets()
        _wait_for_cards(app, modal)
        _pump(app, 1.0)
        assert len(modal._card_widgets) == 1
        assert len(modal._animation_timers) == 1
    finally:
        _close(modal, patches)


def test_failed_local_upload_tells_the_user(app, tmp_path):
    modal, patches = _open_browser(app, lambda *a, **k: [])
    try:
        picked = tmp_path / "broken.png"
        picked.write_bytes(b"not an image")
        with patch.object(app.cover_manager, "set_specific_grid_asset", return_value=False):
            modal._apply_local_file(picked)
        assert any("Could not use broken.png" in t for t in _all_label_texts(modal))
    finally:
        _close(modal, patches)


@pytest.mark.parametrize("source", ["local file", "download"])
@pytest.mark.parametrize("tab, kind, start", [
    ("Wide Header", "wide", "Saved only in VNPM"), ("Logo (PNG)", "logo", "Not applied"),
])
def test_an_unknown_steam_account_is_not_shown_as_applied(app, tmp_path, monkeypatch, source, tab, kind, start):
    root = tmp_path / "Steam"  # two profiles and no recorded login
    for account in ("10001", "10002"):
        (root / "userdata" / account / "config").mkdir(parents=True)
    monkeypatch.setattr(app.cover_manager, "_resolve_steam_root", lambda _root: root)
    picked = tmp_path / "picture.png"
    picked.write_bytes(_png())
    modal, patches = _open_browser(app, lambda *a, **k: [])
    try:
        modal._set_tab(tab)
        _wait_for_text(app, modal, lambda text: text == "No items found.")  # it would replace the note
        if source == "download":
            modal._apply_selected_asset("https://example.com/picture.png", kind)
        else:
            modal._apply_local_file(picked)
        texts = _wait_for_text(app, modal, lambda text: "which account is in use" in text)
        assert any(start in text and "which account is in use" in text for text in texts), texts
        assert not any("✅" in text for text in texts)
        assert not list(root.rglob("grid"))
        # Once Steam says who is logged in, the same choice works and the note is gone.
        monkeypatch.setattr(app.cover_manager, "active_grid_dir", lambda _root=None: tmp_path / "grid")
        modal._apply_local_file(picked)
        assert any("Applied local image" in text for text in _all_label_texts(modal))
        assert app.cover_manager.asset_problem(APP_ID, kind) == ""
    finally:
        _close(modal, patches)
