"""A damaged backup of the settings is set aside, and a scan keeps to one copy of them."""

from unittest.mock import patch

from furokuya.config_manager import ConfigManager
from furokuya.patch_repository import PatchRepository


# ------------------------------------------------------------- config readers


def test_damaged_backup_is_moved_aside_with_the_damaged_config(temp_config_dir):
    cfg_dir, cfg_file = temp_config_dir
    cfg_dir.mkdir(parents=True)
    cfg_file.write_text('{"mode": "sm', encoding="utf-8")
    bak = cfg_dir / "config.json.bak"
    bak.write_text("not json at all", encoding="utf-8")

    cm = ConfigManager()

    assert not bak.exists()
    moved = [p for p in cfg_dir.iterdir() if p.name.startswith("config.json.bak.corrupt-")]
    assert len(moved) == 1
    assert moved[0].read_text(encoding="utf-8") == "not json at all"
    assert cm.load_warning and moved[0].name in cm.load_warning


def test_config_snapshot_is_an_independent_copy(temp_config_dir):
    cm = ConfigManager()
    cm.config["smb_server"] = "nas.example"
    snap = cm.snapshot()
    cm.config["smb_server"] = "other.example"
    assert snap["smb_server"] == "nas.example"


def test_scan_uses_one_settings_copy_even_if_settings_change_midway(temp_config_dir):
    cm = ConfigManager()
    cm.config.update({"mode": "local", "local_path": "/home/user/first"})
    repo = PatchRepository(cm)
    seen = []

    def fake_scan():
        seen.append(repo._current_config()["local_path"])
        cm.update_and_save({"local_path": "/home/user/second"})
        seen.append(repo._current_config()["local_path"])

    with patch.object(repo, "_scan_local", side_effect=fake_scan):
        repo.refresh_patches()
    assert seen == ["/home/user/first", "/home/user/first"]
