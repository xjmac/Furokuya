"""Steam file writes stay in scope: one Steam root, the active account's grid,
no automatic overwrite of custom art, grid art replaced in place without a
backup, bounded config backups, unique temp files."""

import io
import json
import os
import time
from pathlib import Path

import pytest
import vdf
from PIL import Image

from furokuya import steam_files, steam_paths
from furokuya.cover_art_manager import CoverArtManager
from furokuya.safe_write import atomic_write_bytes
from furokuya.shortcuts_vdf import write_shortcuts_vdf
from furokuya.steam_launch_options import (
    _atomic_write_text,
    apply_luna_launch_option,
    clear_luna_launch_options,
    find_steam_userdata_dirs,
)
from furokuya.vndb_scanner import VNDBScanner

APP_ID = "900001"
USER_A = "10001"
USER_B = "10002"


def _steam_id(account: str) -> str:
    return str(steam_paths.STEAM_ID64_BASE + int(account))


def _jpeg(color=(200, 30, 30), size=(64, 96)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG")
    return buf.getvalue()


def _write_loginusers(root: Path, users: dict) -> Path:
    """users: {account_id: {"MostRecent": "1", "Timestamp": "..."}}"""
    data = {"users": {_steam_id(acc): {"AccountName": f"user{acc}", **fields} for acc, fields in users.items()}}
    path = root / "config" / "loginusers.vdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(vdf.dumps(data, pretty=True), encoding="utf-8")
    return path


def _make_root(root: Path, accounts=(USER_A, USER_B)) -> Path:
    (root / "steamapps").mkdir(parents=True, exist_ok=True)
    for acc in accounts:
        (root / "userdata" / acc / "config").mkdir(parents=True, exist_ok=True)
    return root


def _grid(root: Path, account: str) -> Path:
    return root / "userdata" / account / "config" / "grid"


def _localconfig(app_options: str = "") -> str:
    return vdf.dumps(
        {
            "UserLocalConfigStore": {
                "Software": {"Valve": {"Steam": {"apps": {APP_ID: {"LaunchOptions": app_options}}}}}
            }
        },
        pretty=True,
    )


# ------------------------------------------------------------------ active account


def test_active_account_is_the_most_recent_login(tmp_path):
    root = _make_root(tmp_path / "Steam")
    _write_loginusers(root, {USER_A: {"MostRecent": "0", "Timestamp": "1700000500"},
                             USER_B: {"MostRecent": "1", "Timestamp": "1700000100"}})
    assert steam_paths.active_account_id(root) == USER_B
    assert steam_paths.active_userdata_dir(root) == root / "userdata" / USER_B


def test_active_account_falls_back_to_newest_timestamp_and_refuses_a_tie(tmp_path):
    root = _make_root(tmp_path / "Steam")
    _write_loginusers(root, {USER_A: {"Timestamp": "1700000500"}, USER_B: {"Timestamp": "1700000100"}})
    assert steam_paths.active_account_id(root) == USER_A
    _write_loginusers(root, {USER_A: {"Timestamp": "1700000500"}, USER_B: {"Timestamp": "1700000500"}})
    assert steam_paths.active_account_id(root) is None


def test_without_loginusers_only_a_single_profile_counts_as_active(tmp_path):
    single = _make_root(tmp_path / "One", accounts=(USER_A,))
    assert steam_paths.active_account_id(single) == USER_A
    several = _make_root(tmp_path / "Two")
    assert steam_paths.active_account_id(several) is None


# ------------------------------------------------------------------ grid art


@pytest.fixture
def two_account_root(tmp_path):
    root = _make_root(tmp_path / "Steam")
    _write_loginusers(root, {USER_A: {"MostRecent": "1", "Timestamp": "1700000500"},
                             USER_B: {"MostRecent": "0", "Timestamp": "1700000100"}})
    return root


def test_custom_artwork_goes_only_to_the_active_account(tmp_path, two_account_root):
    mgr = CoverArtManager(cache_dir=tmp_path / "covers")
    image = tmp_path / "art.jpg"
    image.write_bytes(_jpeg())

    assert mgr.set_custom_artwork(APP_ID, image, steam_root=two_account_root) is True

    grid_a = _grid(two_account_root, USER_A)
    assert sorted(p.name for p in grid_a.iterdir()) == sorted(
        [f"{APP_ID}.jpg", f"{APP_ID}p.jpg", f"{APP_ID}_hero.jpg", f"{APP_ID}_icon.jpg"]
    )
    assert not _grid(two_account_root, USER_B).exists()


def test_specific_asset_goes_only_to_the_active_account(tmp_path, two_account_root):
    mgr = CoverArtManager(cache_dir=tmp_path / "covers")
    assert mgr.set_specific_grid_asset(APP_ID, "hero", _jpeg(), steam_root=two_account_root) is True
    assert (_grid(two_account_root, USER_A) / f"{APP_ID}_hero.jpg").is_file()
    assert not _grid(two_account_root, USER_B).exists()


def test_no_grid_write_when_the_active_account_is_unknown(tmp_path):
    root = _make_root(tmp_path / "Steam")  # two profiles, no loginusers.vdf
    mgr = CoverArtManager(cache_dir=tmp_path / "covers")
    image = tmp_path / "art.jpg"
    image.write_bytes(_jpeg())
    assert mgr.set_custom_artwork(APP_ID, image, steam_root=root) is False
    assert mgr.set_specific_grid_asset(APP_ID, "capsule", _jpeg(), steam_root=root) is False
    assert not _grid(root, USER_A).exists()
    assert not _grid(root, USER_B).exists()
    assert (tmp_path / "covers" / f"{APP_ID}.jpg").is_file()


def test_automatic_artwork_fills_empty_slots_only(tmp_path, two_account_root):
    grid = _grid(two_account_root, USER_A)
    grid.mkdir(parents=True)
    custom_portrait = grid / f"{APP_ID}p.png"
    custom_wide = grid / f"{APP_ID}.jpg"
    custom_portrait.write_bytes(b"user portrait")
    custom_wide.write_bytes(b"user landscape")
    mgr = CoverArtManager(cache_dir=tmp_path / "covers")
    image = tmp_path / "art.jpg"
    image.write_bytes(_jpeg())

    assert mgr.set_custom_artwork(APP_ID, image, steam_root=two_account_root) is True

    assert custom_portrait.read_bytes() == b"user portrait"
    assert custom_wide.read_bytes() == b"user landscape"
    assert not (grid / f"{APP_ID}p.jpg").exists()
    assert (grid / f"{APP_ID}_hero.jpg").is_file()
    assert (grid / f"{APP_ID}_icon.jpg").is_file()


def test_manual_pick_replaces_the_slot_in_place_without_backup(tmp_path, two_account_root, furokuya_isolation):
    grid = _grid(two_account_root, USER_A)
    grid.mkdir(parents=True)
    (grid / f"{APP_ID}p.png").write_bytes(b"old animated portrait")
    (grid / f"{APP_ID}p.jpg").write_bytes(b"old portrait")
    # A backup folder left by an older Furokuya is not touched.
    old_backups = furokuya_isolation.share_dir / "grid-backups" / USER_A
    old_backups.mkdir(parents=True)
    (old_backups / f"{APP_ID}p.jpg.furokuya-20250101-000000-000000.bak").write_bytes(b"older portrait")
    mgr = CoverArtManager(cache_dir=tmp_path / "covers")

    assert mgr.set_specific_grid_asset(APP_ID, "capsule", _jpeg(), steam_root=two_account_root) is True

    assert sorted(p.name for p in grid.iterdir()) == [f"{APP_ID}p.jpg"]
    assert (grid / f"{APP_ID}p.jpg").read_bytes()[:2] == b"\xff\xd8"  # the new JPEG
    assert (grid / f"{APP_ID}p.jpg").read_bytes() != b"old portrait"
    assert [p.name for p in old_backups.iterdir()] == [f"{APP_ID}p.jpg.furokuya-20250101-000000-000000.bak"]
    assert not list(furokuya_isolation.share_dir.rglob(f"{APP_ID}p.png*"))

    image = tmp_path / "art.jpg"
    image.write_bytes(_jpeg())
    assert mgr.set_custom_artwork(APP_ID, image, steam_root=two_account_root, replace=True) is True
    assert sorted(p.name for p in grid.iterdir()) == sorted(
        [f"{APP_ID}.jpg", f"{APP_ID}p.jpg", f"{APP_ID}_hero.jpg", f"{APP_ID}_icon.jpg"]
    )
    assert len(list(old_backups.iterdir())) == 1
    assert not list(grid.glob("*.bak"))
    assert not list(grid.glob("*.furokuya-partial"))


def test_non_numeric_app_id_is_refused(tmp_path, two_account_root):
    grid = _grid(two_account_root, USER_A)
    grid.mkdir(parents=True)
    keep = grid / "900001p.jpg"
    keep.write_bytes(b"keep me")
    mgr = CoverArtManager(cache_dir=tmp_path / "covers")
    image = tmp_path / "art.jpg"
    image.write_bytes(_jpeg())

    assert mgr.set_specific_grid_asset("*", "capsule", _jpeg(), steam_root=two_account_root) is False
    assert mgr.set_custom_artwork("../900001", image, steam_root=two_account_root) is False
    assert keep.read_bytes() == b"keep me"
    assert [p.name for p in grid.iterdir()] == ["900001p.jpg"]


# ------------------------------------------------------------------ one Steam root


def test_live_native_root_beats_a_leftover_flatpak_tree(tmp_path):
    home = tmp_path / "home"
    native = _make_root(home / ".local" / "share" / "Steam", accounts=(USER_A,))
    flatpak = _make_root(home / ".var" / "app" / "com.valvesoftware.Steam" / ".local" / "share" / "Steam",
                         accounts=(USER_B,))
    old = _write_loginusers(flatpak, {USER_B: {"MostRecent": "1"}})
    new = _write_loginusers(native, {USER_A: {"MostRecent": "1"}})
    os.utime(old, (time.time() - 3600, time.time() - 3600))
    os.utime(new, None)
    assert steam_paths.resolve_steam_root(home) == native

    os.utime(old, (time.time() + 60, time.time() + 60))
    assert steam_paths.resolve_steam_root(home) == flatpak


def test_symlinked_root_is_counted_once(tmp_path):
    home = tmp_path / "home"
    native = _make_root(home / ".local" / "share" / "Steam", accounts=(USER_A,))
    (home / ".steam").mkdir(parents=True)
    (home / ".steam" / "steam").symlink_to(native)
    assert steam_paths.steam_roots(home) == [native]
    assert steam_paths.userdata_dirs(home=home, all_roots=True) == [native / "userdata" / USER_A]


def test_launch_option_edits_only_the_resolved_root_and_clear_covers_every_root(furokuya_isolation, tmp_path):
    home = furokuya_isolation.home
    native = _make_root(home / ".local" / "share" / "Steam", accounts=(USER_A,))
    flatpak = _make_root(home / ".var" / "app" / "com.valvesoftware.Steam" / ".local" / "share" / "Steam",
                         accounts=(USER_A,))
    stale = _write_loginusers(flatpak, {USER_A: {"MostRecent": "1"}})
    os.utime(stale, (time.time() - 3600, time.time() - 3600))
    _write_loginusers(native, {USER_A: {"MostRecent": "1"}})
    live_cfg = native / "userdata" / USER_A / "config" / "localconfig.vdf"
    stale_cfg = flatpak / "userdata" / USER_A / "config" / "localconfig.vdf"
    live_cfg.write_text(_localconfig(), encoding="utf-8")
    wrapper = tmp_path / "luna-launch"
    stale_cfg.write_text(_localconfig(f'"{wrapper}" %command%'), encoding="utf-8")
    stale_before = stale_cfg.read_bytes()

    assert find_steam_userdata_dirs() == [native / "userdata" / USER_A]
    result = apply_luna_launch_option(APP_ID, True, wrapper_path=wrapper)
    assert result["success"] is True
    assert str(wrapper) in live_cfg.read_text(encoding="utf-8")
    assert stale_cfg.read_bytes() == stale_before

    cleared = clear_luna_launch_options(wrapper_path=wrapper)
    assert cleared["success"] is True
    assert str(wrapper) not in live_cfg.read_text(encoding="utf-8")
    assert str(wrapper) not in stale_cfg.read_text(encoding="utf-8")


def test_installer_script_uses_the_same_resolver(furokuya_isolation):
    from scripts.add_to_steam import find_steam_userdata_dirs as script_dirs

    home = furokuya_isolation.home
    native = _make_root(home / ".local" / "share" / "Steam", accounts=(USER_A,))
    flatpak = _make_root(home / ".var" / "app" / "com.valvesoftware.Steam" / ".local" / "share" / "Steam",
                         accounts=(USER_B,))
    assert script_dirs() == [native / "userdata" / USER_A]
    assert script_dirs(all_roots=True) == [native / "userdata" / USER_A, flatpak / "userdata" / USER_B]


# ------------------------------------------------------------------ bounded backups


def test_steam_file_backups_are_bounded(tmp_path, monkeypatch):
    profile = tmp_path / "userdata" / USER_A
    cfg = profile / "config" / "localconfig.vdf"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(_localconfig(), encoding="utf-8")
    wrapper = tmp_path / "luna-launch"
    keep = 5  # steam_files.BACKUP_KEEP
    for index in range(keep + 3):
        result = apply_luna_launch_option(APP_ID, index % 2 == 0, wrapper_path=wrapper, userdata_dirs=[profile])
        assert result["success"] is True
    assert steam_files.BACKUP_KEEP == keep
    assert len(list(cfg.parent.glob("localconfig.vdf.furokuya-*.bak"))) == keep

    monkeypatch.setattr(steam_files, "BACKUP_KEEP", 2)
    for index in range(3):
        result = apply_luna_launch_option(APP_ID, index % 2 == 0, wrapper_path=wrapper, userdata_dirs=[profile])
        assert result["success"] is True
    assert len(list(cfg.parent.glob("localconfig.vdf.furokuya-*.bak"))) == 2


# ------------------------------------------------------------------ unique temp files


def test_localconfig_write_does_not_use_another_writers_temp_file_and_keeps_mode(tmp_path):
    cfg = tmp_path / "localconfig.vdf"
    cfg.write_text("old", encoding="utf-8")
    cfg.chmod(0o600)
    other = tmp_path / "localconfig.vdf.furokuya-partial"
    other.write_text("another writer", encoding="utf-8")

    _atomic_write_text(cfg, "new")

    assert cfg.read_text(encoding="utf-8") == "new"
    assert cfg.stat().st_mode & 0o777 == 0o600
    assert other.read_text(encoding="utf-8") == "another writer"


def test_shortcuts_write_does_not_use_another_writers_temp_file_and_keeps_mode(tmp_path):
    path = tmp_path / "shortcuts.vdf"
    path.write_bytes(vdf.binary_dumps({"shortcuts": {}}))
    path.chmod(0o600)
    other = tmp_path / "shortcuts.vdf.furokuya-partial"
    other.write_bytes(b"another writer")

    write_shortcuts_vdf(path, {"shortcuts": {"0": {"AppName": "Sample VN", "Exe": '"/home/user/vn/game.exe"'}}})

    assert vdf.binary_loads(path.read_bytes())["shortcuts"]["0"]["AppName"] == "Sample VN"
    assert path.stat().st_mode & 0o777 == 0o600
    assert other.read_bytes() == b"another writer"


def test_codec_registry_write_does_not_use_a_fixed_temp_name(tmp_path, monkeypatch):
    from furokuya.codec_fixer import CodecFixer
    from furokuya.steam_scanner import SteamScanner

    steam_root = tmp_path / "Steam"
    prefix = steam_root / "steamapps" / "compatdata" / APP_ID / "pfx"
    prefix.mkdir(parents=True)
    user_reg = prefix / "user.reg"
    user_reg.write_text("WINE REGISTRY Version 2\n", encoding="utf-8")
    other = prefix / "user.reg.tmp"
    other.write_text("another writer", encoding="utf-8")
    monkeypatch.setattr(SteamScanner, "get_steam_root", staticmethod(lambda: steam_root))

    ok, _message = CodecFixer.apply_video_fixes(APP_ID)

    assert ok is True
    assert '"mfplay"' in user_reg.read_text(encoding="utf-8")
    assert other.read_text(encoding="utf-8") == "another writer"


def test_atomic_write_failure_leaves_original_and_no_temp(tmp_path, monkeypatch):
    target = tmp_path / "file.bin"
    target.write_bytes(b"original")

    def boom(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        atomic_write_bytes(target, b"new")
    assert target.read_bytes() == b"original"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["file.bin"]


# ------------------------------------------------------------------ VNDB cache


def test_vndb_cache_that_is_not_an_object_loads_as_empty(tmp_path):
    cache_file = tmp_path / "vndb_cache.json"
    cache_file.write_text(json.dumps(["not", "a", "dict"]), encoding="utf-8")
    scanner = VNDBScanner(cache_file=cache_file)
    assert scanner.cache == {"_schema_version": VNDBScanner.SCHEMA_VERSION}


def test_two_vndb_scanners_keep_each_others_entries(tmp_path):
    cache_file = tmp_path / "vndb_cache.json"
    first = VNDBScanner(cache_file=cache_file)
    second = VNDBScanner(cache_file=cache_file)
    first.cache["900001"] = {"is_vn": True, "vn_id": "v90001", "cached_at": time.time()}
    first._save_cache()
    second.cache["900002"] = {"is_vn": False, "cached_at": time.time()}
    second._save_cache()

    saved = json.loads(cache_file.read_text(encoding="utf-8"))
    assert saved["900001"]["vn_id"] == "v90001"
    assert saved["900002"]["is_vn"] is False


def test_vndb_cache_write_does_not_use_a_fixed_temp_name(tmp_path):
    cache_file = tmp_path / "vndb_cache.json"
    other = tmp_path / "vndb_cache.tmp"
    other.write_text("another writer", encoding="utf-8")
    scanner = VNDBScanner(cache_file=cache_file)
    scanner.cache["900001"] = {"is_vn": True, "cached_at": time.time()}
    scanner._save_cache()
    assert other.read_text(encoding="utf-8") == "another writer"
    assert json.loads(cache_file.read_text(encoding="utf-8"))["900001"]["is_vn"] is True
