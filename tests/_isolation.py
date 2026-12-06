"""Suite-wide isolation from the machine running the tests.

Every test gets a fresh fake home outside the real one. The VNPM config,
caches, share dir, install locks, daemon socket and patch-source cache all
live inside it, and ``SteamScanner.get_steam_root`` finds no Steam install, so
grid writers and library scans never reach a real Steam root.

Tests that exercise the Steam root lookup itself opt in with
``@pytest.mark.steam_root_lookup``. The real lookup then runs, but it still
only searches the fake home.

Audit findings: A4-H1, A5-H1, A4-M2, A4-M3, A5-M5.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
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


def _no_steam_root():
    return None


def register_markers(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        f"{STEAM_ROOT_LOOKUP_MARKER}: run the real SteamScanner.get_steam_root "
        "(it still only searches the fake home)",
    )


@pytest.fixture(autouse=True)
def vnpm_isolation(request, tmp_path_factory, monkeypatch) -> Isolation:
    home = tmp_path_factory.mktemp("vnpm-home")
    config_dir = home / ".config" / "vnpatchmanager"
    cache_dir = home / ".cache" / "vnpatchmanager"
    share_dir = home / ".local" / "share" / "vnpm"

    monkeypatch.setenv("HOME", str(home))
    for var, parts in _XDG_DIRS.items():
        monkeypatch.setenv(var, str(home.joinpath(*parts)))
    monkeypatch.setenv("VNPM_SHARE_DIR", str(share_dir))
    # Tests that need it set their own; never inherit the installed tool dir.
    monkeypatch.delenv("VNPM_TOOL_BIN", raising=False)

    import vnpatchmanager
    from vnpatchmanager import config_manager, install_lock, ipc_service, patch_execution
    from vnpatchmanager.cover_art_manager import CoverArtManager
    from vnpatchmanager.steam_scanner import SteamScanner
    from vnpatchmanager.vndb_scanner import VNDBScanner

    config_file = config_dir / "config.json"
    for module in (vnpatchmanager, config_manager):
        monkeypatch.setattr(module, "CONFIG_DIR", config_dir)
        monkeypatch.setattr(module, "CONFIG_FILE", config_file)
    monkeypatch.setattr(CoverArtManager, "CACHE_DIR", cache_dir / "covers")
    monkeypatch.setattr(VNDBScanner, "CACHE_FILE", cache_dir / "vndb_cache.json")
    monkeypatch.setattr(patch_execution, "PATCH_SOURCE_ROOT", cache_dir / "patch-sources")
    monkeypatch.setattr(install_lock, "LOCK_DIR", cache_dir / "locks")
    monkeypatch.setattr(ipc_service, "DEFAULT_SOCKET_PATH", cache_dir / "vnpm.sock")

    if request.node.get_closest_marker(STEAM_ROOT_LOOKUP_MARKER) is None:
        monkeypatch.setattr(SteamScanner, "get_steam_root", staticmethod(_no_steam_root))

    return Isolation(
        home=home,
        config_dir=config_dir,
        config_file=config_file,
        cache_dir=cache_dir,
        share_dir=share_dir,
    )
