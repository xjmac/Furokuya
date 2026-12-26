"""Config saves are serialised, snapshot-based and never overwrite a damaged file with defaults.

Ported from the audit repro tests for the config save race and inverted to
assert the fixed behaviour.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from vnpatchmanager.config_manager import ConfigManager

REAL_VALUES = {
    "mode": "smb",
    "local_path": "/home/user/patches",
    "smb_server": "nas.example",
    "smb_password": "placeholder-secret",
    "steamgriddb_api_key": "placeholder-key",
}


def _leftovers(cfg_dir):
    return sorted(p.name for p in cfg_dir.iterdir())


# ------------------------------------------------------------ damaged file on load


def test_damaged_config_is_quarantined_and_defaults_are_not_saved_over_it(temp_config_dir):
    cfg_dir, cfg_file = temp_config_dir
    cfg_dir.mkdir(parents=True)
    torn = json.dumps(REAL_VALUES, indent=4)[:-20]
    cfg_file.write_text(torn, encoding="utf-8")

    cm = ConfigManager()
    assert cm.config["local_path"] == ""  # no backup, so defaults are in use
    assert cm.load_warning and "default" in cm.load_warning.lower()

    # The damaged file is kept aside, byte for byte.
    corrupt = [p for p in cfg_dir.iterdir() if p.name.startswith("config.json.corrupt-")]
    assert len(corrupt) == 1
    assert corrupt[0].read_text(encoding="utf-8") == torn

    # A background save (e.g. a Luna worker) must not write defaults.
    cm.config["luna"] = {"installed": True}
    assert cm.save_config() is False
    assert not cfg_file.exists()
    assert corrupt[0].read_text(encoding="utf-8") == torn

    # Saving Settings is the user's explicit choice and does write.
    cm.config["local_path"] = "/home/user/new-patches"
    assert cm.save_config(user_confirmed=True) is True
    saved = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert saved["local_path"] == "/home/user/new-patches"
    # Later background saves work again.
    assert cm.save_config() is True


def test_damaged_config_falls_back_to_last_good_backup(temp_config_dir):
    cfg_dir, cfg_file = temp_config_dir
    cm = ConfigManager()
    cm.config.update(REAL_VALUES)
    assert cm.save_config() is True
    backup = cfg_dir / "config.json.bak"
    assert json.loads(backup.read_text(encoding="utf-8"))["local_path"] == "/home/user/patches"
    assert (backup.stat().st_mode & 0o777) == 0o600

    cfg_file.write_text('{"mode": "smb", "local_pa', encoding="utf-8")
    reloaded = ConfigManager()

    assert reloaded.config["local_path"] == "/home/user/patches"
    assert reloaded.config["smb_password"] == "placeholder-secret"
    assert reloaded.load_warning and "backup" in reloaded.load_warning.lower()
    # config.json is restored from the backup so the next start reads it directly.
    assert json.loads(cfg_file.read_text(encoding="utf-8"))["local_path"] == "/home/user/patches"
    assert any(p.name.startswith("config.json.corrupt-") for p in cfg_dir.iterdir())
    assert reloaded.save_config() is True


def test_non_object_config_is_treated_as_damaged(temp_config_dir):
    cfg_dir, cfg_file = temp_config_dir
    cfg_dir.mkdir(parents=True)
    cfg_file.write_text("[1, 2, 3]", encoding="utf-8")

    cm = ConfigManager()
    assert cm.config["mode"] == "local"
    assert cm.load_warning
    assert any(p.name.startswith("config.json.corrupt-") for p in cfg_dir.iterdir())
    assert cm.save_config() is False


def test_valid_config_loads_without_warning(temp_config_dir):
    cfg_dir, cfg_file = temp_config_dir
    cfg_dir.mkdir(parents=True)
    cfg_file.write_text(json.dumps(REAL_VALUES), encoding="utf-8")
    cm = ConfigManager()
    assert cm.load_warning is None
    assert cm.config["local_path"] == "/home/user/patches"
    assert _leftovers(cfg_dir) == ["config.json"]


# ------------------------------------------------------------ concurrent saves


def test_concurrent_mutation_during_save_does_not_lose_the_save(temp_config_dir, caplog):
    """Saving while another thread grows the dict serialises a snapshot instead of failing."""
    _, cfg_file = temp_config_dir
    cm = ConfigManager()
    cm.config["big"] = {f"k{i}": "v" * 20 for i in range(40000)}
    big = cm.config["big"]
    stop = threading.Event()

    def mutate():
        n = 0
        while not stop.is_set():
            # Grow, then shrink, in long runs: the size really differs between two
            # iterator steps, but the dicts stay bounded.
            i = n % 20000
            if i < 10000:
                big[f"x{i}"] = 1
            else:
                big.pop(f"x{i - 10000}", None)
            j = n % 100
            if j < 50:
                cm.config[f"top{j}"] = n
            else:
                cm.config.pop(f"top{j - 50}", None)
            n += 1
            if n % 1000 == 0:
                time.sleep(0.001)  # with 0, Python 3.10 hardly lets the save run, which took 45 minutes

    worker = threading.Thread(target=mutate, daemon=True)
    worker.start()
    caplog.set_level(logging.ERROR, logger="vnpatchmanager.config_manager")
    results = []
    try:
        for _ in range(10):
            results.append(cm.save_config())
    finally:
        stop.set()
        worker.join(5)

    assert all(results), results
    messages = [r.getMessage() for r in caplog.records]
    assert not any("Failed to save config" in m for m in messages), messages
    assert isinstance(json.loads(cfg_file.read_text(encoding="utf-8")), dict)


def test_mutation_while_file_is_written_saves_a_consistent_snapshot(temp_config_dir, monkeypatch, caplog):
    """Changing the dict part-way through the write no longer loses the save."""
    _, cfg_file = temp_config_dir
    cm = ConfigManager()
    cm.config.update(REAL_VALUES)
    assert cm.save_config() is True

    real_fdopen = os.fdopen

    class MutatingHandle:
        def __init__(self, inner):
            self._inner = inner
            self._writes = 0

        def write(self, chunk):
            self._writes += 1
            if self._writes == 1:
                cm.config["luna"] = {"installed": True}
            return self._inner.write(chunk)

        def __getattr__(self, name):
            return getattr(self._inner, name)

        def __enter__(self):
            self._inner.__enter__()
            return self

        def __exit__(self, *exc):
            return self._inner.__exit__(*exc)

    cm.config["local_path"] = "/home/user/changed"
    caplog.set_level(logging.ERROR, logger="vnpatchmanager.config_manager")
    with monkeypatch.context() as mp:
        mp.setattr(os, "fdopen", lambda fd, *a, **k: MutatingHandle(real_fdopen(fd, *a, **k)))
        assert cm.save_config() is True

    assert not any("Failed to save config" in r.getMessage() for r in caplog.records)
    saved = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert saved["local_path"] == "/home/user/changed"
    # The next save carries the later change.
    assert cm.save_config() is True
    assert json.loads(cfg_file.read_text(encoding="utf-8"))["luna"] == {"installed": True}


def test_two_savers_never_tear_config(temp_config_dir, monkeypatch, caplog):
    """Two threads saving at once leave valid JSON and no temp files behind."""
    cfg_dir, cfg_file = temp_config_dir
    cm = ConfigManager()
    cm.config.update(REAL_VALUES)
    assert cm.save_config() is True

    real_fdopen = os.fdopen
    a_opened = threading.Event()
    release_a = threading.Event()

    def gated_fdopen(fd, *args, **kwargs):
        if threading.current_thread().name == "saver-A":
            a_opened.set()
            release_a.wait(5)
        return real_fdopen(fd, *args, **kwargs)

    caplog.set_level(logging.ERROR, logger="vnpatchmanager.config_manager")
    results = {}
    with monkeypatch.context() as mp:
        mp.setattr(os, "fdopen", gated_fdopen)
        saver_a = threading.Thread(target=lambda: results.setdefault("a", cm.save_config()), name="saver-A")
        saver_a.start()
        assert a_opened.wait(5)

        def saver_b():
            cm.config["luna"] = {"installed": True, "path": "/home/user/.local/share/vnpm/" + "x" * 200}
            results["b"] = cm.save_config()

        b = threading.Thread(target=saver_b, name="saver-B")
        b.start()
        time.sleep(0.05)
        release_a.set()
        saver_a.join(5)
        b.join(5)

    assert results == {"a": True, "b": True}
    saved = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert saved["local_path"] == "/home/user/patches"
    assert "luna" in saved  # the later save wins
    assert not any("Failed to save config" in r.getMessage() for r in caplog.records)
    assert _leftovers(cfg_dir) == ["config.json", "config.json.bak"]

    reloaded = ConfigManager()
    assert reloaded.config["local_path"] == "/home/user/patches"
    assert reloaded.load_warning is None


def test_save_uses_a_unique_temp_file(temp_config_dir, monkeypatch):
    cfg_dir, _ = temp_config_dir
    cm = ConfigManager()
    sources = []
    real_replace = os.replace

    def record(src, dst):
        sources.append(os.path.basename(src))
        return real_replace(src, dst)

    with monkeypatch.context() as mp:
        mp.setattr(os, "replace", record)
        assert cm.save_config() is True
        assert cm.save_config() is True
    # Two writes per save (config.json and its .bak), every temp name different.
    assert len(sources) == 4
    assert len(set(sources)) == 4
    assert "config.json.vnpm-partial" not in sources


# ------------------------------------------------------------ GUI: Settings save reports failure


def _settings_host(cm):
    from vnpatchmanager.gui.settings_tab import SettingsTabMixin

    entry = lambda value: SimpleNamespace(get=lambda: value)  # noqa: E731
    host = SimpleNamespace(
        config_manager=cm,
        var_mode=SimpleNamespace(get=lambda: "local"),
        entry_local_path=entry("/home/user/patches"),
        entry_sgdb_key=entry(""),
        switch_smb_guest=SimpleNamespace(get=lambda: 0),
        switch_sgdb_nsfw=SimpleNamespace(get=lambda: 1),
        switch_sgdb_animated=SimpleNamespace(get=lambda: 1),
        steamgriddb_client=MagicMock(),
        smb_entries={},
        refresh_data=MagicMock(),
        lbl_status=MagicMock(),
    )
    host.save_settings = lambda: SettingsTabMixin.save_settings(host)
    return host


def test_settings_save_writes_file(temp_config_dir, monkeypatch):
    from vnpatchmanager.gui import settings_tab

    _, cfg_file = temp_config_dir
    errors = []
    monkeypatch.setattr(settings_tab.dialogs, "notify", lambda app, title, body, **k: errors.append((title, body)))
    host = _settings_host(ConfigManager())
    host.save_settings()
    assert not errors
    assert json.loads(cfg_file.read_text(encoding="utf-8"))["local_path"] == "/home/user/patches"
    host.refresh_data.assert_called_once()


def test_settings_save_failure_is_reported(temp_config_dir, monkeypatch):
    from vnpatchmanager.gui import settings_tab

    _, cfg_file = temp_config_dir
    errors = []
    monkeypatch.setattr(settings_tab.dialogs, "notify", lambda app, title, body, **k: errors.append((title, body)))
    host = _settings_host(ConfigManager())
    with patch("vnpatchmanager.config_manager.os.fsync", side_effect=OSError("disk full")):
        host.save_settings()
    assert errors, "a failed Settings save must be shown"
    assert "could not be saved" in errors[0][1]
    assert not cfg_file.exists()


def test_settings_save_overrides_damaged_file_guard(temp_config_dir, monkeypatch):
    from vnpatchmanager.gui import settings_tab

    cfg_dir, cfg_file = temp_config_dir
    cfg_dir.mkdir(parents=True)
    cfg_file.write_text("{broken", encoding="utf-8")
    errors = []
    monkeypatch.setattr(settings_tab.dialogs, "notify", lambda app, title, body, **k: errors.append((title, body)))
    host = _settings_host(ConfigManager())
    host.save_settings()
    assert not errors
    assert json.loads(cfg_file.read_text(encoding="utf-8"))["local_path"] == "/home/user/patches"


# ------------------------------------------------------------ GUI: Luna workers change config on the main thread


@pytest.fixture
def luna_share(tmp_path, monkeypatch):
    share = tmp_path / "vnpm-share"
    share.mkdir()
    monkeypatch.setenv("VNPM_SHARE_DIR", str(share))
    return share


def _luna_fake_app(cm, main_queue):
    fake = SimpleNamespace(
        _mutation_in_flight=False,
        lbl_status=MagicMock(),
        progress_bar=MagicMock(),
        config_manager=cm,
        _status_log=lambda *a, **k: None,
        _stop_progress=lambda: None,
        _refresh_luna_settings=lambda: None,
        run_on_main_thread=main_queue.append,
    )
    fake._start_mutation = lambda task: task()
    return fake


def test_luna_install_hands_config_change_to_main_thread(temp_config_dir, luna_share, monkeypatch):
    from vnpatchmanager import luna
    from vnpatchmanager.gui.app_window import VNPatchManagerApp

    _, cfg_file = temp_config_dir
    seen = {}

    def fake_install(*, config=None, log_callback=None, **kwargs):
        # Stub for the download; the real installer writes config["luna"].
        seen["config"] = config
        config["luna"] = {"installed": True, "version": "v1.0"}
        return {"version": "v1.0"}

    monkeypatch.setattr(luna, "install_luna", fake_install)
    cm = ConfigManager()
    cm.config.update(REAL_VALUES)
    main_queue = []
    VNPatchManagerApp._run_luna_managed_install(_luna_fake_app(cm, main_queue), update=False)

    # The worker ran, but the live dict and the file are untouched until the main thread runs.
    assert seen["config"] is not cm.config
    assert "luna" not in cm.config
    assert not cfg_file.exists()
    assert len(main_queue) == 1

    main_queue.pop()()
    assert cm.config["luna"] == {"installed": True, "version": "v1.0"}
    saved = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert saved["luna"]["version"] == "v1.0"
    assert saved["local_path"] == "/home/user/patches"


def test_luna_remove_hands_config_change_to_main_thread(temp_config_dir, luna_share, monkeypatch, tmp_path):
    from vnpatchmanager import luna
    from vnpatchmanager.gui import app_window as app_window_mod
    from vnpatchmanager.gui.app_window import VNPatchManagerApp

    _, cfg_file = temp_config_dir
    monkeypatch.setattr(app_window_mod.dialogs, "notify", lambda *a, **k: None)
    luna.write_wrapper()
    cm = ConfigManager()
    cm.config.update(REAL_VALUES)
    cm.config["luna"] = {"installed": True}
    assert cm.save_config() is True

    main_queue = []
    fake = _luna_fake_app(cm, main_queue)
    fake.steam_scanner = SimpleNamespace(get_steam_root=lambda: tmp_path / "Steam")
    VNPatchManagerApp.run_luna_remove(fake, wipe_userconfig=True)

    assert cm.config["luna"] == {"installed": True}
    assert json.loads(cfg_file.read_text(encoding="utf-8"))["luna"] == {"installed": True}
    assert len(main_queue) == 1

    main_queue.pop()()
    assert "luna" not in cm.config
    assert "luna" not in json.loads(cfg_file.read_text(encoding="utf-8"))


# ------------------------------------------------------------ GUI: damaged config warning at start


def test_app_warns_about_damaged_config(temp_config_dir, monkeypatch):
    from vnpatchmanager.gui import app_window as app_window_mod
    from vnpatchmanager.gui.app_window import VNPatchManagerApp

    cfg_dir, cfg_file = temp_config_dir
    cfg_dir.mkdir(parents=True)
    cfg_file.write_text("{broken", encoding="utf-8")
    dialogs_opened = []
    monkeypatch.setattr(
        app_window_mod.dialogs, "notify", lambda app, title, body, **k: dialogs_opened.append(title)
    )
    with patch.object(VNPatchManagerApp, "refresh_data"):
        app = VNPatchManagerApp()
    try:
        app.withdraw()
        assert app.config_manager.load_warning
        assert not app.config_banner.winfo_ismapped() and not app.config_banner.grid_info()
        app._show_config_load_warning()
        # A banner, not a modal.
        assert dialogs_opened == []
        assert app.config_banner.grid_info()
        text = app.lbl_config_warning.cget("text").lower()
        assert "settings" in text and "default" in text

        app.btn_dismiss_config_warning.invoke()
        assert app.config_manager.load_warning is None
        assert not app.config_banner.grid_info()
        # Stays dismissed: showing again does nothing.
        app._show_config_load_warning()
        assert not app.config_banner.grid_info()
    finally:
        app.destroy()
