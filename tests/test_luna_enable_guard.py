"""When Furokuya may add the LunaTranslator option to Steam, by every route.

Routes: a change queued in Game Mode and applied later,
and the text the daemon computes for the Decky plugin.
"""

import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
import vdf

from furokuya import luna, steam_guard, steam_paths
from furokuya import steam_launch_options as slo
from furokuya.ipc_service import IPCServer

APP = "900001"


@pytest.fixture
def steam_state(monkeypatch):
    state = SimpleNamespace(running=False)
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: state.running)
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: True)
    return state


@pytest.fixture
def share(furokuya_isolation) -> Path:
    """The default share dir of the fake home, with LunaTranslator installed."""
    exe = luna.luna_exe_path()
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"MZ")
    return furokuya_isolation.share_dir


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


def test_queued_enable_is_refused_on_flatpak_steam(furokuya_isolation, share, steam_state):
    root = _flatpak_root(furokuya_isolation.home)
    _queue()
    # The daemon and the window pass the root they use; with none given the same one is resolved.
    summary = steam_guard.apply_pending_changes()
    assert summary["applied"] == [] and "Flatpak" in summary["failed"][0]["error"]
    assert _options(root) == ""


def test_daemon_does_not_compute_an_enabled_option_for_flatpak_steam(furokuya_isolation, share, steam_state):
    root = _flatpak_root(furokuya_isolation.home)
    with pytest.raises(luna.LunaError, match="Flatpak"):
        _compute(root, True)
    assert _compute(root, False, f'"{luna.luna_wrapper_path()}" %command% -a') == {"launch_options": "%command% -a"}


def test_flatpak_root_is_recognised_through_a_link(tmp_path):
    real = tmp_path / steam_paths.FLATPAK_APP / ".local" / "share" / "Steam"
    real.mkdir(parents=True)
    link = tmp_path / "steam-link"
    link.symlink_to(real)
    assert steam_paths.is_flatpak_root(real) and steam_paths.is_flatpak_root(link)
    assert not steam_paths.is_flatpak_root(tmp_path / ".local" / "share" / "Steam")
    assert not steam_paths.is_flatpak_root(None)


# ------------------------------------------------------------------ the wrapper exists first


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


def test_a_wrapper_that_cannot_be_written_is_no_half_change(tmp_path, share, steam_state, monkeypatch):
    root = _root(tmp_path / "Steam", "-a")
    monkeypatch.setattr(luna, "write_wrapper", lambda *_args: (_ for _ in ()).throw(OSError("No space left on device")))
    _queue()
    failed = steam_guard.apply_pending_changes(steam_root=root)["failed"]
    assert len(failed) == 1 and "No space left on device" in failed[0]["error"] and _options(root) == "-a"


# ------------------------------------------------------------------ whether a game has it


def test_whether_a_game_has_the_wrapper_is_read_from_steam(tmp_path, share):
    wrapper = luna.luna_wrapper_path()
    root = _root(tmp_path / "Steam", f'"{wrapper}" %command%')

    def has(app_id, own=False):
        return slo.read_luna_launch_option(app_id, wrapper_path=wrapper, is_non_steam=own, steam_root=root)

    assert has(APP) and not has("900002") and not has("no number")
    assert not has("5", own=True)  # Steam has no file with shortcuts yet
    shortcuts = {"shortcuts": {
        "0": {"appid": 5, "AppName": "A", "LaunchOptions": f'"{wrapper}" %command%'}, "1": {"appid": 6, "AppName": "B", "LaunchOptions": ""},
    }}
    file = root / "userdata" / "10001" / "config" / "shortcuts.vdf"
    file.write_bytes(vdf.binary_dumps(shortcuts))
    assert has("5", own=True) and not has("6", own=True)
    file.write_bytes(b"damaged")
    (root / "userdata" / "10001" / "config" / "localconfig.vdf").unlink()
    slo.forget_read_cache()
    assert not has("5", own=True) and not has(APP)


def test_without_an_account_nothing_is_changed(tmp_path, share, steam_state):
    (tmp_path / "Steam" / "steamapps").mkdir(parents=True)
    result = slo.apply_luna_launch_option(APP, True, wrapper_path=luna.luna_wrapper_path(), steam_root=tmp_path / "Steam")
    assert not result["success"] and "No Steam profile" in result["message"]
