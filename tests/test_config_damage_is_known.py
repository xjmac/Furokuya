"""A damaged settings file: the daemon and the window are two processes, and both have to say it.

Each ``ConfigManager`` stands for one process.
"""

import json
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from vnpatchmanager import config_manager
from vnpatchmanager.config_manager import ConfigManager
from vnpatchmanager.ipc_service import VNPMService

GOOD = {"mode": "local", "local_path": "/home/user/patches"}


@pytest.fixture
def cfg_file(temp_config_dir):
    folder, path = temp_config_dir
    folder.mkdir(parents=True)
    return path


def _damage(cfg_file):
    cfg_file.write_text('{"mode": "loc', encoding="utf-8")


def _aside(cfg_file):
    return sorted(cfg_file.parent.glob("config.json.corrupt-*"))


# ------------------------------------------------------------ nothing to put back


def test_a_window_that_starts_after_the_daemon_found_the_damage_knows_it(cfg_file):
    _damage(cfg_file)
    daemon = VNPMService(config_manager=ConfigManager())
    assert "default settings are in use" in daemon.get_status()["config_warning"]
    assert daemon.dismiss_config_warning() == {"dismissed": True}  # does not hide it from the window

    window = ConfigManager()
    assert _aside(cfg_file)[0].name in window.load_warning and "default settings are in use" in window.load_warning
    window.config["luna"] = {"installed": True}
    assert window.save_config() is False
    assert not cfg_file.exists()


def test_it_is_over_when_settings_are_saved(cfg_file):
    _damage(cfg_file)
    daemon, window = ConfigManager(), ConfigManager()
    window.config.update(GOOD)
    assert window.save_config(user_confirmed=True) is True
    assert "default settings are in use" not in window.load_warning

    # The daemon has the new settings, says nothing untrue, and may save again.
    daemon.load_config()
    assert daemon.config["local_path"] == GOOD["local_path"]
    assert "damaged" in daemon.load_warning and "New settings have been saved since" in daemon.load_warning
    assert daemon.save_config() is True
    assert ConfigManager().load_warning is None


def test_a_warning_that_was_dismissed_stays_away(cfg_file):
    _damage(cfg_file)
    daemon = ConfigManager()
    daemon.dismiss_load_warning()
    daemon.load_config()
    assert daemon.load_warning is None
    ConfigManager().save_config(user_confirmed=True)
    daemon.load_config()
    assert daemon.load_warning is None


def test_deleting_the_settings_on_purpose_is_no_damage(cfg_file):
    cfg_file.write_text(json.dumps(GOOD))
    cfg_file.unlink()
    window = ConfigManager()
    assert window.load_warning is None and window.save_config() is True


# ------------------------------------------------------------ settings to put back


def test_a_running_daemon_puts_back_what_it_had_read(cfg_file):
    """It said "default settings are in use", which was not true for it, and the user's settings were gone."""
    cfg_file.write_text(json.dumps(GOOD))
    daemon = ConfigManager()
    _damage(cfg_file)
    daemon.load_config()
    assert json.loads(cfg_file.read_text())["local_path"] == GOOD["local_path"]
    assert "default" not in daemon.load_warning and "had read before were saved again" in daemon.load_warning

    window = ConfigManager()
    assert window.config["local_path"] == GOOD["local_path"]
    assert window.load_warning == daemon.load_warning
    assert window.save_config() is True  # and it is still known after that
    assert ConfigManager().load_warning == daemon.load_warning


def test_a_running_daemon_also_helps_when_the_window_found_the_damage(cfg_file):
    cfg_file.write_text(json.dumps(GOOD))
    daemon = ConfigManager()
    _damage(cfg_file)
    window = ConfigManager()
    assert "default settings are in use" in window.load_warning
    daemon.load_config()
    assert json.loads(cfg_file.read_text())["local_path"] == GOOD["local_path"]
    assert ConfigManager().config["local_path"] == GOOD["local_path"]


@pytest.mark.parametrize("dismissed_by", ["daemon", "window"])
def test_the_message_about_the_backup_is_shown_until_someone_dismissed_it(cfg_file, dismissed_by):
    cfg_file.write_text(json.dumps(GOOD))
    ConfigManager().save_config()
    _damage(cfg_file)
    daemon = VNPMService(config_manager=ConfigManager())
    window = ConfigManager()
    assert "loaded from the backup config.json.bak" in window.load_warning
    assert daemon.get_status()["config_warning"] == window.load_warning
    if dismissed_by == "daemon":
        daemon.dismiss_config_warning()
    else:
        window.dismiss_load_warning()
    assert ConfigManager().load_warning is None


def test_a_new_damage_is_said_again(cfg_file):
    cfg_file.write_text(json.dumps(GOOD))
    daemon = ConfigManager()
    for number in (1, 2):
        _damage(cfg_file)
        daemon.load_config()
        assert "damaged" in daemon.load_warning
        daemon.dismiss_load_warning()
        assert len(_aside(cfg_file)) == number


def test_vnpm_ended_right_after_the_move(cfg_file):
    def ended(*_args):
        raise SystemExit

    _damage(cfg_file)
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(ConfigManager, "_put_settings_back", ended)
        with pytest.raises(SystemExit):
            ConfigManager()
    assert not cfg_file.exists() and _aside(cfg_file)
    assert "damaged" in ConfigManager().load_warning


def test_two_processes_that_find_the_damage_do_not_undo_each_other(cfg_file, monkeypatch):
    """The slower one moved the file aside that the first had just put back."""
    cfg_file.write_text(json.dumps(GOOD))
    ConfigManager().save_config()
    _damage(cfg_file)
    recover = ConfigManager._recover
    both = threading.Barrier(2)

    def together(self, path):
        both.wait(5)
        recover(self, path)

    monkeypatch.setattr(ConfigManager, "_recover", together)
    found = []
    threads = [threading.Thread(target=lambda: found.append(ConfigManager())) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert [cm.config["local_path"] for cm in found] == [GOOD["local_path"]] * 2
    assert all("backup" in cm.load_warning for cm in found)
    assert json.loads(cfg_file.read_text())["local_path"] == GOOD["local_path"]
    assert len(_aside(cfg_file)) == 1


def test_a_real_second_process_says_it_too(cfg_file, vnpm_isolation):
    home = vnpm_isolation.home
    real = home / ".config" / "vnpatchmanager" / "config.json"
    real.parent.mkdir(parents=True, exist_ok=True)
    _damage(real)
    ask = "from vnpatchmanager.config_manager import ConfigManager; print(ConfigManager().load_warning)"
    said = [
        subprocess.run([sys.executable, "-c", ask], cwd=Path(__file__).resolve().parents[1],
                       capture_output=True, text=True, timeout=30).stdout
        for _ in range(2)
    ]
    assert said[0] == said[1] and "default settings are in use" in said[0]


# ------------------------------------------------------------ a file that cannot be read


def test_the_message_about_an_unreadable_file_is_true_for_the_process(cfg_file, monkeypatch):
    cfg_file.write_text(json.dumps(GOOD))
    daemon = ConfigManager()
    read = config_manager._read_config_object

    def refused(path):
        if Path(path) == cfg_file:
            raise PermissionError(13, "Permission denied")
        return read(path)

    monkeypatch.setattr(config_manager, "_read_config_object", refused)
    fresh = ConfigManager()
    assert "Default settings are in use" in fresh.load_warning
    daemon.load_config()
    assert "settings it read before" in daemon.load_warning and "efault" not in daemon.load_warning
    assert daemon.save_config() is False  # the file may be newer
    daemon.dismiss_load_warning()
    daemon.load_config()  # get_status does this all the time
    assert daemon.load_warning is None

    monkeypatch.setattr(config_manager, "_read_config_object", read)
    fresh.load_config()
    assert fresh.config["local_path"] == GOOD["local_path"]
    assert "can be read again" in fresh.load_warning and "Default" not in fresh.load_warning
    assert fresh.save_config() is True
