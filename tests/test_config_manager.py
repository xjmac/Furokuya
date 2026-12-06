import json
from unittest.mock import patch
from vnpatchmanager import ConfigManager


def test_default_config(temp_config_dir):
    cfg_dir, cfg_file = temp_config_dir
    cm = ConfigManager()
    assert cm.config["mode"] == "local"
    assert "local_path" in cm.config
    assert "smb_server" in cm.config
    assert cm.config["smb_username"] == ""
    assert cm.config["smb_password"] == ""


def test_load_existing_config(temp_config_dir):
    cfg_dir, cfg_file = temp_config_dir
    cfg_dir.mkdir(parents=True, exist_ok=True)
    custom_data = {
        "mode": "smb",
        "smb_server": "10.0.0.50",
        "smb_share": "Games",
        "smb_path": "VN/Patches",
        "smb_username": "user",
        "smb_password": "secretpassword"
    }
    with open(cfg_file, "w") as f:
        json.dump(custom_data, f)

    cm = ConfigManager()
    assert cm.config["mode"] == "smb"
    assert cm.config["smb_server"] == "10.0.0.50"
    assert cm.config["smb_share"] == "Games"
    assert cm.config["smb_username"] == "user"
    assert cm.config["smb_password"] == "secretpassword"
    # Ensure default fields not in custom_data are preserved
    assert "local_path" in cm.config


def test_load_corrupted_config(temp_config_dir, caplog):
    cfg_dir, cfg_file = temp_config_dir
    cfg_dir.mkdir(parents=True, exist_ok=True)
    cfg_file.write_text("{invalid json content")

    cm = ConfigManager()
    # Should not crash, keeps defaults
    assert cm.config["mode"] == "local"
    assert "Failed to load config" in caplog.text
    # The damaged file is moved aside, not left to be overwritten.
    assert [p.read_text() for p in cfg_dir.glob("config.json.corrupt-*")] == ["{invalid json content"]


def test_save_config(temp_config_dir):
    cfg_dir, cfg_file = temp_config_dir
    cm = ConfigManager()
    cm.config["mode"] = "smb"
    cm.config["smb_server"] = "192.168.1.200"
    assert cm.save_config() is True

    assert cfg_file.exists()
    assert (cfg_file.stat().st_mode & 0o777) == 0o600
    with open(cfg_file, "r", encoding="utf-8") as f:
        saved = json.load(f)
    assert saved["mode"] == "smb"
    assert saved["smb_server"] == "192.168.1.200"
    # Each successful save also refreshes the last-good backup.
    backup = cfg_dir / "config.json.bak"
    assert backup.read_text(encoding="utf-8") == cfg_file.read_text(encoding="utf-8")
    assert (backup.stat().st_mode & 0o777) == 0o600
    assert list(cfg_dir.glob("*.vnpm-partial")) == []


def test_torn_config_save_leaves_the_previous_json(temp_config_dir):
    cfg_dir, cfg_file = temp_config_dir
    cfg_dir.mkdir(parents=True, exist_ok=True)
    original = '{"mode": "local", "local_path": "keep"}\n'
    cfg_file.write_text(original)
    cm = ConfigManager()
    cm.config["mode"] = "smb"
    cm.config["local_path"] = "changed"
    with patch("vnpatchmanager.config_manager.os.replace", side_effect=OSError("crash")):
        assert cm.save_config() is False
    assert cfg_file.read_text() == original
    assert list(cfg_dir.glob("*.vnpm-partial")) == []


def test_config_save_write_failure_leaves_the_previous_json(temp_config_dir):
    cfg_dir, cfg_file = temp_config_dir
    cfg_dir.mkdir(parents=True, exist_ok=True)
    original = '{"mode": "local", "local_path": "keep"}\n'
    cfg_file.write_text(original)
    cm = ConfigManager()
    cm.config["local_path"] = "changed"
    with patch("vnpatchmanager.config_manager.os.fsync", side_effect=OSError("disk full")):
        assert cm.save_config() is False
    assert cfg_file.read_text() == original
    assert list(cfg_dir.glob("*.vnpm-partial")) == []


def test_save_config_exception_handling(temp_config_dir, caplog):
    cfg_dir, cfg_file = temp_config_dir
    cfg_dir.mkdir(parents=True, exist_ok=True)
    original = '{"mode": "local", "local_path": "keep"}'
    cfg_file.write_text(original)
    cm = ConfigManager()
    cm.config["mode"] = "smb"
    with patch("os.open", side_effect=PermissionError("Mock Permission Denied")):
        assert cm.save_config() is False
    assert "Failed to save config" in caplog.text
    assert cfg_file.read_text() == original
