"""A file that is a symlink stays one: the file it leads to is replaced, never the link."""

import json
import os
from pathlib import Path

import pytest
import vdf

from vnpatchmanager import safe_write, steam_guard
from vnpatchmanager.config_manager import ConfigManager
from vnpatchmanager.cover_art_manager import CoverArtManager
from vnpatchmanager.safe_write import atomic_write_bytes
from vnpatchmanager.steam_launch_options import apply_luna_launch_option

APP = "900001"


def _link(path: Path, target) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(target)
    return path


def test_a_write_goes_through_the_link_with_the_temp_file_beside_the_target(tmp_path, monkeypatch):
    real = tmp_path / "disk" / "real.vdf"
    real.parent.mkdir()
    real.write_bytes(b"old")
    real.chmod(0o640)
    middle = _link(tmp_path / "links" / "middle", os.path.relpath(real, tmp_path / "links"))
    link = _link(tmp_path / "steam" / "localconfig.vdf", middle)
    renames = []
    replace = os.replace
    monkeypatch.setattr(os, "replace", lambda src, dst: (renames.append(Path(src).parent), replace(src, dst)))

    atomic_write_bytes(link, b"new")

    assert link.is_symlink() and middle.is_symlink()
    assert real.read_bytes() == b"new" and real.stat().st_mode & 0o777 == 0o640
    assert renames == [real.parent]
    assert [p.name for p in link.parent.iterdir()] == ["localconfig.vdf"]


def test_a_dangling_link_creates_its_target_only_in_an_existing_folder(tmp_path):
    (tmp_path / "disk").mkdir()
    link = _link(tmp_path / "a", tmp_path / "disk" / "new.json")
    atomic_write_bytes(link, b"new")
    assert link.is_symlink() and (tmp_path / "disk" / "new.json").read_bytes() == b"new"

    unmounted = _link(tmp_path / "b", tmp_path / "drive" / "new.json")
    with pytest.raises(FileNotFoundError):
        atomic_write_bytes(unmounted, b"new")
    assert unmounted.is_symlink() and not (tmp_path / "drive").exists()


def test_a_link_loop_is_refused_and_left_alone(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    first.symlink_to(second)
    second.symlink_to(first)
    with pytest.raises(OSError):
        safe_write.write_target(first)
    with pytest.raises(OSError):
        atomic_write_bytes(first, b"new")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["first", "second"]
    assert first.is_symlink() and second.is_symlink()


def test_a_linked_localconfig_stays_linked(tmp_path, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    user = tmp_path / "userdata" / "10001"
    real = tmp_path / "disk" / "localconfig.vdf"
    real.parent.mkdir()
    apps = {APP: {"LaunchOptions": "-a"}}
    real.write_text(vdf.dumps({"UserLocalConfigStore": {"Software": {"Valve": {"Steam": {"apps": apps}}}}}), encoding="utf-8")
    link = _link(user / "config" / "localconfig.vdf", real)
    wrapper = tmp_path / "luna-launch"
    assert apply_luna_launch_option(APP, True, wrapper_path=wrapper, userdata_dirs=[user])["success"] is True
    assert link.is_symlink() and str(wrapper) in real.read_text(encoding="utf-8")


def test_a_linked_config_stays_linked_also_after_a_damaged_one_is_moved_aside(temp_config_dir, tmp_path):
    cfg_dir, cfg_file = temp_config_dir
    real = tmp_path / "dotfiles" / "vnpm.json"
    real.parent.mkdir()
    real.write_text('{"mode": "local", "local_path": "/home/user/patches"}', encoding="utf-8")
    _link(cfg_file, real)

    assert ConfigManager().save_config() is True
    assert cfg_file.is_symlink() and real.stat().st_mode & 0o777 == 0o600

    real.write_text('{"mode": ', encoding="utf-8")
    config = ConfigManager()
    assert config.config["local_path"] == "/home/user/patches"  # from config.json.bak
    assert cfg_file.is_symlink()
    assert json.loads(real.read_text(encoding="utf-8"))["local_path"] == "/home/user/patches"
    damaged = [p for p in real.parent.iterdir() if ".corrupt-" in p.name]
    assert [p.read_text(encoding="utf-8") for p in damaged] == ['{"mode": ']
    assert str(damaged[0]) in config.load_warning


def test_new_grid_art_replaces_a_link_and_not_the_picture_it_leads_to(tmp_path):
    picture = tmp_path / "pictures" / "mine.jpg"
    picture.parent.mkdir()
    picture.write_bytes(b"my own picture")
    grid = tmp_path / "grid"
    target = _link(grid / f"{APP}p.jpg", picture)
    assert CoverArtManager(cache_dir=tmp_path / "covers")._replace_slot(grid, APP, "capsule", target, b"new", True)
    assert picture.read_bytes() == b"my own picture"
    assert not target.is_symlink() and target.read_bytes() == b"new"
