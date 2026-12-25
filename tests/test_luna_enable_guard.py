"""When VNPM may add the LunaTranslator option to Steam, by every route.

Routes: the window's switch, a change queued in Game Mode and applied later,
and the text the daemon computes for the Decky plugin.
"""

import shutil
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import vdf

from vnpatchmanager import luna, steam_guard, steam_paths
from vnpatchmanager import steam_launch_options as slo
from vnpatchmanager.gui import app_window
from vnpatchmanager.gui.app_window import VNPatchManagerApp
from vnpatchmanager.ipc_service import IPCServer

APP = "900001"


@pytest.fixture
def steam_state(monkeypatch):
    state = SimpleNamespace(running=False)
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: state.running)
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: True)
    return state


@pytest.fixture
def share(vnpm_isolation) -> Path:
    """The default share dir of the fake home, with LunaTranslator installed."""
    exe = luna.luna_exe_path()
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"MZ")
    return vnpm_isolation.share_dir


@pytest.fixture
def notes(monkeypatch):
    shown = []
    monkeypatch.setattr(app_window.dialogs, "notify", lambda app, title, body, **kw: shown.append(body))
    return shown


def _root(path: Path, options: str = "", accounts=("10001",)) -> Path:
    (path / "steamapps").mkdir(parents=True)
    for account in accounts:
        cfg = path / "userdata" / account / "config" / "localconfig.vdf"
        cfg.parent.mkdir(parents=True)
        apps = {APP: {"LaunchOptions": options}}
        cfg.write_text(
            vdf.dumps({"UserLocalConfigStore": {"Software": {"Valve": {"Steam": {"apps": apps}}}}}), encoding="utf-8"
        )
    return path


def _options(root: Path, account: str = "10001") -> str:
    data = vdf.loads((root / "userdata" / account / "config" / "localconfig.vdf").read_text(encoding="utf-8"))
    return data["UserLocalConfigStore"]["Software"]["Valve"]["Steam"]["apps"][APP]["LaunchOptions"]


def _flatpak_root(home: Path, options: str = "") -> Path:
    return _root(home / steam_paths.FLATPAK_APP / ".local" / "share" / "Steam", options)


def _app(root) -> SimpleNamespace:
    return SimpleNamespace(
        _mutation_in_flight=False,
        lbl_status=MagicMock(),
        progress_bar=MagicMock(),
        steam_scanner=SimpleNamespace(get_steam_root=lambda: root),
        config_manager=MagicMock(config={}),
        _stop_progress=lambda: None,
        _refresh_luna_settings=lambda: None,
        run_on_main_thread=lambda fn: fn(),
        _start_mutation=lambda task: task(),
    )


def _queue(enabled: bool = True, wrapper=None) -> dict:
    return steam_guard.queue_change({
        "kind": "luna_option", "app_id": APP, "enabled": enabled,
        "wrapper_path": str(wrapper or luna.luna_wrapper_path()),
    })


def _compute(root, enabled: bool, current: str = "") -> dict:
    server = IPCServer(service=SimpleNamespace(steam_scanner=SimpleNamespace(get_steam_root=lambda: root)))
    return server._steam_client_rpc(
        "steam_launch_options_compute",
        {"current": current, "wrapper_path": str(luna.luna_wrapper_path()), "enabled": enabled},
    )


# ------------------------------------------------------------------ Flatpak Steam


@pytest.mark.parametrize("steam_running", [False, True])
def test_window_refuses_to_enable_on_flatpak_steam(vnpm_isolation, share, steam_state, notes, steam_running):
    root = _flatpak_root(vnpm_isolation.home)
    steam_state.running = steam_running
    VNPatchManagerApp.run_luna_steam_option(_app(root), APP, {}, True)
    assert _options(root) == ""
    assert steam_guard.load_pending() == []
    assert len(notes) == 1 and "Flatpak" in notes[0]


def test_queued_enable_is_refused_on_flatpak_steam(vnpm_isolation, share, steam_state):
    root = _flatpak_root(vnpm_isolation.home)
    _queue()
    # The daemon and the window pass the root they use; with none given the same one is resolved.
    summary = steam_guard.apply_pending_changes()
    assert summary["applied"] == [] and "Flatpak" in summary["failed"][0]["error"]
    assert _options(root) == ""


def test_daemon_does_not_compute_an_enabled_option_for_flatpak_steam(vnpm_isolation, share, steam_state):
    root = _flatpak_root(vnpm_isolation.home)
    with pytest.raises(luna.LunaError, match="Flatpak"):
        _compute(root, True)
    assert _compute(root, False, f'"{luna.luna_wrapper_path()}" %command% -a') == {"launch_options": "%command% -a"}


def test_switching_off_and_clearing_still_work_on_flatpak_steam(vnpm_isolation, share, steam_state, notes):
    option = f'"{luna.luna_wrapper_path()}" %command% -a'
    root = _flatpak_root(vnpm_isolation.home, option)
    VNPatchManagerApp.run_luna_steam_option(_app(root), APP, {}, False)
    assert _options(root) == "%command% -a" and notes == []

    shutil.rmtree(root)
    _flatpak_root(vnpm_isolation.home, option)
    assert slo.clear_luna_launch_options(wrapper_path=luna.luna_wrapper_path())["success"] is True
    assert _options(root) == "%command% -a"


def test_flatpak_root_is_recognised_through_a_link(tmp_path):
    real = tmp_path / steam_paths.FLATPAK_APP / ".local" / "share" / "Steam"
    real.mkdir(parents=True)
    link = tmp_path / "steam-link"
    link.symlink_to(real)
    assert steam_paths.is_flatpak_root(real) and steam_paths.is_flatpak_root(link)
    assert not steam_paths.is_flatpak_root(tmp_path / ".local" / "share" / "Steam")
    assert not steam_paths.is_flatpak_root(None)


# ------------------------------------------------------------------ the wrapper exists first


def test_queueing_an_enable_puts_the_wrapper_in_place_first(tmp_path, share, steam_state, notes):
    root = _root(tmp_path / "Steam")
    steam_state.running = True
    luna.write_passthrough_wrapper()  # left by an earlier removal
    VNPatchManagerApp.run_luna_steam_option(_app(root), APP, {}, True)
    assert [change["enabled"] for change in steam_guard.load_pending()] == [True]
    assert luna.wrapper_is_full()


def test_nothing_is_queued_when_the_wrapper_cannot_be_written(tmp_path, share, steam_state, notes):
    root = _root(tmp_path / "Steam")
    steam_state.running = True
    (share / "bin").write_text("a file where the folder belongs", encoding="utf-8")
    VNPatchManagerApp.run_luna_steam_option(_app(root), APP, {}, True)
    assert steam_guard.load_pending() == []
    assert len(notes) == 1 and "could not be written" in notes[0]


def test_applying_a_queued_enable_restores_a_missing_wrapper(tmp_path, share, steam_state):
    root = _root(tmp_path / "Steam", "-a")
    _queue()
    assert not luna.luna_wrapper_path().exists()
    assert len(steam_guard.apply_pending_changes(steam_root=root)["applied"]) == 1
    assert _options(root) == f'"{luna.luna_wrapper_path()}" %command% -a'
    assert luna.wrapper_is_full()


def test_a_queued_enable_with_another_missing_wrapper_is_refused(tmp_path, share, steam_state):
    root = _root(tmp_path / "Steam")
    _queue(wrapper=tmp_path / "gone" / "luna-launch")
    failed = steam_guard.apply_pending_changes(steam_root=root)["failed"]
    assert len(failed) == 1 and "missing" in failed[0]["error"]
    assert _options(root) == ""


# ------------------------------------------------------------------ LunaTranslator removed meanwhile


def test_removing_luna_drops_queued_enables_only(share, steam_state):
    _queue()
    steam_guard.queue_change({
        "kind": "luna_option", "app_id": "900002", "enabled": False, "wrapper_path": str(luna.luna_wrapper_path()),
    })
    luna.remove_luna()
    assert [(change["app_id"], change["enabled"]) for change in steam_guard.load_pending()] == [("900002", False)]


def test_a_queued_enable_is_refused_after_luna_is_gone(tmp_path, share, steam_state):
    root = _root(tmp_path / "Steam")
    _queue()
    shutil.rmtree(luna.luna_install_dir())
    failed = steam_guard.apply_pending_changes(steam_root=root)["failed"]
    assert len(failed) == 1 and "not installed" in failed[0]["error"]
    assert _options(root) == ""
    with pytest.raises(luna.LunaError, match="not installed"):
        _compute(root, True)


# ------------------------------------------------------------------ which profiles


def _log_in(root: Path, account: str) -> None:
    path = root / "config" / "loginusers.vdf"
    path.parent.mkdir(exist_ok=True)
    steam_id = str(steam_paths.STEAM_ID64_BASE + int(account))
    path.write_text(vdf.dumps({"users": {steam_id: {"MostRecent": "1"}}}), encoding="utf-8")


def test_enabling_writes_only_the_active_profile_and_disabling_covers_all(tmp_path, share, steam_state):
    wrapper = luna.luna_wrapper_path()
    root = _root(tmp_path / "Steam", "-a", accounts=("10001", "10002"))
    _log_in(root, "10002")

    assert slo.apply_luna_launch_option(APP, True, wrapper_path=wrapper, steam_root=root)["success"] is True
    assert (_options(root, "10001"), _options(root, "10002")) == ("-a", f'"{wrapper}" %command% -a')

    _log_in(root, "10001")
    assert slo.apply_luna_launch_option(APP, False, wrapper_path=wrapper, steam_root=root)["success"] is True
    assert _options(root, "10002") == "%command% -a"


def test_enabling_without_a_known_account_writes_nothing(tmp_path, share, steam_state):
    root = _root(tmp_path / "Steam", accounts=("10001", "10002"))
    result = slo.apply_luna_launch_option(APP, True, wrapper_path=luna.luna_wrapper_path(), steam_root=root)
    assert result["success"] is False and "which Steam account" in result["message"]
    assert _options(root, "10001") == _options(root, "10002") == ""
