"""Suite-wide isolation from the machine running the tests.

Every test gets a fresh fake home outside the real one. The Furokuya config,
caches, share dir, install locks, the lock of the background service and patch-source cache all
live inside it, and ``SteamScanner.get_steam_root`` finds no Steam install, so
grid writers and library scans never reach a real Steam root.

Tests that exercise the Steam root lookup itself opt in with
``@pytest.mark.steam_root_lookup``. The real lookup then runs, but it still
only searches the fake home.

The suite also never reaches the network, the gamepad or a missing display:

- Any connect on a non-Unix socket, and any DNS lookup, raises
  ``NetworkBlockedError``. The attempt is recorded and the test fails at
  teardown even when production code swallowed the error.
- ``GamepadControllerManager`` looks for joysticks inside the fake home, so a
  connected controller never sends actions to a test window.
- Building a Tk root with neither ``DISPLAY`` nor ``WAYLAND_DISPLAY`` set skips
  the test instead of erroring.

Audit findings: A4-H1, A5-H1, A4-M2, A4-M3, A5-M5, A4-H2, A5-H2, A5-M7.
"""

from __future__ import annotations

import os
import socket
import tkinter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest

# Captured once at import, before any test changes HOME.
REAL_HOME = Path(os.path.expanduser("~")).resolve()
REPO_ROOT = Path(__file__).resolve().parents[1]

STEAM_ROOT_LOOKUP_MARKER = "steam_root_lookup"

_XDG_DIRS = {
    "XDG_CONFIG_HOME": (".config",),
    "XDG_CACHE_HOME": (".cache",),
    "XDG_DATA_HOME": (".local", "share"),
    "XDG_STATE_HOME": (".local", "state"),
}


@dataclass(frozen=True)
class Isolation:
    home: Path
    config_dir: Path
    config_file: Path
    cache_dir: Path
    share_dir: Path
    # Network attempts blocked during this test; non-empty fails the test.
    blocked_network: list[str] = field(default_factory=list)


class NetworkBlockedError(OSError):
    """Raised for any network access attempted by a test."""


def _no_steam_root():
    return None


def has_display() -> bool:
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def _install_network_guard(monkeypatch, blocked: list[str]) -> None:
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex

    def _block(what: str):
        blocked.append(what)
        raise NetworkBlockedError(f"network access blocked in tests: {what}")

    def guarded_connect(self, address):
        if self.family == socket.AF_UNIX:
            return real_connect(self, address)
        _block(f"connect {address!r}")

    def guarded_connect_ex(self, address):
        if self.family == socket.AF_UNIX:
            return real_connect_ex(self, address)
        _block(f"connect_ex {address!r}")

    def guarded_getaddrinfo(host, *args, **kwargs):
        _block(f"getaddrinfo {host!r}")

    def guarded_create_connection(address, *args, **kwargs):
        _block(f"create_connection {address!r}")

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", guarded_getaddrinfo)
    monkeypatch.setattr(socket, "create_connection", guarded_create_connection)


def _install_display_guard(monkeypatch) -> None:
    real_init = tkinter.Tk.__init__

    def guarded_init(self, *args, **kwargs):
        if not has_display():
            pytest.skip("no DISPLAY or WAYLAND_DISPLAY; GUI test needs a (virtual) display")
        real_init(self, *args, **kwargs)

    monkeypatch.setattr(tkinter.Tk, "__init__", guarded_init)


def register_markers(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        f"{STEAM_ROOT_LOOKUP_MARKER}: run the real SteamScanner.get_steam_root "
        "(it still only searches the fake home)",
    )


@pytest.fixture(autouse=True)
def furokuya_isolation(request, tmp_path_factory, monkeypatch) -> Iterator[Isolation]:
    home = tmp_path_factory.mktemp("furokuya-home")
    config_dir = home / ".config" / "furokuya"
    cache_dir = home / ".cache" / "furokuya"
    share_dir = home / ".local" / "share" / "furokuya"

    monkeypatch.setenv("HOME", str(home))
    for var, parts in _XDG_DIRS.items():
        monkeypatch.setenv(var, str(home.joinpath(*parts)))
    monkeypatch.setenv("FUROKUYA_SHARE_DIR", str(share_dir))
    # Tests that need it set their own; never inherit the installed tool dir.
    monkeypatch.delenv("FUROKUYA_TOOL_BIN", raising=False)

    import furokuya
    from furokuya import background, config_manager, install_lock, patch_execution
    from furokuya.cover_art_manager import CoverArtManager
    from furokuya.steam_scanner import SteamScanner
    from furokuya.vndb_scanner import VNDBScanner

    config_file = config_dir / "config.json"
    for module in (furokuya, config_manager):
        monkeypatch.setattr(module, "CONFIG_DIR", config_dir)
        monkeypatch.setattr(module, "CONFIG_FILE", config_file)
    monkeypatch.setattr(CoverArtManager, "CACHE_DIR", cache_dir / "covers")
    monkeypatch.setattr(VNDBScanner, "CACHE_FILE", cache_dir / "vndb_cache.json")
    monkeypatch.setattr(patch_execution, "PATCH_SOURCE_ROOT", cache_dir / "patch-sources")
    monkeypatch.setattr(install_lock, "LOCK_DIR", cache_dir / "locks")
    monkeypatch.setattr(background, "LOCK_FILE", cache_dir / "background.lock")

    if request.node.get_closest_marker(STEAM_ROOT_LOOKUP_MARKER) is None:
        monkeypatch.setattr(SteamScanner, "get_steam_root", staticmethod(_no_steam_root))

    from furokuya.controller_manager import GamepadControllerManager
    from furokuya.gui import outside_changes

    # The timer of an open window would apply what a test has queued. Tests of that call the function itself.
    monkeypatch.setattr(outside_changes, "WAITING_MS", 3_600_000)

    monkeypatch.setattr(GamepadControllerManager, "JOYSTICK_GLOB", str(home / "dev" / "input" / "js*"))

    blocked: list[str] = []
    _install_network_guard(monkeypatch, blocked)
    _install_display_guard(monkeypatch)

    isolation = Isolation(
        home=home,
        config_dir=config_dir,
        config_file=config_file,
        cache_dir=cache_dir,
        share_dir=share_dir,
        blocked_network=blocked,
    )
    yield isolation

    if blocked:
        attempts = list(blocked)
        blocked.clear()
        pytest.fail(f"test attempted network access: {attempts}", pytrace=False)
