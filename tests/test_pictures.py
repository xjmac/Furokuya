"""Downloaded, cached and chosen pictures: what is stored, what is refused, and when a server is asked again."""

import io
import os
import socket
import struct
import threading
import time
import zlib

import pytest
import requests
import urllib3
from PIL import Image

from vnpatchmanager import cover_art_manager, pictures
from vnpatchmanager.cover_art_manager import CoverArtManager
from vnpatchmanager.gui.look import letter_cover
from vnpatchmanager.pictures import NotAPicture, UnreachableHosts, http_session, open_picture, picture_size
from vnpatchmanager.steamgriddb_client import SteamGridDBClient

APP_ID = "900001"
pytestmark = pytest.mark.filterwarnings("ignore::PIL.Image.DecompressionBombWarning")
LOGIN_PAGE = b"<html>Log in to this network</html>"


def _picture(size=(600, 900), fmt="JPEG", frames=1) -> bytes:
    buffer = io.BytesIO()
    pages = [Image.new("RGB", size, (index * 40, 60, 200)) for index in range(frames)]
    pages[0].save(buffer, format=fmt, **({"save_all": True, "append_images": pages[1:]} if frames > 1 else {}))
    return buffer.getvalue()


def _huge_png(width, height) -> bytes:
    """The start of a PNG that claims this size."""
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    chunk = struct.pack(">I", len(header)) + b"IHDR" + header
    data = zlib.compress(b"\0" * 64)
    return (
        b"\x89PNG\r\n\x1a\n" + chunk + struct.pack(">I", zlib.crc32(chunk[4:]))
        + struct.pack(">I", len(data)) + b"IDAT" + data + struct.pack(">I", zlib.crc32(b"IDAT" + data))
    )


class Response:
    def __init__(self, status=404, content=b"", json=None):
        self.status_code, self.content, self._json = status, content, json or {}

    def json(self):
        if self.content:
            raise ValueError("not JSON")
        return self._json


class Session:
    """Answers with the first of ``answers`` whose key is in the URL, else 404. An exception is raised."""

    def __init__(self, answers=None):
        self.answers, self.urls = answers or {}, []

    def get(self, url, headers=None, timeout=None, json=None):
        self.urls.append(url)
        found = next((answer for part, answer in self.answers.items() if part in url), Response())
        if isinstance(found, Exception):
            raise found
        return Response(200, found) if isinstance(found, bytes) else found

    post = get


@pytest.fixture
def make(tmp_path):
    return lambda answers=None: CoverArtManager(cache_dir=tmp_path / "covers", session=Session(answers))


# ------------------------------------------------------------ what is a picture


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(_picture((3840, 1240)), id="4K hero"),
        pytest.param(_picture((600, 900), "PNG", frames=3), id="animated PNG"),
        pytest.param(_picture((600, 900), "WEBP", frames=3), id="animated WebP"),
        pytest.param(_picture((256, 256), "ICO"), id="icon"),
        pytest.param(_picture((40, 40), "GIF", frames=2), id="GIF"),
    ],
)
def test_real_art_is_accepted(data):
    assert picture_size(data) == open_picture(data).size


@pytest.mark.parametrize(
    "data", [b"", LOGIN_PAGE, _picture()[:-400], _picture(fmt="PNG")[:-60], _huge_png(13000, 13000)],
    ids=["empty", "login page", "cut JPEG", "cut PNG", "huge"],
)
def test_anything_else_is_not(data):
    assert picture_size(data) is None


def test_a_picture_that_would_fill_the_memory_is_refused_before_it_is_decoded(monkeypatch):
    monkeypatch.setattr(Image.Image, "load", lambda self: pytest.fail("decoded"))
    with pytest.raises(NotAPicture, match="13000x13000"):
        open_picture(_huge_png(13000, 13000))


def test_a_huge_picture_inside_an_icon_is_refused():
    png = _huge_png(13000, 13000)
    icon = struct.pack("<HHH", 0, 1, 1) + struct.pack("<BBBBHHII", 32, 32, 0, 0, 1, 32, len(png), 22) + png
    with pytest.raises(NotAPicture, match="13000x13000"):
        open_picture(icon)


@pytest.mark.parametrize("slot", ["capsule", "wide", "hero", "logo", "icon"])
def test_a_huge_chosen_picture_is_refused_with_the_reason(make, slot):
    manager = make()
    assert manager.set_specific_grid_asset(APP_ID, slot, _huge_png(13000, 13000)) is False
    assert "13000x13000" in manager.asset_problem(APP_ID, slot)


def test_a_huge_picture_in_the_cache_is_not_decoded(make, tmp_path):
    manager = make()
    huge = _huge_png(13000, 13000)
    for path in (manager.get_cached_path(APP_ID), manager.get_cached_hero_path(APP_ID), tmp_path / "chosen.png"):
        path.write_bytes(huge)
    assert manager.get_cover_image(APP_ID, size=(60, 90)) in manager._fallback_cache._buckets[(60, 90)].values()
    assert manager.banner_picture(APP_ID, "S", size=(64, 22)).tobytes() == letter_cover("S", (64, 22)).tobytes()
    assert manager.set_custom_artwork(APP_ID, tmp_path / "chosen.png") is False


# ------------------------------------------------------------ only pictures are stored


COVER_SOURCES = {
    "steam": "/900001/library_600x900",
    "vndb": "t.vndb.org",
    "matched": "/900002/library_600x900",
    "store": "store.invalid",
    "header": "/900001/header.jpg",
}
VNDB = Response(200, json={"results": [{"id": "v1", "title": "Sample VN", "image": {"url": "https://t.vndb.org/1.jpg"}}]})
STORE = Response(200, json={APP_ID: {"data": {"header_image": "https://store.invalid/header_292x136.jpg"}}})
GAME = {"name": "Sample VN", "vndb": {"vn_id": "v1", "matched_app_id": "900002"}}


@pytest.mark.parametrize("source", COVER_SOURCES)
def test_a_login_page_is_not_stored_as_a_cover(make, source):
    part = COVER_SOURCES[source]
    answers = {"api.vndb.org": VNDB, "store.steampowered.com": STORE}
    manager = make({**answers, part: LOGIN_PAGE})
    assert manager.download_cover(APP_ID, game_data=GAME) is False
    assert any(part in url for url in manager._session.urls)
    assert list(manager.cache_dir.iterdir()) == []
    manager._session.answers[part] = _picture()
    assert manager.download_cover(APP_ID, game_data=GAME) is True
    assert manager.get_cached_path(APP_ID).read_bytes() == _picture()


@pytest.mark.parametrize("part", ["/900001/", "/900002/"])
def test_a_login_page_is_not_stored_as_a_hero(make, part):
    manager = make({part: LOGIN_PAGE})
    assert manager.download_hero(APP_ID, game_data=GAME) is False
    assert list(manager.cache_dir.iterdir()) == []


@pytest.mark.parametrize("kind", ["cover", "hero"])
def test_a_login_page_from_steamgriddb_is_not_stored(make, kind):
    api = {"success": True, "data": {"id": 7}}
    assets = {"success": True, "data": [{"url": "https://art.invalid/1.png"}]}
    manager = make({"/games/steam/": Response(200, json=api), "/game/7": Response(200, json=assets), "art.invalid": LOGIN_PAGE})
    manager.steamgriddb_client = SteamGridDBClient("key", session=manager._session)
    assert getattr(manager, f"download_{kind}")(APP_ID) is False
    assert "https://art.invalid/1.png" in manager._session.urls
    assert list(manager.cache_dir.iterdir()) == []


@pytest.mark.parametrize("kind, part", [("cover", "library_600x900"), ("hero", "library_hero")])
def test_a_cached_file_that_is_no_picture_is_replaced(make, kind, part):
    good = _picture((600, 900) if kind == "cover" else (1920, 620))
    manager = make({part: good})
    path = manager.get_cached_path(APP_ID) if kind == "cover" else manager.get_cached_hero_path(APP_ID)
    for bad in (LOGIN_PAGE, good[:-400]):
        path.write_bytes(bad)
        assert getattr(manager, f"download_{kind}")(APP_ID) is True
        assert path.read_bytes() == good


@pytest.mark.parametrize("kind", ["cover", "hero"])
def test_a_file_that_cannot_be_read_now_is_kept(make, kind, monkeypatch):
    manager = make()
    path = manager.get_cached_path(APP_ID) if kind == "cover" else manager.get_cached_hero_path(APP_ID)
    good = _picture((900, 900))
    path.write_bytes(good)

    def refused(self):
        raise OSError(5, "Input/output error")

    with monkeypatch.context() as patched:
        patched.setattr(type(path), "read_bytes", refused)
        getattr(manager, f"download_{kind}")(APP_ID)
    assert manager._session.urls == []
    assert path.read_bytes() == good


def test_a_good_cached_picture_is_decoded_once(make, monkeypatch):
    manager = make()
    manager.get_cached_path(APP_ID).write_bytes(_picture())
    calls = []
    real = cover_art_manager.picture_size
    monkeypatch.setattr(cover_art_manager, "picture_size", lambda data: calls.append(1) or real(data))
    assert manager.download_cover(APP_ID) and manager.download_cover(APP_ID)
    assert len(calls) == 1


# ------------------------------------------------------------ art Steam has already


@pytest.fixture
def steam(tmp_path):
    root = tmp_path / "Steam"
    grid = root / "userdata" / "10001" / "config" / "grid"
    grid.mkdir(parents=True)
    (root / "grid").symlink_to(grid)
    (root / "appcache" / "librarycache" / APP_ID).mkdir(parents=True)
    return root


@pytest.mark.parametrize(
    "place, kind",
    [
        ("grid/900001p.jpg", "cover"),
        ("appcache/librarycache/900001/library_hero.jpg", "hero"),
        ("appcache/librarycache/900001_header.jpg", "hero"),
        ("grid/900001_hero.png", "hero"),
        ("grid/900001.jpg", "hero"),
    ],
)
def test_steams_own_art_is_checked_and_copied_atomically(make, steam, place, kind, monkeypatch):
    manager = make()
    if kind == "cover":
        look, target = manager.check_steam_grid, manager.get_cached_path(APP_ID)
    else:
        look, target = manager.check_steam_library_hero, manager.get_cached_hero_path(APP_ID)
    (steam / place).write_bytes(LOGIN_PAGE)
    assert look(APP_ID, steam) is False and not target.exists()

    (steam / place).write_bytes(_picture((900, 600)))
    target.write_bytes(b"old")
    replace = os.replace

    def interrupted(source, destination):
        raise OSError("ended here")

    monkeypatch.setattr(os, "replace", interrupted)
    assert look(APP_ID, steam) is False
    assert target.read_bytes() == b"old"
    monkeypatch.setattr(os, "replace", replace)
    assert look(APP_ID, steam) is True
    assert target.read_bytes() == _picture((900, 600))


# ------------------------------------------------------------ limits of a download


@pytest.fixture
def server(monkeypatch):
    """A web server at the other end of a Unix socket pair, for the real requests and urllib3 code."""
    answers, closed, threads = [], [], []

    def connect(connection):
        ours, theirs = socket.socketpair()
        ours.settimeout(connection.timeout if isinstance(connection.timeout, (int, float)) else 5)

        def serve():
            with theirs:
                try:
                    theirs.recv(65536)
                    for part in answers.pop(0):
                        theirs.sendall(part)
                except OSError:
                    closed.append(True)

        threads.append(threading.Thread(target=serve, daemon=True))
        threads[-1].start()
        return ours

    monkeypatch.setattr(urllib3.connection.HTTPConnection, "_new_conn", connect)
    yield answers, closed
    for thread in threads:
        thread.join(5)
        assert not thread.is_alive()


URL = "http://art.invalid/1.jpg"


def test_a_download_is_complete(server):
    answers, _closed = server
    body = _picture()
    answers.append([b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(body), body[:100], body[100:]])
    assert http_session().get(URL, timeout=2).content == body
    chunked = b"".join(b"%x\r\n%s\r\n" % (len(part), part) for part in (body[:900], body[900:])) + b"0\r\n\r\n"
    answers.append([b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n", chunked])
    assert http_session().get(URL, timeout=2).content == body
    packed = zlib.compress(body)
    answers.append([b"HTTP/1.1 200 OK\r\nContent-Encoding: deflate\r\nContent-Length: %d\r\n\r\n" % len(packed), packed])
    assert http_session().get(URL, timeout=2).content == body


@pytest.mark.parametrize("announced", [True, False])
def test_a_download_that_is_too_large_is_ended(server, monkeypatch, announced):
    answers, closed = server
    monkeypatch.setattr(pictures, "MAX_DOWNLOAD_BYTES", 100_000)
    close, ended = requests.Response.close, []
    monkeypatch.setattr(requests.Response, "close", lambda self: ended.append(1) or close(self))
    length = b"Content-Length: 90000000\r\n" if announced else b""
    answers.append([b"HTTP/1.1 200 OK\r\n" + length + b"\r\n", *[b"x" * 50_000] * 1800])
    with pytest.raises(pictures.AnswerTooLarge):
        http_session().get(URL, timeout=2)
    assert ended  # at once, not whenever Python cleans up
    deadline = time.monotonic() + 5
    while not closed and time.monotonic() < deadline:
        time.sleep(0.01)
    assert closed  # the connection was ended, not read to its end


def test_a_download_that_never_gets_done_is_ended(server, monkeypatch):
    """Each byte comes in time for the read timeout."""
    answers, _closed = server
    monkeypatch.setattr(pictures, "MAX_DOWNLOAD_SECONDS", 0.2)

    def drip():
        yield b"HTTP/1.1 200 OK\r\nContent-Length: 5000\r\n\r\n"
        for _ in range(100):
            time.sleep(0.02)
            yield b"x"

    answers.append(drip())
    start = time.monotonic()
    with pytest.raises(requests.exceptions.ReadTimeout):
        http_session().get(URL, timeout=2)
    assert time.monotonic() - start < 1


def test_a_connection_that_breaks_off_is_an_error(server):
    answers, _closed = server
    answers.append([b"HTTP/1.1 200 OK\r\nContent-Length: 5000\r\n\r\n", b"x"])
    with pytest.raises(requests.exceptions.ConnectionError):
        http_session().get(URL, timeout=2)


def test_covers_the_browser_and_steamgriddb_use_the_limits(tmp_path):
    for owner in (CoverArtManager(cache_dir=tmp_path), SteamGridDBClient("")):
        assert isinstance(owner._session.get_adapter("https://art.invalid"), pictures._LimitedAdapter)


# ------------------------------------------------------------ "nothing found" is only noted when it is true


UNSURE = [
    pytest.param(requests.exceptions.ConnectionError("offline"), id="offline"),
    pytest.param(requests.exceptions.ReadTimeout("slow"), id="timeout"),
    pytest.param(Response(429), id="too many requests"),
    pytest.param(Response(503), id="server error"),
    pytest.param(LOGIN_PAGE, id="login page"),
]
HERO_SOURCES = {"steam": "library_hero", "matched": "/900002/", "steamgriddb": "/games/steam/"}


@pytest.mark.parametrize("answer", UNSURE)
@pytest.mark.parametrize("source", HERO_SOURCES)
def test_a_hero_is_looked_for_again_when_a_source_could_not_say(make, source, answer):
    manager = make({HERO_SOURCES[source]: answer})
    manager.steamgriddb_client = SteamGridDBClient("key", session=manager._session)
    assert manager.download_hero(APP_ID, game_data=GAME) is False
    assert not (manager.cache_dir / f"{APP_ID}.hero-miss").exists()
    manager._session.answers.clear()
    manager.begin_scan()
    assert manager.download_hero(APP_ID, game_data=GAME) is False
    assert (manager.cache_dir / f"{APP_ID}.hero-miss").exists()


@pytest.mark.parametrize("answer", UNSURE)
@pytest.mark.parametrize("source", ["library_600x900", "api.vndb.org", "/900002/", "store.steampowered", "/games/steam/"])
def test_a_portrait_is_looked_for_again_when_a_source_could_not_say(make, source, answer):
    header = {"/900001/header.jpg": _picture((460, 215))}
    manager = make({source: answer, **header})
    manager.steamgriddb_client = SteamGridDBClient("key", session=manager._session)
    manager.download_cover(APP_ID, game_data=GAME)
    assert not manager._header_only_marker(APP_ID).exists()
    manager._session.answers = header
    manager.begin_scan()
    assert manager.download_cover(APP_ID, game_data=GAME) is True
    assert manager._header_only_marker(APP_ID).exists()


@pytest.mark.parametrize("error", [requests.exceptions.ConnectionError("offline"), requests.exceptions.ConnectTimeout("slow")])
def test_a_scan_without_a_network_does_not_wait_for_every_game(make, error):
    manager = make({"": error})
    for number in range(40):
        manager.download_cover(str(900001 + number), game_data=GAME)
        manager.download_hero(str(900001 + number), game_data=GAME)
    # Two tries for each server: Steam's two for pictures, its store, and VNDB.
    assert len(manager._session.urls) == 8
    manager.begin_scan()
    manager.download_hero(APP_ID)
    assert len(manager._session.urls) == 12


def test_a_server_that_gets_too_many_requests_is_left_alone(make):
    manager = make({"cdn.akamai": Response(429)})
    for number in range(5):
        manager.download_hero(str(900001 + number))
    assert len([url for url in manager._session.urls if "akamai" in url]) == 1


def test_one_lost_connection_does_not_end_the_search_for_other_games(make):
    manager = make({"900001/library_hero": requests.exceptions.ConnectionError("lost"), "900003/library_hero": _picture((1920, 620))})
    manager.download_hero(APP_ID)
    assert manager.download_hero("900003") is True


def test_a_server_is_asked_again_after_a_while(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(pictures.time, "monotonic", lambda: now[0])
    hosts = UnreachableHosts()
    hosts.failed(URL)
    assert not hosts.skip(URL)
    hosts.failed(URL)
    assert hosts.skip(URL) and not hosts.skip("http://other.invalid/1.jpg")
    now[0] += UnreachableHosts.RETRY_SECONDS
    assert not hosts.skip(URL)


# ------------------------------------------------------------ the store's pictures


def test_the_store_header_is_preferred_and_noted_as_wide(make):
    urls = {name: f"https://store.invalid/{name}.jpg" for name in ("capsule_imagev5", "capsule_image", "header_image")}
    manager = make({"store.steampowered": Response(200, json={APP_ID: {"data": urls}}), "header_image": _picture((460, 215)),
                    "capsule_image": _picture((184, 69))})
    assert manager.download_cover(APP_ID) is True
    assert picture_size(manager.get_cached_path(APP_ID).read_bytes()) == (460, 215)
    asked = len(manager._session.urls)
    assert manager.download_cover(APP_ID) is True
    assert len(manager._session.urls) == asked


def test_a_wide_picture_from_the_steam_grid_is_noted_as_well(make, steam, monkeypatch):
    monkeypatch.setattr("vnpatchmanager.steam_scanner.SteamScanner.get_steam_root", staticmethod(lambda: steam))
    (steam / "grid/900001.jpg").write_bytes(_picture((920, 430)))
    manager = make()
    assert manager.download_cover(APP_ID) is True
    assert manager._header_only_marker(APP_ID).exists()
