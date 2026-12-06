"""The suite never reaches the real home, VNPM config, caches or Steam install.

These tests guard ``tests/_isolation.py`` (audit A4-H1, A5-H1, A4-M2, A4-M3,
A5-M5). Every test that creates files first checks that HOME is a temp dir,
so a broken isolation fixture fails here before anything is written.
"""

import importlib
import inspect
import io
import os
import pkgutil
from pathlib import Path

import pytest
from PIL import Image

import vnpatchmanager
from tests._isolation import REAL_HOME, REPO_ROOT


def _fake_home(tmp_path_factory) -> Path:
    home = Path.home().resolve()
    assert home != REAL_HOME
    assert home.is_relative_to(tmp_path_factory.getbasetemp().resolve())
    return home


def _jpeg_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 32), color="yellow").save(buf, format="JPEG")
    return buf.getvalue()


def _make_steam_under(home: Path) -> Path:
    steam = home / ".local" / "share" / "Steam"
    (steam / "steamapps").mkdir(parents=True)
    (steam / "userdata" / "10001" / "config" / "grid").mkdir(parents=True)
    return steam


def test_home_is_a_fresh_temp_dir(tmp_path_factory):
    home = _fake_home(tmp_path_factory)
    assert os.environ["HOME"] == str(Path.home())
    assert Path(os.path.expanduser("~")).resolve() == home
    for var in ("XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"):
        assert Path(os.environ[var]).resolve().is_relative_to(home)


def test_config_is_read_and_written_inside_fake_home(tmp_path_factory):
    home = _fake_home(tmp_path_factory)
    from vnpatchmanager.config_manager import ConfigManager, _get_config_dir, _get_config_file

    assert _get_config_dir().resolve().is_relative_to(home)
    assert _get_config_file().resolve().is_relative_to(home)

    cm = ConfigManager()
    assert cm.config["local_path"] == ""
    assert cm.config["smb_password"] == ""
    assert cm.config["steamgriddb_api_key"] == ""
    cm.config["local_path"] = "/home/user/patches"
    cm.save_config()
    assert _get_config_file().is_file()


def test_cache_share_lock_and_socket_paths_are_inside_fake_home(tmp_path_factory):
    home = _fake_home(tmp_path_factory)
    from vnpatchmanager import install_lock, ipc_service, patch_execution
    from vnpatchmanager.cover_art_manager import CoverArtManager
    from vnpatchmanager.luna import vnpm_share_dir
    from vnpatchmanager.vndb_scanner import VNDBScanner

    paths = {
        "covers": CoverArtManager.CACHE_DIR,
        "default cover manager": CoverArtManager().cache_dir,
        "vndb cache": VNDBScanner.CACHE_FILE,
        "patch sources": patch_execution.PATCH_SOURCE_ROOT,
        "tool bin": patch_execution.tool_bin_dir(),
        "locks": install_lock.LOCK_DIR,
        "socket": ipc_service.DEFAULT_SOCKET_PATH,
        "share dir": vnpm_share_dir(),
    }
    outside = {name: p for name, p in paths.items() if not Path(p).resolve().is_relative_to(home)}
    assert outside == {}


def test_install_lock_writes_only_inside_fake_home(tmp_path_factory, tmp_path):
    home = _fake_home(tmp_path_factory)
    from vnpatchmanager import install_lock

    with install_lock.install_lock(tmp_path / "Sample VN"):
        pass

    locks = list((home / ".cache" / "vnpatchmanager" / "locks").glob("*.lock"))
    assert len(locks) == 1


def test_steam_root_is_hidden_even_when_home_has_steam(tmp_path_factory):
    home = _fake_home(tmp_path_factory)
    _make_steam_under(home)
    from vnpatchmanager.non_steam_manager import NonSteamManager
    from vnpatchmanager.steam_scanner import SteamScanner

    assert SteamScanner.get_steam_root() is None
    assert NonSteamManager().steam_root is None
    assert SteamScanner.get_installed_games() == {}


def test_grid_writers_get_no_steam_root(tmp_path_factory, tmp_path):
    home = _fake_home(tmp_path_factory)
    steam = _make_steam_under(home)
    grid = steam / "userdata" / "10001" / "config" / "grid"
    from vnpatchmanager.cover_art_manager import CoverArtManager

    mgr = CoverArtManager(cache_dir=tmp_path / "covers")
    assert mgr.set_specific_grid_asset("900001", "hero", _jpeg_bytes()) is True
    image = tmp_path / "art.jpg"
    image.write_bytes(_jpeg_bytes())
    assert mgr.set_custom_artwork("900001", image) is True

    assert (tmp_path / "covers" / "900001_hero.jpg").is_file()
    assert list(grid.iterdir()) == []


@pytest.mark.steam_root_lookup
def test_steam_root_lookup_marker_searches_only_the_fake_home(tmp_path_factory):
    home = _fake_home(tmp_path_factory)
    from vnpatchmanager.steam_scanner import SteamScanner

    assert SteamScanner.get_steam_root() is None
    steam = _make_steam_under(home)
    assert SteamScanner.get_steam_root().resolve() == steam.resolve()


def test_inet_connect_is_blocked_and_recorded(vnpm_isolation):
    import socket

    from tests._isolation import NetworkBlockedError

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        with pytest.raises(NetworkBlockedError):
            sock.connect(("192.0.2.1", 80))
        with pytest.raises(NetworkBlockedError):
            sock.connect_ex(("192.0.2.1", 80))
    finally:
        sock.close()
    with pytest.raises(NetworkBlockedError):
        socket.getaddrinfo("example.invalid", 443)
    with pytest.raises(NetworkBlockedError):
        socket.create_connection(("192.0.2.1", 80), timeout=1)

    assert len(vnpm_isolation.blocked_network) == 4
    # Expected here; anything left in the list fails the test at teardown.
    vnpm_isolation.blocked_network.clear()


def test_real_requests_session_is_blocked_before_any_lookup(vnpm_isolation):
    import requests

    with pytest.raises(requests.exceptions.ConnectionError):
        requests.Session().get("https://example.invalid/", timeout=1)
    assert vnpm_isolation.blocked_network
    vnpm_isolation.blocked_network.clear()


def test_swallowed_network_error_is_still_recorded(vnpm_isolation, tmp_path):
    """A client with a real session and a broad except still shows up in the record."""
    from vnpatchmanager.cover_art_manager import CoverArtManager

    mgr = CoverArtManager(cache_dir=tmp_path / "covers")
    assert mgr.fetch_vndb_cover(vn_id="v1") is None
    assert vnpm_isolation.blocked_network
    vnpm_isolation.blocked_network.clear()


def test_unix_sockets_still_work(tmp_path):
    import socket

    path = str(tmp_path / "s.sock")
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        server.bind(path)
        server.listen(1)
        client.connect(path)
    finally:
        client.close()
        server.close()


def test_joystick_lookup_stays_inside_fake_home(tmp_path_factory):
    home = _fake_home(tmp_path_factory)
    from vnpatchmanager.controller_manager import GamepadControllerManager

    mgr = GamepadControllerManager()
    assert Path(mgr.JOYSTICK_GLOB).parent.resolve().is_relative_to(home)
    assert mgr._find_all_joystick_devices() == []

    fake = home / "dev" / "input" / "js0"
    fake.parent.mkdir(parents=True)
    fake.write_bytes(b"")
    assert mgr._find_all_joystick_devices() == [str(fake)]


def test_tk_root_without_display_skips(monkeypatch):
    import tkinter

    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    with pytest.raises(pytest.skip.Exception):
        tkinter.Tk()


def test_app_without_display_skips(monkeypatch):
    from vnpatchmanager import VNPatchManagerApp

    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    with pytest.raises(pytest.skip.Exception):
        VNPatchManagerApp()


def _module_paths():
    """Every Path held by a vnpatchmanager module or one of its classes."""
    for info in pkgutil.walk_packages(vnpatchmanager.__path__, prefix="vnpatchmanager."):
        if info.name.endswith("__main__"):
            continue
        module = importlib.import_module(info.name)
        for name, value in vars(module).items():
            if isinstance(value, Path):
                yield f"{info.name}.{name}", value
            elif inspect.isclass(value) and value.__module__ == module.__name__:
                for attr, attr_value in vars(value).items():
                    if isinstance(attr_value, Path):
                        yield f"{info.name}.{name}.{attr}", attr_value


def test_no_module_path_points_into_the_real_home(tmp_path_factory):
    home = _fake_home(tmp_path_factory)
    # Paths inside the source tree (bundled DB) are package data, not user data.
    package_root = Path(vnpatchmanager.__file__).resolve().parents[1]
    leaks = {}
    for name, value in _module_paths():
        expanded = value.expanduser()
        if not expanded.is_absolute():
            continue
        resolved = expanded.resolve()
        if any(resolved.is_relative_to(root) for root in (home, REPO_ROOT, package_root)):
            continue
        if resolved.is_relative_to(REAL_HOME):
            leaks[name] = value
    assert leaks == {}
