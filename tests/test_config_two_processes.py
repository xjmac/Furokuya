"""Two windows, or a window and the daemon, save to one settings file. Each ``ConfigManager`` stands for one process."""

import fcntl
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from vnpatchmanager import VNPatchManagerApp, config_manager
from vnpatchmanager.config_manager import ConfigManager
from tests.test_config_save_safety import _settings_host


@pytest.fixture
def cfg_file(temp_config_dir):
    folder, path = temp_config_dir
    folder.mkdir(parents=True)
    path.write_text(json.dumps({"mode": "local", "local_path": "/home/user/patches", "luna": {"installed": True}}))
    return path


@pytest.fixture
def two(cfg_file):
    return ConfigManager(), ConfigManager()


def _saved(cfg_file):
    return json.loads(cfg_file.read_text())


# ------------------------------------------------------------ a save changes only what was changed here


def test_a_save_keeps_what_the_other_process_changed(cfg_file, two):
    window, daemon = two
    assert window.update_and_save({"smb_server": "nas.example", "local_path": "/home/user/new"})
    assert daemon.remember_patch_choice("Sample.zip", {"app_id": "900001", "asked": ["900001"]})
    daemon.config["steamgriddb_nsfw"] = False  # changed directly, and then saved
    assert daemon.save_config()
    saved = _saved(cfg_file)
    assert (saved["smb_server"], saved["local_path"], saved["steamgriddb_nsfw"]) == ("nas.example", "/home/user/new", False)
    assert saved["patch_choices"]["Sample.zip"]["app_id"] == "900001"
    assert daemon.config["smb_server"] == "nas.example"  # and it knows now
    assert json.loads(cfg_file.with_name("config.json.bak").read_text()) == saved


@pytest.mark.parametrize("remove", ["directly", "by name"])
def test_a_removed_key_is_removed_and_stays_so(cfg_file, two, remove):
    window, daemon = two
    if remove == "directly":
        del window.config["luna"]
        assert window.save_config()
    else:
        assert window.update_and_save({}, remove=("luna",))
    assert "luna" not in _saved(cfg_file)
    assert daemon.update_and_save({"smb_share": "Games"})
    assert "luna" not in _saved(cfg_file) and "luna" not in daemon.config


def test_an_explicit_change_counts_also_when_it_looks_like_none(cfg_file, two):
    """This process still has the old value, and is told to save it. The other one has saved another meanwhile."""
    window, daemon = two
    assert daemon.update_and_save({"local_path": "/home/user/other", "extra": 1})
    assert window.update_and_save({"local_path": "/home/user/patches"}, remove=("extra",))
    assert _saved(cfg_file)["local_path"] == "/home/user/patches" and "extra" not in _saved(cfg_file)


def test_changes_inside_one_setting_are_joined(cfg_file, two):
    window, daemon = two
    window.config["luna"]["version"] = "v2"
    daemon.config["luna"]["notes"] = {"a": 1}
    del daemon.config["luna"]["installed"]
    assert window.save_config() and daemon.save_config()
    assert _saved(cfg_file)["luna"] == {"version": "v2", "notes": {"a": 1}} == daemon.config["luna"]


def test_a_save_that_failed_is_made_up_for_by_the_next(cfg_file, two):
    window, daemon = two
    with patch("vnpatchmanager.config_manager.os.replace", side_effect=OSError("disk full")), \
         patch("vnpatchmanager.safe_write.os.replace", side_effect=OSError("disk full")):
        assert window.update_and_save({"smb_server": "nas.example"}, remove=("luna",)) is False
    assert daemon.update_and_save({"smb_share": "Games"})
    assert window.save_config()
    saved = _saved(cfg_file)
    assert (saved["smb_server"], saved["smb_share"]) == ("nas.example", "Games") and "luna" not in saved


def test_a_file_that_is_gone_or_damaged_is_written_as_a_whole(cfg_file, two):
    window, daemon = two
    cfg_file.unlink()
    assert window.update_and_save({"smb_share": "Games"})
    assert _saved(cfg_file)["local_path"] == "/home/user/patches"
    cfg_file.write_text("{broken")
    assert daemon.update_and_save({"smb_share": "Other"})
    assert _saved(cfg_file)["local_path"] == "/home/user/patches" and _saved(cfg_file)["smb_share"] == "Other"


def test_a_file_that_cannot_be_read_is_not_written_over_unless_the_user_says_so(cfg_file, two, monkeypatch):
    window, daemon = two
    daemon.update_and_save({"smb_share": "Games"})
    before = cfg_file.read_bytes()

    def refused(_path):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(config_manager, "_read_config_object", refused)
    assert window.update_and_save({"smb_server": "nas.example"}) is False
    assert cfg_file.read_bytes() == before and "could not read" in window.load_warning
    assert window.save_config(user_confirmed=True) is True


def test_a_change_during_the_save_is_kept_for_the_next(cfg_file, two, monkeypatch):
    window, daemon = two
    daemon.update_and_save({"local_path": "from the daemon", "smb_share": "from the daemon"})
    write = config_manager._atomic_write_text

    def and_change(path, text):
        window.config["local_path"] = "from a thread"
        write(path, text)

    with monkeypatch.context() as patched:
        patched.setattr(config_manager, "_atomic_write_text", and_change)
        assert window.save_config()
    assert window.config["local_path"] == "from a thread" and window.config["smb_share"] == "from the daemon"
    assert window.save_config()
    assert _saved(cfg_file)["local_path"] == "from a thread"


# ------------------------------------------------------------ the lock


def test_two_saves_at_the_same_time_lose_nothing(cfg_file):
    managers = [ConfigManager() for _ in range(6)]
    start = threading.Barrier(len(managers))

    def save(number):
        start.wait(5)
        for turn in range(5):
            assert managers[number].update_and_save({f"key{number}": turn})

    threads = [threading.Thread(target=save, args=(number,)) for number in range(len(managers))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    assert {f"key{number}": _saved(cfg_file).get(f"key{number}") for number in range(6)} == {f"key{n}": 4 for n in range(6)}


def test_a_real_second_process_is_waited_for(cfg_file):
    """It holds the lock, changes the file, and lets go."""
    window = ConfigManager()
    code = (
        "import fcntl, json, os, sys, time\n"
        "path = sys.argv[1]\n"
        "fd = os.open(os.path.dirname(path), os.O_RDONLY)\n"
        "fcntl.flock(fd, fcntl.LOCK_EX)\n"
        "print('locked', flush=True)\n"
        "time.sleep(0.3)\n"
        "data = {**json.load(open(path)), 'smb_share': 'Games'}\n"
        "open(path, 'w').write(json.dumps(data))\n"
    )
    other = subprocess.Popen([sys.executable, "-c", code, str(cfg_file)], stdout=subprocess.PIPE, text=True)
    assert other.stdout.readline() == "locked\n"
    assert window.update_and_save({"smb_server": "nas.example"})
    assert other.wait(5) == 0
    other.stdout.close()
    assert (_saved(cfg_file)["smb_share"], _saved(cfg_file)["smb_server"]) == ("Games", "nas.example")


@pytest.mark.parametrize("damaged", [False, True])
def test_a_process_that_hangs_with_the_lock_does_not_stop_the_user(cfg_file, monkeypatch, damaged):
    window = ConfigManager()
    monkeypatch.setattr(config_manager, "_LOCK_SECONDS", 0.1)
    fd = os.open(cfg_file.parent, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if damaged:
            cfg_file.write_text("{broken")
            window.load_config()
        started = time.monotonic()
        assert window.update_and_save({"smb_server": "nas.example"})
        assert time.monotonic() - started < 2
    finally:
        os.close(fd)
    assert _saved(cfg_file)["smb_server"] == "nas.example"
    assert _saved(cfg_file)["local_path"] == "/home/user/patches"


def test_putting_settings_back_does_not_wait_for_its_own_lock(cfg_file, caplog):
    ConfigManager().save_config()
    cfg_file.write_text("{broken")
    assert "backup" in ConfigManager().load_warning
    assert "kept the settings locked" not in caplog.text


# ------------------------------------------------------------ reading the file again


def test_a_reload_drops_what_another_process_removed(cfg_file, two):
    window, daemon = two
    held = daemon.config
    window.update_and_save({"smb_server": "nas.example"}, remove=("luna",))
    daemon.load_config()
    assert daemon.config is held and "luna" not in held and held["smb_server"] == "nas.example"
    cfg_file.write_text(json.dumps({"mode": "smb"}))
    daemon.load_config()
    assert held["mode"] == "smb" and held["smb_server"] == "" and held["steamgriddb_nsfw"] is True


def test_a_reload_keeps_an_answer_that_could_not_be_saved(cfg_file, two):
    _window, daemon = two
    with patch("vnpatchmanager.safe_write.os.replace", side_effect=OSError("disk full")):
        assert daemon.remember_patch_choice("Sample.zip", {"app_id": "900001", "asked": []}) is False
    daemon.load_config()
    assert daemon.config["patch_choices"]["Sample.zip"]["app_id"] == "900001"
    assert daemon.patch_choices()["Sample.zip"]["app_id"] == "900001"


@pytest.mark.parametrize("linked", [False, True])
def test_a_settings_file_that_others_can_read_is_made_private(cfg_file, tmp_path, linked):
    real = cfg_file
    if linked:
        real = tmp_path / "elsewhere.json"
        cfg_file.rename(real)
        cfg_file.symlink_to(real)
    backup = cfg_file.with_name("config.json.bak")
    backup.write_text("{}")
    for path in (real, backup):
        path.chmod(0o644)
    ConfigManager()
    assert [path.stat().st_mode & 0o777 for path in (real, backup)] == [0o600, 0o600]


def test_damaged_files_that_are_set_aside_are_private(cfg_file, monkeypatch):
    backup = cfg_file.with_name("config.json.bak")
    for path in (cfg_file, backup):
        path.write_text('{"smb_password": "placeholder-secret"')
        path.chmod(0o644)
    keep_private = config_manager._keep_private
    # As if the file was replaced after the first look at its mode.
    monkeypatch.setattr(
        config_manager, "_keep_private", lambda path: keep_private(path) if ".corrupt-" in path.name else None
    )
    ConfigManager()
    aside = list(cfg_file.parent.glob("*.corrupt-*"))
    assert len(aside) == 2 and all(path.stat().st_mode & 0o777 == 0o600 for path in aside)


# ------------------------------------------------------------ the Settings form


def test_settings_saves_only_what_the_user_changed(cfg_file, two):
    window, other = two
    host = _settings_host(window)
    other.update_and_save({"steamgriddb_nsfw": False, "mode": "smb"})
    host.entry_local_path.get = lambda: "/home/user/typed"
    host.save_settings()
    saved = _saved(cfg_file)
    assert (saved["local_path"], saved["steamgriddb_nsfw"], saved["mode"]) == ("/home/user/typed", False, "smb")


def test_the_form_shows_what_another_process_saved_when_it_is_opened(cfg_file):
    with patch.object(VNPatchManagerApp, "refresh_data"):
        app = VNPatchManagerApp()
    try:
        app.withdraw()
        ConfigManager().update_and_save({"smb_server": "nas.example"})
        app.config_manager.update_and_save({"smb_share": "Games"})
        app._open_settings()
        assert app.smb_entries["smb_server"].get() == "nas.example"
        assert app._settings_has_unsaved_edits() is False
    finally:
        app.destroy()
    assert Path(cfg_file).exists()
