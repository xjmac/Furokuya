"""Steam files, Proton prefixes and big installs are read and written off the Tk thread.

Covers the game page (Luna row, hero search, Restore via Steam confirm), the
launch-option toggle write, the Luna launch while VNPM waits for Steam, the
launch-option read cache and the stored protontricks-launch command.
Placeholders only: app id 900001, "Sample VN", Steam user 10001, tmp_path.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import vdf

from vnpatchmanager import luna, steam_launch_options

APP_ID = "900001"


@pytest.fixture
def luna_share(tmp_path, monkeypatch):
    share = tmp_path / "vnpm-share"
    share.mkdir()
    monkeypatch.setenv("VNPM_SHARE_DIR", str(share))
    return share


@pytest.fixture(autouse=True)
def _fresh_read_cache():
    steam_launch_options.forget_read_cache()
    yield
    steam_launch_options.forget_read_cache()


def _localconfig(user_dir: Path, options: str, app_id: str = APP_ID) -> Path:
    path = user_dir / "config" / "localconfig.vdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"UserLocalConfigStore": {"Software": {"Valve": {"Steam": {"apps": {app_id: {"LaunchOptions": options}}}}}}}
    path.write_text(vdf.dumps(data, pretty=True), encoding="utf-8")
    return path


def _options(path: Path, app_id: str = APP_ID) -> str:
    data = vdf.loads(path.read_text(encoding="utf-8"))
    return data["UserLocalConfigStore"]["Software"]["Valve"]["Steam"]["apps"][app_id]["LaunchOptions"]


def _fake_luna_install(share: Path) -> None:
    exe = luna.luna_exe_path(share)
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"MZ")


def _stub(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return path


def _thread_spy(monkeypatch, owner, name, seen):
    """Wrap ``owner.name`` so each call records its thread, then runs the real code."""
    original = getattr(owner, name)

    def spy(*args, **kwargs):
        seen.append(threading.current_thread() is threading.main_thread())
        return original(*args, **kwargs)

    monkeypatch.setattr(owner, name, spy)


def _pump(root, event: threading.Event, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not event.is_set():
        assert time.monotonic() < deadline, "background check never finished"
        root.update()
        time.sleep(0.01)
    root.update()


def _root(steam_root: Path):
    import customtkinter as ctk

    root = ctk.CTk()
    root.withdraw()
    root.held = lambda: "keys"
    root.cover_manager = MagicMock()
    root.repo = MagicMock()
    root.repo.available_patches = {}
    root.steam_scanner = SimpleNamespace(get_steam_root=lambda: steam_root)
    root.run_luna_launch = MagicMock()
    root.run_luna_steam_option = MagicMock()
    return root


_STATUS = {"is_patched": True, "has_local_patch": False, "has_clean_backup": False, "is_installed": True, "vn_info": {}}


# ---------------------------------------------------------------- game page


def test_game_page_reads_launch_options_off_the_tk_thread(luna_share, tmp_path, monkeypatch):
    from vnpatchmanager.gui.views.game_detail_view import LUNA_SWITCH_CHECKING, show_game_detail_modal

    _fake_luna_install(luna_share)
    steam_root = tmp_path / "Steam"
    _localconfig(steam_root / "userdata" / "10001", f'"{luna.luna_wrapper_path()}" %command%')
    seen: list = []
    _thread_spy(monkeypatch, steam_launch_options, "read_luna_launch_option", seen)
    root = _root(steam_root)
    try:
        game = {"name": "Sample VN", "path": str(tmp_path / "game"), "steam_app_id": APP_ID}
        page = show_game_detail_modal(root, APP_ID, game, dict(_STATUS))
        # The page is drawn before Steam's files are read.
        assert page._luna_row.state.cget("text") == LUNA_SWITCH_CHECKING
        _pump(root, page.luna_state_ready)
        assert seen == [False], "launch options must be read on a worker thread"
        assert page.switch_luna_steam.get() == 1
        assert str(page.switch_luna_steam.cget("state")) == "normal"
        assert page._luna_row.state.cget("text") == ""
    finally:
        root.destroy()


def test_game_page_searches_the_steam_hero_off_the_tk_thread(tmp_path, monkeypatch):
    from PIL import Image

    from vnpatchmanager.cover_art_manager import CoverArtManager
    from vnpatchmanager.gui.views.game_detail_view import show_game_detail_modal

    steam_root = tmp_path / "Steam"
    cache = steam_root / "appcache" / "librarycache" / APP_ID
    cache.mkdir(parents=True)
    Image.new("RGB", (64, 22), (10, 20, 30)).save(cache / "library_hero.jpg")
    seen: list = []
    original = CoverArtManager.find_steam_library_hero

    def spy(*args, **kwargs):
        seen.append(threading.current_thread() is threading.main_thread())
        return original(*args, **kwargs)

    monkeypatch.setattr(CoverArtManager, "find_steam_library_hero", staticmethod(spy))
    root = _root(steam_root)
    root.cover_manager = CoverArtManager(cache_dir=tmp_path / "covers", session=MagicMock())
    try:
        game = {"name": "Sample VN", "path": str(tmp_path / "game"), "steam_app_id": APP_ID, "is_non_steam": True}
        page = show_game_detail_modal(root, APP_ID, game, dict(_STATUS))
        deadline = time.monotonic() + 10
        while not root.cover_manager.get_cached_hero_path(APP_ID).exists():
            assert time.monotonic() < deadline, "hero never copied"
            root.update()
            time.sleep(0.01)
        for _ in range(20):
            root.update()
            time.sleep(0.01)
        assert seen == [False], "Steam's library cache must be searched on a worker thread"
        assert page._banner.cget("image") is not None
        # Found once: the next page open needs no search.
        assert root.cover_manager.hero_needs_steam_lookup(APP_ID) is False
    finally:
        root.destroy()


def test_hero_found_in_the_grid_folder_is_copied_without_manager_state(tmp_path):
    import io

    from PIL import Image

    from vnpatchmanager.cover_art_manager import CoverArtManager

    steam_root = tmp_path / "Steam"
    grid = steam_root / "userdata" / "10001" / "config" / "grid"
    grid.mkdir(parents=True)
    hero = io.BytesIO()
    Image.new("RGB", (192, 62), color="navy").save(hero, format="JPEG")
    (grid / f"{APP_ID}_hero.jpg").write_bytes(hero.getvalue())
    target = tmp_path / "covers" / f"{APP_ID}_hero.jpg"
    target.parent.mkdir()

    assert CoverArtManager.find_steam_library_hero(APP_ID, steam_root, target) is True
    assert target.read_bytes() == hero.getvalue()


def test_steam_restore_confirm_measures_the_install_off_the_tk_thread(tmp_path, monkeypatch):
    from vnpatchmanager.gui.views.game_detail_view import show_game_detail_modal
    from vnpatchmanager.patch_execution import PatchExecutionEngine

    game_dir = tmp_path / "SampleVN"
    game_dir.mkdir()
    (game_dir / "game.exe").write_bytes(b"x" * 2048)
    seen: list = []
    original = PatchExecutionEngine.steam_restore_space

    def spy(*args, **kwargs):
        seen.append(threading.current_thread() is threading.main_thread())
        return original(*args, **kwargs)

    monkeypatch.setattr(PatchExecutionEngine, "steam_restore_space", staticmethod(spy))
    root = _root(tmp_path / "Steam")
    root.run_steam_restore = MagicMock()
    try:
        game = {"name": "Sample VN", "path": str(game_dir), "steam_app_id": APP_ID}
        page = show_game_detail_modal(root, APP_ID, game, dict(_STATUS))
        page._steam_restore()
        assert page.confirming is True
        assert "Measuring" in page._confirm_body_label.cget("text")
        _pump(root, page.steam_restore_measured)
        assert seen == [False], "the install must be measured on a worker thread"
        text = page._confirm_body_label.cget("text")
        assert "2.0 KB" in text and "free now" in text
        root.run_steam_restore.assert_not_called()
        page._accept_confirm()
        root.run_steam_restore.assert_called_once()
    finally:
        root.destroy()


def test_measurement_after_the_confirm_closed_changes_nothing(tmp_path):
    from vnpatchmanager.gui.views.game_detail_view import show_game_detail_modal

    game_dir = tmp_path / "SampleVN"
    game_dir.mkdir()
    root = _root(tmp_path / "Steam")
    root.run_steam_restore = MagicMock()
    try:
        game = {"name": "Sample VN", "path": str(game_dir), "steam_app_id": APP_ID}
        page = show_game_detail_modal(root, APP_ID, game, dict(_STATUS))
        page._steam_restore()
        page._close_confirm()
        page._reapply()
        _pump(root, page.steam_restore_measured)
        assert page.confirming is True
        assert page._confirm_body_label is None
        root.run_steam_restore.assert_not_called()
    finally:
        root.destroy()


# ------------------------------------------------------------ app actions


def _fake_app(steam_root: Path) -> SimpleNamespace:
    from vnpatchmanager.gui.app_window import VNPatchManagerApp

    queued: list = []
    fake = SimpleNamespace(
        _mutation_in_flight=False,
        _rescan_pending=False,
        _steam_gate_busy=False,
        lbl_status=MagicMock(),
        steam_scanner=SimpleNamespace(get_steam_root=lambda: steam_root),
        run_on_main_thread=queued.append,
        queued=queued,
    )
    # The real single-flight worker start, not an inline stand-in.
    fake._start_mutation = lambda task: VNPatchManagerApp._start_mutation(fake, task)
    return fake


def _drain(fake, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not fake.queued:
        assert time.monotonic() < deadline, "worker never reported back"
        time.sleep(0.01)
    while fake.queued:
        fake.queued.pop(0)()


def test_launch_option_toggle_writes_on_a_worker_thread(luna_share, tmp_path, monkeypatch):
    from vnpatchmanager import steam_guard
    from vnpatchmanager.gui import app_window
    from vnpatchmanager.gui.app_window import VNPatchManagerApp

    monkeypatch.setattr(steam_guard, "PROC_ROOT", tmp_path / "proc")
    _fake_luna_install(luna_share)
    steam_root = tmp_path / "Steam"
    cfg = _localconfig(steam_root / "userdata" / "10001", "")
    seen: list = []
    _thread_spy(monkeypatch, steam_launch_options, "apply_luna_launch_option", seen)
    monkeypatch.setattr(app_window.dialogs, "notify", MagicMock())
    fake = _fake_app(steam_root)

    VNPatchManagerApp.run_luna_steam_option(fake, APP_ID, {"name": "Sample VN"}, True)
    _drain(fake)

    assert seen == [False], "localconfig.vdf must be written on a worker thread"
    assert _options(cfg) == f'"{luna.luna_wrapper_path()}" %command%'
    assert fake.lbl_status.configure.call_args.kwargs["text"]
    assert fake._mutation_in_flight is False
    app_window.dialogs.notify.assert_not_called()


def test_luna_launch_is_refused_while_vnpm_waits_for_steam(luna_share, tmp_path, monkeypatch):
    from vnpatchmanager.gui.action_state import WAITING_FOR_STEAM_MESSAGE
    from vnpatchmanager.gui.app_window import VNPatchManagerApp

    _fake_luna_install(luna_share)
    launches: list = []
    monkeypatch.setattr(luna, "launch_disabled_reason", lambda *a, **k: "")
    monkeypatch.setattr(
        luna, "launch_game_with_luna", lambda app_id, data, **k: launches.append((threading.current_thread() is threading.main_thread(), app_id))
    )
    fake = _fake_app(tmp_path / "Steam")
    game = {"name": "Sample VN", "steam_app_id": APP_ID}

    fake._steam_gate_busy = True
    VNPatchManagerApp.run_luna_launch(fake, APP_ID, game)
    time.sleep(0.2)
    assert launches == []
    assert fake.lbl_status.configure.call_args.kwargs["text"] == WAITING_FOR_STEAM_MESSAGE

    # Allowed again once the wait has ended or was cancelled, and off the Tk thread.
    fake._steam_gate_busy = False
    VNPatchManagerApp.run_luna_launch(fake, APP_ID, game)
    _drain(fake)
    assert launches == [(False, APP_ID)]
    assert "Launching Sample VN" in fake.lbl_status.configure.call_args.kwargs["text"]


# ---------------------------------------------------------- read cache


def test_launch_option_reads_parse_localconfig_only_after_it_changed(tmp_path, monkeypatch):
    steam_root = tmp_path / "Steam"
    wrapper = Path("/home/user/.local/share/vnpm/bin/luna-launch")
    cfg = _localconfig(steam_root / "userdata" / "10001", f'"{wrapper}" %command%')
    parses: list = []
    original = steam_launch_options._parse_localconfig
    monkeypatch.setattr(steam_launch_options, "_parse_localconfig", lambda raw: parses.append(1) or original(raw))

    read = steam_launch_options.read_luna_launch_option
    assert read(APP_ID, wrapper_path=wrapper, steam_root=steam_root) is True
    assert read(APP_ID, wrapper_path=wrapper, steam_root=steam_root) is True
    assert len(parses) == 1

    # Steam (or VNPM) rewrote the file: it is parsed again.
    assert _localconfig(steam_root / "userdata" / "10001", "%command% -windowed") == cfg
    assert read(APP_ID, wrapper_path=wrapper, steam_root=steam_root) is False
    assert len(parses) == 2


# -------------------------------------------------- stored protontricks


def test_found_protontricks_is_stored_and_used_by_the_wrapper(luna_share, tmp_path, monkeypatch):
    home = tmp_path / "home" / "user"
    home.mkdir(parents=True)
    custom = tmp_path / "custom-bin"
    record = tmp_path / "started.txt"
    tool = _stub(custom / "protontricks-launch", f'#!/bin/sh\necho "$*" > "{record}"\n')
    monkeypatch.setenv("HOME", str(home))
    # Only the window's PATH has the custom folder.
    monkeypatch.setenv("PATH", str(custom))
    monkeypatch.setattr(luna, "FLATPAK_SYSTEM_DIRS", (tmp_path / "var-lib-flatpak",))

    found = luna.remember_protontricks_command()
    assert found == ("PATH", [str(tool)])
    assert luna.protontricks_store_path().read_text(encoding="utf-8") == f"{tool}\n"
    assert luna.stored_protontricks_command() == [str(tool)]

    # Steam starts the wrapper with a PATH that lacks the custom folder.
    result = _run_wrapper(tmp_path, home, luna_share)
    assert result.returncode == 0, result.stderr
    assert record.read_text(encoding="utf-8").startswith(f"--appid {APP_ID} ")


def _run_wrapper(tmp_path: Path, home: Path, share: Path):
    """Run luna-launch the way Steam does, with a PATH holding only basic tools."""
    path_dir = tmp_path / "steam-path"
    if not path_dir.exists():
        path_dir.mkdir()
        for name in ("bash", "cat", "date", "dirname", "env", "kill", "mkdir", "pgrep", "pkill", "sleep", "basename", "sh"):
            real = shutil.which(name, path=os.defpath + ":/usr/bin:/bin")
            if real:
                os.symlink(real, path_dir / name)
    if not luna.luna_exe_path(share).exists():
        _fake_luna_install(share)
    wrapper = luna.write_wrapper(share)
    game = _stub(tmp_path / "game", "#!/bin/sh\nsleep 2\n")
    env = {
        "PATH": str(path_dir),
        "HOME": str(home),
        "LUNA_DELAY": "0",
        "LUNA_EXE": str(luna.luna_exe_path(share)),
        "VNPM_SHARE_DIR": str(share),
        "STEAM_COMPAT_DATA_PATH": str(tmp_path / "compat" / APP_ID),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
    }
    return subprocess.run(["bash", str(wrapper), str(game)], env=env, capture_output=True, text=True, timeout=30)


def test_stored_protontricks_that_is_gone_falls_back_to_a_runtime_lookup(luna_share, tmp_path, monkeypatch):
    home = tmp_path / "home" / "user"
    home.mkdir(parents=True)
    path_dir = tmp_path / "pathbin"
    path_dir.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(path_dir))
    monkeypatch.setattr(luna, "FLATPAK_SYSTEM_DIRS", (tmp_path / "var-lib-flatpak",))
    gone = tmp_path / "removed-bin" / "protontricks-launch"
    luna.protontricks_store_path().write_text(f"{gone}\n", encoding="utf-8")

    assert luna.stored_protontricks_command() is None
    assert luna.protontricks_launch_command() is None
    record = tmp_path / "started.txt"
    local = _stub(home / ".local" / "bin" / "protontricks-launch", f'#!/bin/sh\necho "$*" > "{record}"\n')
    assert luna.protontricks_launch_command() == ("~/.local/bin", [str(local)])

    # The wrapper skips the stored program that is gone and looks it up itself.
    result = _run_wrapper(tmp_path, home, luna_share)
    assert result.returncode == 0, result.stderr
    assert record.read_text(encoding="utf-8").startswith(f"--appid {APP_ID} ")

    luna.remember_protontricks_command()
    assert luna.stored_protontricks_command() == [str(local)]
