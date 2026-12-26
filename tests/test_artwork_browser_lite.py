"""Artwork browser on a Deck: static small previews, only the focused card
animates, one fetch per tab, and a small download pool."""

import gc
import io
import threading
import time
import tkinter
from unittest.mock import patch

import pytest
from PIL import Image

from vnpatchmanager import VNPatchManagerApp
from vnpatchmanager.controller_manager import ACTION_RIGHT
from vnpatchmanager.gui.modals import artwork_browser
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
    gc.collect()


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


def _until(app, predicate, timeout=30.0):
    end = time.time() + timeout
    while time.time() < end:
        app.update()
        if predicate():
            return True
        time.sleep(0.02)
    return False


def _animated_asset(n):
    return {
        "id": n,
        "url": f"https://example.com/full{n}.gif",
        "thumb": f"https://example.com/thumb{n}.png",
        "is_animated": True,
    }


def _open_browser(app, get_assets, download):
    tkinter._default_root = app
    client = app.steamgriddb_client
    patches = [
        patch.object(client, "has_api_key", return_value=True),
        patch.object(client, "get_game_by_steam_appid", return_value=100),
        patch.object(client, "get_assets", side_effect=get_assets),
        patch.object(client, "get_fallback_assets", return_value=[]),
        patch.object(client, "download_image_bytes", side_effect=download),
    ]
    for p in patches:
        p.start()
    modal = show_artwork_browser_modal(app, APP_ID, {"name": "Sample VN", "is_non_steam": False})
    modal._fetch_and_render_assets()
    return modal, patches


def _close(modal, patches):
    for p in patches:
        p.stop()
    modal._close_modal()


def test_previews_use_small_thumbs_and_only_the_focused_card_downloads_the_full_asset(app):
    requested = []

    def download(url, timeout=12):
        requested.append(url)
        return _gif() if url.endswith(".gif") else _png()

    modal, patches = _open_browser(
        app, lambda *a, **k: [_animated_asset(1), _animated_asset(2), _animated_asset(3)], download
    )
    try:
        assert _until(app, lambda: len(modal._card_widgets) == 3)
        # The focused (first) card animates; the others stay as small static thumbs.
        assert _until(app, lambda: "https://example.com/full1.gif" in requested)
        _pump(app, 0.3)
        assert "https://example.com/full2.gif" not in requested
        assert "https://example.com/full3.gif" not in requested
        for n in (1, 2, 3):
            assert f"https://example.com/thumb{n}.png" in requested
        assert _until(app, lambda: len(modal._animation_timers) == 1)

        # Moving focus hands the animation to the next card; still one timer.
        modal._controller_handler(ACTION_RIGHT)
        assert _until(app, lambda: "https://example.com/full2.gif" in requested)
        _pump(app, 0.3)
        assert "https://example.com/full3.gif" not in requested
        assert len(modal._animation_timers) == 1
    finally:
        _close(modal, patches)


def test_animation_decodes_at_most_the_frame_cap(app):
    """A long animated asset is cut at MAX_ANIMATION_FRAMES decoded frames."""
    total = artwork_browser.MAX_ANIMATION_FRAMES + 30
    frames = [Image.new("RGB", (4, 4), color=(i, 255 - i, 0)) for i in range(total)]
    buf = io.BytesIO()
    frames[0].save(buf, format="GIF", save_all=True, append_images=frames[1:], duration=30, loop=0)
    long_gif = buf.getvalue()
    assert Image.open(io.BytesIO(long_gif)).n_frames == total

    created = []
    at_full_download = []
    real_image = artwork_browser.ctk.CTkImage

    def counting_image(*args, **kwargs):
        created.append(1)
        return real_image(*args, **kwargs)

    def download(url, timeout=12):
        if url.endswith(".gif"):
            at_full_download.append(len(created))
            return long_gif
        return _png()

    modal, patches = _open_browser(app, lambda *a, **k: [_animated_asset(1)], download)
    try:
        with patch.object(artwork_browser.ctk, "CTkImage", side_effect=counting_image):
            assert _until(app, lambda: len(modal._card_widgets) == 1)
            assert _until(app, lambda: len(modal._animation_timers) == 1, timeout=10)
            assert len(at_full_download) == 1
            decoded = len(created) - at_full_download[0]
    finally:
        _close(modal, patches)
    assert decoded == artwork_browser.MAX_ANIMATION_FRAMES


def test_animation_off_never_downloads_full_assets(app):
    requested = []

    def download(url, timeout=12):
        requested.append(url)
        return _png()

    modal, patches = _open_browser(app, lambda *a, **k: [_animated_asset(1)], download)
    try:
        assert _until(app, lambda: len(modal._card_widgets) == 1)
        # Turn Animated off through the modal's own switch, then refetch.
        switch = next(w for w in _walk(modal) if getattr(w, "_text", "") == "✨ Animated")
        switch.deselect()
        _pump(app, 0.3)  # let the focused card's first animation download finish
        requested.clear()
        modal._fetch_and_render_assets()
        assert _until(app, lambda: len(modal._card_widgets) == 1)
        _pump(app, 0.5)
        assert requested == ["https://example.com/thumb1.png"]
        assert modal._animation_timers == {}
    finally:
        _close(modal, patches)


def _walk(widget):
    yield widget
    for child in widget.winfo_children():
        yield from _walk(child)


def test_returning_to_a_tab_does_not_fetch_again(app):
    calls = []

    def get_assets(_game_id, asset_type, **_kwargs):
        calls.append(asset_type)
        return [{"id": 1, "url": f"https://example.com/{asset_type}.png", "thumb": f"https://example.com/{asset_type}.png"}]

    modal, patches = _open_browser(app, get_assets, lambda url, timeout=12: _png())
    try:
        assert _until(app, lambda: len(modal._card_widgets) == 1)
        assert calls == ["capsule"]
        modal._set_tab("Hero Banner")
        assert _until(app, lambda: calls == ["capsule", "hero"] and len(modal._card_widgets) == 1)
        modal._set_tab("Capsule")
        assert _until(app, lambda: [c["url"] for c in modal._card_widgets] == ["https://example.com/capsule.png"])
        _pump(app, 0.3)
        assert calls == ["capsule", "hero"]
    finally:
        _close(modal, patches)


def test_downloads_use_a_small_pool(app):
    lock = threading.Lock()
    state = {"now": 0, "max": 0}

    def download(url, timeout=12):
        with lock:
            state["now"] += 1
            state["max"] = max(state["max"], state["now"])
        time.sleep(0.05)
        with lock:
            state["now"] -= 1
        return _png()

    assets = [
        {"id": n, "url": f"https://example.com/{n}.png", "thumb": f"https://example.com/{n}.png"}
        for n in range(9)
    ]
    modal, patches = _open_browser(app, lambda *a, **k: list(assets), download)
    try:
        assert _until(app, lambda: len(modal._card_widgets) == 9, timeout=10)
        assert 1 < state["max"] <= artwork_browser.DOWNLOAD_POOL_SIZE
    finally:
        _close(modal, patches)
