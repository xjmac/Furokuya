"""Art downloads: header-only art and missing heroes are not fetched again on every scan, cache writes are
atomic, and Steam's grid folder is read for the active account only.
"""

import io
import os
import time
from pathlib import Path
from unittest.mock import patch

import pytest
import vdf
from PIL import Image

from furokuya import cover_art_manager, steam_paths
from furokuya.cover_art_manager import CoverArtManager

APP_ID = "900001"
USER_A = "10001"
USER_B = "10002"


def _image(size) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (20, 60, 200)).save(buf, format="JPEG")
    return buf.getvalue()


class FakeResponse:
    def __init__(self, status=404, content=b""):
        self.status_code = status
        self.content = content

    def json(self):
        return {}


class FakeSession:
    """Answers 200 for URLs containing one of ``ok`` and 404 for the rest."""

    def __init__(self, ok=None):
        self.ok = ok or {}
        self.urls = []

    def get(self, url, headers=None, timeout=None):
        self.urls.append(url)
        for needle, data in self.ok.items():
            if needle in url:
                return FakeResponse(200, data)
        return FakeResponse(404)

    def post(self, url, json=None, headers=None, timeout=None):
        self.urls.append(url)
        return FakeResponse(404)


def _manager(tmp_path, session):
    return CoverArtManager(cache_dir=tmp_path / "covers", session=session)


# ------------------------------------------------------------ header-only art


def test_header_only_cover_is_not_fetched_again_on_the_next_scan(tmp_path):
    session = FakeSession({"header.jpg": _image((460, 215))})
    mgr = _manager(tmp_path, session)

    assert mgr.download_cover(APP_ID) is True
    assert mgr.get_cached_path(APP_ID).stat().st_size > 0
    first_scan_requests = len(session.urls)
    assert first_scan_requests > 5  # every capsule source was tried first

    assert mgr.download_cover(APP_ID) is True
    assert len(session.urls) == first_scan_requests


def test_header_only_cover_is_retried_after_the_retry_window(tmp_path):
    session = FakeSession({"header.jpg": _image((460, 215))})
    mgr = _manager(tmp_path, session)
    assert mgr.download_cover(APP_ID) is True
    seen = len(session.urls)

    old = time.time() - CoverArtManager.HEADER_ONLY_RETRY_SECONDS - 60
    marker = mgr._header_only_marker(APP_ID)
    os.utime(marker, (old, old))
    assert mgr.download_cover(APP_ID) is True
    assert len(session.urls) > seen


def test_real_portrait_cover_replaces_header_only_and_clears_the_marker(tmp_path):
    session = FakeSession({"header.jpg": _image((460, 215))})
    mgr = _manager(tmp_path, session)
    mgr.download_cover(APP_ID)
    marker = mgr._header_only_marker(APP_ID)
    assert marker.exists()

    old = time.time() - CoverArtManager.HEADER_ONLY_RETRY_SECONDS - 60
    os.utime(marker, (old, old))
    session.ok = {"library_600x900": _image((600, 900))}
    assert mgr.download_cover(APP_ID) is True
    assert not marker.exists()
    with Image.open(mgr.get_cached_path(APP_ID)) as im:
        assert im.size == (600, 900)


def test_hero_with_no_art_anywhere_is_not_searched_again(tmp_path):
    session = FakeSession()
    mgr = _manager(tmp_path, session)

    assert mgr.download_hero(APP_ID) is False
    first = len(session.urls)
    assert first > 0
    assert mgr.download_hero(APP_ID) is False
    assert len(session.urls) == first

    # Once the retry window has passed the lookup runs again.
    miss = mgr.cache_dir / f"{APP_ID}.hero-miss"
    old = time.time() - CoverArtManager.HEADER_ONLY_RETRY_SECONDS - 60
    os.utime(miss, (old, old))
    session.ok = {"library_hero.jpg": _image((1920, 620))}
    assert mgr.download_hero(APP_ID) is True
    assert not miss.exists()


# ------------------------------------------------------------ atomic cache writes


@pytest.mark.parametrize("status", [403, 500, 503])
def test_a_server_that_refuses_or_fails_leaves_no_marker(tmp_path, status):
    session = FakeSession()
    session.get = lambda url, headers=None, timeout=None: FakeResponse(status)
    mgr = _manager(tmp_path, session)
    with patch.object(CoverArtManager, "check_steam_library_hero", return_value=False):
        assert mgr.download_hero(APP_ID) is False
        assert not (mgr.cache_dir / f"{APP_ID}.hero-miss").exists()
        session.get = lambda url, headers=None, timeout=None: FakeResponse(200, _image((1920, 620)))
        assert mgr.download_hero(APP_ID) is True


def test_cover_and_hero_cache_files_are_written_atomically(tmp_path, monkeypatch):
    written = []
    real = cover_art_manager.atomic_write_bytes

    def spy(path, data, **kw):
        written.append(Path(path).name)
        return real(path, data, **kw)

    monkeypatch.setattr(cover_art_manager, "atomic_write_bytes", spy)
    session = FakeSession({"library_600x900": _image((600, 900)), "library_hero.jpg": _image((1920, 620))})
    mgr = _manager(tmp_path, session)

    assert mgr.download_cover(APP_ID) is True
    assert mgr.download_hero(APP_ID) is True

    assert f"{APP_ID}.jpg" in written
    assert f"{APP_ID}_hero.jpg" in written
    assert sorted(p.name for p in mgr.cache_dir.iterdir()) == [f"{APP_ID}.jpg", f"{APP_ID}_hero.jpg"]


def test_failed_cover_write_leaves_the_old_file(tmp_path, monkeypatch):
    mgr = _manager(tmp_path, FakeSession({"library_600x900": _image((600, 900))}))
    # A legacy wide file forces a re-download; make the write itself fail.
    mgr.get_cached_path(APP_ID).write_bytes(_image((460, 215)))
    wide = mgr.get_cached_path(APP_ID).read_bytes()

    def boom(path, data, **kw):
        raise OSError("disk full")

    monkeypatch.setattr(cover_art_manager, "atomic_write_bytes", boom)
    assert mgr.download_cover(APP_ID) is False
    assert mgr.get_cached_path(APP_ID).read_bytes() == wide


# ------------------------------------------------------------ grid reads: active account only


def _two_account_root(tmp_path) -> Path:
    root = tmp_path / "Steam"
    for acc in (USER_A, USER_B):
        (root / "userdata" / acc / "config" / "grid").mkdir(parents=True)
    (root / "steamapps").mkdir(exist_ok=True)
    users = {
        str(steam_paths.STEAM_ID64_BASE + int(acc)): {"AccountName": f"user{acc}", "MostRecent": recent, "Timestamp": "1700000000"}
        for acc, recent in ((USER_A, "1"), (USER_B, "0"))
    }
    login = root / "config" / "loginusers.vdf"
    login.parent.mkdir(parents=True, exist_ok=True)
    login.write_text(vdf.dumps({"users": users}, pretty=True), encoding="utf-8")
    return root


def test_check_steam_grid_reads_only_the_active_account(tmp_path):
    root = _two_account_root(tmp_path)
    mgr = _manager(tmp_path, FakeSession())
    other = root / "userdata" / USER_B / "config" / "grid" / f"{APP_ID}p.jpg"
    other.write_bytes(_image((600, 900)))

    assert mgr.check_steam_grid(APP_ID, steam_root=root, portrait_only=True) is False
    assert not mgr.get_cached_path(APP_ID).exists()

    mine = root / "userdata" / USER_A / "config" / "grid" / f"{APP_ID}p.jpg"
    mine.write_bytes(_image((600, 900)))
    assert mgr.check_steam_grid(APP_ID, steam_root=root, portrait_only=True) is True
    assert mgr.get_cached_path(APP_ID).read_bytes() == mine.read_bytes()


def test_steam_hero_search_reads_only_the_active_account(tmp_path):
    root = _two_account_root(tmp_path)
    mgr = _manager(tmp_path, FakeSession())
    hero_path = mgr.get_cached_hero_path(APP_ID)
    (root / "userdata" / USER_B / "config" / "grid" / f"{APP_ID}_hero.jpg").write_bytes(_image((1920, 620)))
    other_lib = root / "userdata" / USER_B / "config" / "librarycache"
    other_lib.mkdir()
    (other_lib / f"{APP_ID}_library_hero.jpg").write_bytes(_image((1920, 620)))

    assert mgr.check_steam_library_hero(APP_ID, steam_root=root) is False
    assert not hero_path.exists()

    (root / "userdata" / USER_A / "config" / "grid" / f"{APP_ID}_hero.jpg").write_bytes(_image((1920, 620)))
    assert mgr.check_steam_library_hero(APP_ID, steam_root=root) is True
    assert hero_path.exists()


def test_grid_reads_find_nothing_when_the_active_account_is_unknown(tmp_path):
    root = tmp_path / "Steam"  # two profiles, no loginusers.vdf
    for acc in (USER_A, USER_B):
        (root / "userdata" / acc / "config" / "grid").mkdir(parents=True)
        (root / "userdata" / acc / "config" / "grid" / f"{APP_ID}p.jpg").write_bytes(_image((600, 900)))
    mgr = _manager(tmp_path, FakeSession())
    assert mgr.check_steam_grid(APP_ID, steam_root=root, portrait_only=True) is False
    assert not mgr.get_cached_path(APP_ID).exists()
