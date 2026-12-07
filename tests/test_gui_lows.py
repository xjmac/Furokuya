"""GUI low-severity fixes: Backup filter, trimmed patch path, kept save-failure
label, damaged backup quarantine, locked config snapshots, and the post-action
rescan wait for Luna and non-Steam actions."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest

import vnpatchmanager
from vnpatchmanager import VNPatchManagerApp
from vnpatchmanager.config_manager import ConfigManager
from vnpatchmanager.gui.action_state import RESCAN_BUSY_MESSAGE
from vnpatchmanager.patch_repository import PatchRepository

APP_ID = "900001"


@pytest.fixture
def app(temp_config_dir):
    with patch.object(VNPatchManagerApp, "refresh_data"):
        instance = VNPatchManagerApp()
    instance.withdraw()
    yield instance
    try:
        instance.destroy()
    except Exception:
        pass


# ---------------------------------------------------------------- Backup filter


def test_backup_filter_includes_patched_and_ready_games_with_a_clean_backup(app):
    patched = {"is_patched": True, "has_local_patch": True, "has_clean_backup": True, "status_word": "Patched"}
    ready = {"has_local_patch": True, "has_clean_backup": True, "status_word": "Ready"}
    plain = {"has_local_patch": True, "status_word": "Ready"}
    assert app._filter_matches(patched, "backup")
    assert app._filter_matches(ready, "backup")
    assert not app._filter_matches(plain, "backup")


# ------------------------------------------------------------------ Settings


def _fill_settings(app, path_text):
    app.var_mode.set("local")
    app.entry_local_path.delete(0, "end")
    app.entry_local_path.insert(0, path_text)


def test_settings_save_trims_the_patch_path(app, tmp_path):
    patches = tmp_path / "patches"
    patches.mkdir()
    _fill_settings(app, f"  {patches}  ")
    with patch.object(app, "refresh_data"):
        app.save_settings()
    assert app.config_manager.config["local_path"] == str(patches)
    assert app.entry_local_path.get() == str(patches)
    saved = json.loads(Path(vnpatchmanager.CONFIG_FILE).read_text(encoding="utf-8"))
    assert saved["local_path"] == str(patches)


def test_settings_save_warns_about_a_missing_folder(app, tmp_path):
    missing = tmp_path / "missing"
    _fill_settings(app, f" {missing}\n")
    with patch.object(app, "refresh_data"):
        app.save_settings()
    assert app.config_manager.config["local_path"] == str(missing)
    assert "does not exist" in app.lbl_status.cget("text")


def test_settings_save_failure_label_survives_the_rescan(app, tmp_path):
    patches = tmp_path / "patches"
    patches.mkdir()
    _fill_settings(app, str(patches))
    with patch.object(app, "refresh_data"), \
         patch.object(app.config_manager, "update_and_save", return_value=False), \
         patch("tkinter.messagebox.showerror"):
        app.save_settings()
    assert "could not be saved" in app.lbl_status.cget("text")

    # The scan that follows writes its own footer line, then reports it is done.
    app.lbl_status.configure(text="Showing 1 of 1 Visual Novel(s).", text_color="gray")
    app._rescan_finished(refreshed=False)
    assert "could not be saved" in app.lbl_status.cget("text")

    # A later save that works clears it.
    with patch.object(app, "refresh_data"):
        app.save_settings()
    app.lbl_status.configure(text="Showing 1 of 1 Visual Novel(s).", text_color="gray")
    app._rescan_finished(refreshed=False)
    assert "Showing" in app.lbl_status.cget("text")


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


# ------------------------------------------- Luna and non-Steam wait for the rescan


def test_luna_actions_wait_for_the_rescan_after_a_game_action(app):
    app._rescan_pending = True
    with patch("vnpatchmanager.luna.install_luna") as install, \
         patch("vnpatchmanager.luna.update_luna") as update, \
         patch("vnpatchmanager.luna.remove_luna") as remove, \
         patch("vnpatchmanager.gui.app_window.gate_steam_write") as gate:
        app.run_luna_install()
        app.run_luna_update()
        app.run_luna_remove(wipe_userconfig=False)
        app.run_luna_steam_option(APP_ID, {"name": "Sample VN"}, True)
    install.assert_not_called()
    update.assert_not_called()
    remove.assert_not_called()
    gate.assert_not_called()
    assert app._mutation_in_flight is False
    assert app.lbl_status.cget("text") == RESCAN_BUSY_MESSAGE
    # Settings buttons use the same check.
    assert app._luna_busy() is True


def test_remove_non_steam_waits_for_the_rescan_and_then_blocks_until_it_lands(app):
    game = {"name": "Sample VN", "is_non_steam": True}
    app._rescan_pending = True
    with patch("vnpatchmanager.gui.app_window.messagebox.askyesno") as ask:
        app.run_remove_non_steam(APP_ID, game)
    ask.assert_not_called()

    app._rescan_pending = False
    with patch("vnpatchmanager.gui.app_window.messagebox.askyesno", return_value=True), \
         patch("vnpatchmanager.gui.app_window.gate_steam_write", side_effect=lambda a, c, start, **kw: start()), \
         patch.object(app, "_start_mutation", side_effect=lambda task: task()), \
         patch.object(app.non_steam_manager, "remove_non_steam_game", return_value=(True, "Removed")), \
         patch.object(app, "refresh_data"):
        app.run_remove_non_steam(APP_ID, game)
    # The rescan has been asked for but has not landed: game actions stay blocked.
    assert app._rescan_pending is True
    app._rescan_finished(refreshed=False)
    assert app._rescan_pending is False
