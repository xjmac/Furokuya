"""LunaTranslator removal never leaves a dead wrapper in Steam launch options.

Covers A1-H1 / A2-H2 / A5-H3 (removal and uninstall) and A2-M7 (clear reports
errors). Ported from the audit repro tests and inverted to assert the fix.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import vdf

from vnpatchmanager import luna
from vnpatchmanager import steam_launch_options as slo
from vnpatchmanager.shortcuts_vdf import load_shortcuts_vdf, write_shortcuts_vdf

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture
def luna_share(tmp_path, monkeypatch):
    share = tmp_path / "vnpm-share"
    share.mkdir()
    monkeypatch.setenv("VNPM_SHARE_DIR", str(share))
    return share


def _localconfig(user_dir: Path, options: str, app_id: str = "900001") -> Path:
    path = user_dir / "config" / "localconfig.vdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "UserLocalConfigStore": {
            "Software": {"Valve": {"Steam": {"apps": {app_id: {"LaunchOptions": options}}}}}
        }
    }
    path.write_text(vdf.dumps(data, pretty=True), encoding="utf-8")
    return path


def _options(path: Path, app_id: str = "900001") -> str:
    data = vdf.loads(path.read_text(encoding="utf-8"))
    return data["UserLocalConfigStore"]["Software"]["Valve"]["Steam"]["apps"][app_id]["LaunchOptions"]


def _shortcuts(user_dir: Path, options: str) -> Path:
    path = user_dir / "config" / "shortcuts.vdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    write_shortcuts_vdf(path, {"shortcuts": {"0": {
        "appid": -12345, "AppName": "Sample VN", "Exe": '"/home/user/vn/game.exe"',
        "LaunchOptions": options,
    }}})
    return path


def _fake_luna_install(share: Path) -> None:
    exe = luna.luna_exe_path(share)
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"MZ")
    uc = luna.luna_userconfig_path(share) / "config.json"
    uc.parent.mkdir(parents=True)
    uc.write_text("{}")


def _fake_app(steam_root: Path, *, busy: bool = False) -> SimpleNamespace:
    fake = SimpleNamespace(
        _mutation_in_flight=busy,
        lbl_status=MagicMock(),
        progress_bar=MagicMock(),
        steam_scanner=SimpleNamespace(get_steam_root=lambda: steam_root),
        config_manager=MagicMock(config={}),
        _stop_progress=lambda: None,
        _refresh_luna_settings=lambda: None,
        run_on_main_thread=lambda fn: fn(),
    )
    fake._start_mutation = lambda task: task()
    return fake


def _run_through_wrapper(wrapper: Path, command: str) -> int:
    """What Steam does with the option: "<wrapper>" <game command>."""
    proc = subprocess.run(["bash", "-c", f'"{wrapper}" {command}'], capture_output=True, text=True)
    return proc.returncode


# ------------------------------------------------------------ removal (A1-H1 / A2-H2)


def test_remove_luna_clears_launch_options_and_leaves_stub(luna_share, tmp_path, monkeypatch):
    from vnpatchmanager.gui import app_window as app_window_mod
    from vnpatchmanager.gui.app_window import VNPatchManagerApp

    _fake_luna_install(luna_share)
    wrapper = luna.write_wrapper()
    steam_root = tmp_path / "Steam"
    user = steam_root / "userdata" / "10001"
    cfg = _localconfig(user, f'PROTON_LOG=1 "{wrapper}" %command% -windowed')
    shortcuts = _shortcuts(user, f'"{wrapper}" %command%')
    errors = []
    monkeypatch.setattr(app_window_mod.dialogs, "notify", lambda app, title, body, **k: errors.append((title, body)))

    fake = _fake_app(steam_root)
    VNPatchManagerApp.run_luna_remove(fake, wipe_userconfig=False)

    assert _options(cfg) == "PROTON_LOG=1 %command% -windowed"
    assert load_shortcuts_vdf(shortcuts)["shortcuts"]["0"]["LaunchOptions"] == ""
    assert not errors
    assert not luna.luna_is_installed()
    # The wrapper is now a passthrough stub, so any option Steam restores still launches.
    assert wrapper.read_text(encoding="utf-8") == luna.PASSTHROUGH_SCRIPT
    assert _run_through_wrapper(wrapper, "true") == 0
    assert _run_through_wrapper(wrapper, "sh -c 'exit 3'") == 3
    status = fake.lbl_status.configure.call_args.kwargs["text"]
    assert "2 Steam file(s)" in status


def test_remove_luna_reports_clear_errors_and_keeps_games_launching(luna_share, tmp_path, monkeypatch):
    from vnpatchmanager.gui import app_window as app_window_mod
    from vnpatchmanager.gui.app_window import VNPatchManagerApp

    _fake_luna_install(luna_share)
    wrapper = luna.write_wrapper()
    steam_root = tmp_path / "Steam"
    user = steam_root / "userdata" / "10001"
    cfg = _localconfig(user, f'"{wrapper}" %command%')

    def boom(path, text, **_options):
        raise OSError("disk full")

    monkeypatch.setattr(slo, "_atomic_write_text", boom)
    errors = []
    monkeypatch.setattr(app_window_mod.dialogs, "notify", lambda app, title, body, **k: errors.append((title, body)))

    fake = _fake_app(steam_root)
    VNPatchManagerApp.run_luna_remove(fake, wipe_userconfig=False)

    assert errors, "a failed clear must be reported"
    assert "disk full" in errors[0][1]
    assert "could not be cleared" in fake.lbl_status.configure.call_args.kwargs["text"]
    assert str(wrapper) in _options(cfg)
    assert _run_through_wrapper(wrapper, "true") == 0


def test_remove_prompt_always_clears_launch_options(monkeypatch):
    from vnpatchmanager.gui import settings_tab
    from vnpatchmanager.gui.settings_tab import SettingsTabMixin

    titles = []

    def confirm(app, title, body, on_answer, **kw):
        titles.append(title)
        on_answer(True)  # confirm removal

    def choose(app, title, body, options, on_choice, **kw):
        titles.append(title)
        on_choice(options[0][1])  # first choice: keep LunaTranslator's settings

    monkeypatch.setattr(settings_tab.dialogs, "confirm", confirm)
    monkeypatch.setattr(settings_tab.dialogs, "choose", choose)
    captured = {}
    fake = SimpleNamespace(
        _mutation_in_flight=False,
        run_luna_remove=lambda **kw: captured.update(kw),
    )
    fake._luna_busy = lambda: False
    SettingsTabMixin._luna_remove_clicked(fake)

    assert "Clear Steam launch options?" not in titles
    assert captured == {"wipe_userconfig": False}


# ------------------------------------------------------------ per-game switch without Luna


def test_game_page_reads_and_strips_leftover_option_without_luna(luna_share, tmp_path, monkeypatch):
    from vnpatchmanager.gui import app_window as app_window_mod
    from vnpatchmanager.gui.app_window import VNPatchManagerApp
    from vnpatchmanager.gui.views.game_detail_view import GamePage

    wrapper = luna.luna_wrapper_path()
    assert not luna.luna_is_installed()
    steam_root = tmp_path / "Steam"
    user = steam_root / "userdata" / "10001"
    cfg = _localconfig(user, f'"{wrapper}" %command% -windowed')
    fake = _fake_app(steam_root)

    page = SimpleNamespace(app_id="900001", game_data={}, parent=fake)
    page._luna_is_installed = lambda: GamePage._luna_is_installed(page)
    assert GamePage._luna_option_enabled(page) is True

    shown = []
    monkeypatch.setattr(app_window_mod.dialogs, "notify", lambda *a, **k: shown.append(a))
    VNPatchManagerApp.run_luna_steam_option(fake, "900001", {}, False)

    assert not shown
    assert _options(cfg) == "%command% -windowed"
    assert GamePage._luna_option_enabled(page) is False


def test_enable_option_without_luna_is_refused(luna_share, tmp_path, monkeypatch):
    from vnpatchmanager.gui import app_window as app_window_mod
    from vnpatchmanager.gui.app_window import VNPatchManagerApp

    steam_root = tmp_path / "Steam"
    cfg = _localconfig(steam_root / "userdata" / "10001", "")
    shown = []
    monkeypatch.setattr(app_window_mod.dialogs, "notify", lambda *a, **k: shown.append(a))
    VNPatchManagerApp.run_luna_steam_option(_fake_app(steam_root), "900001", {}, True)
    assert shown
    assert _options(cfg) == ""


def test_luna_steam_option_waits_for_running_mutation(luna_share, tmp_path):
    from vnpatchmanager.gui.app_window import VNPatchManagerApp

    _fake_luna_install(luna_share)
    steam_root = tmp_path / "Steam"
    cfg = _localconfig(steam_root / "userdata" / "10001", "")
    fake = _fake_app(steam_root, busy=True)  # e.g. Remove LunaTranslator is running
    VNPatchManagerApp.run_luna_steam_option(fake, "900001", {}, True)
    assert _options(cfg) == ""
    assert "Another task is running" in fake.lbl_status.configure.call_args.kwargs["text"]


def test_launch_rewrites_stub_with_full_wrapper(luna_share):
    _fake_luna_install(luna_share)
    luna.write_passthrough_wrapper()
    assert not luna.wrapper_is_full()
    luna.launch_game_with_luna("900001", {}, dry_run=True)
    assert luna.wrapper_is_full()


# ------------------------------------------------------------ clear reports errors (A2-M7)


def test_clear_luna_launch_options_reports_write_failure(tmp_path, monkeypatch):
    wrapper = tmp_path / "bin" / "luna-launch"
    user = tmp_path / "userdata" / "10001"
    cfg = _localconfig(user, f'"{wrapper}" %command%')

    def boom(path, text, **_options):
        raise OSError("disk full")

    monkeypatch.setattr(slo, "_atomic_write_text", boom)
    result = slo.clear_luna_launch_options(wrapper_path=wrapper, userdata_dirs=[user])

    assert result["success"] is False
    assert result["changed"] == 0
    assert len(result["errors"]) == 1 and "disk full" in result["errors"][0]
    assert str(wrapper) in _options(cfg)


def test_clear_luna_launch_options_reports_unparseable_file(tmp_path):
    wrapper = tmp_path / "bin" / "luna-launch"
    user = tmp_path / "userdata" / "10001"
    cfg = user / "config" / "localconfig.vdf"
    cfg.parent.mkdir(parents=True)
    broken = f'"UserLocalConfigStore" {{ "x" "\\"{wrapper}\\" %command%"'
    cfg.write_text(broken, encoding="utf-8")
    shortcuts = _shortcuts(user, f'"{wrapper}" %command%')

    result = slo.clear_luna_launch_options(wrapper_path=wrapper, userdata_dirs=[user])

    assert result["success"] is False
    assert len(result["errors"]) == 1 and "localconfig.vdf" in result["errors"][0]
    assert cfg.read_text(encoding="utf-8") == broken
    # A broken localconfig.vdf does not stop the shortcuts in the same profile.
    assert result["changed"] == 1
    assert load_shortcuts_vdf(shortcuts)["shortcuts"]["0"]["LaunchOptions"] == ""


def test_clear_ignores_unparseable_file_without_wrapper(tmp_path):
    wrapper = tmp_path / "bin" / "luna-launch"
    user = tmp_path / "userdata" / "10001"
    cfg = user / "config" / "localconfig.vdf"
    cfg.parent.mkdir(parents=True)
    cfg.write_text('"UserLocalConfigStore" {', encoding="utf-8")
    result = slo.clear_luna_launch_options(wrapper_path=wrapper, userdata_dirs=[user])
    assert result == {"success": True, "changed": 0, "backups": [], "errors": []}


# ------------------------------------------------------------ uninstall (A2-H2)


def test_add_to_steam_clears_luna_launch_option(tmp_path):
    from scripts.add_to_steam import clear_luna_launch_option

    wrapper = Path("/home/user/.local/share/vnpm/bin/luna-launch")
    user = tmp_path / "userdata" / "10001"
    cfg = _localconfig(user, f'"{wrapper}" %command% -windowed')
    shortcuts = _shortcuts(user, f'"{wrapper}" %command%')

    assert clear_luna_launch_option(wrapper, userdata_dirs=[user]) is True
    assert _options(cfg) == "%command% -windowed"
    assert load_shortcuts_vdf(shortcuts)["shortcuts"]["0"]["LaunchOptions"] == ""


def _run_add_to_steam_cli(monkeypatch, *args: str) -> int:
    """Run scripts/add_to_steam.py main() with argv, returning the exit code."""
    from scripts import add_to_steam

    monkeypatch.setattr(add_to_steam.sys, "argv", ["add_to_steam.py", *args])
    with pytest.raises(SystemExit) as exc:
        add_to_steam.main()
    return int(exc.value.code or 0)


def test_clear_luna_command_line_clears_every_profile(tmp_path, monkeypatch):
    from scripts import add_to_steam

    wrapper = Path("/home/user/.local/share/vnpm/bin/luna-launch")
    users = [tmp_path / "userdata" / "10001", tmp_path / "userdata" / "10002"]
    cfgs = [_localconfig(u, f'"{wrapper}" %command% -windowed') for u in users]
    monkeypatch.setattr(add_to_steam.steam_guard, "is_steam_running", lambda **_kw: False)
    monkeypatch.setattr(add_to_steam, "find_steam_userdata_dirs", lambda all_roots=False: users)

    assert _run_add_to_steam_cli(monkeypatch, "--clear-luna", str(wrapper)) == 0
    assert [_options(c) for c in cfgs] == ["%command% -windowed"] * 2


def test_clear_luna_command_line_needs_a_wrapper_path(monkeypatch, capsys):
    assert _run_add_to_steam_cli(monkeypatch, "--clear-luna") == 1
    assert "Usage" in capsys.readouterr().out


def test_clear_luna_command_line_skips_while_steam_runs(tmp_path, monkeypatch, capsys):
    from scripts import add_to_steam

    wrapper = Path("/home/user/.local/share/vnpm/bin/luna-launch")
    user = tmp_path / "userdata" / "10001"
    cfg = _localconfig(user, f'"{wrapper}" %command%')
    monkeypatch.setattr(add_to_steam.steam_guard, "is_steam_running", lambda **_kw: True)
    monkeypatch.setattr(add_to_steam, "find_steam_userdata_dirs", lambda all_roots=False: [user])

    assert _run_add_to_steam_cli(monkeypatch, "--clear-luna", str(wrapper)) == 1
    assert str(wrapper) in _options(cfg)
    assert "Steam is running" in capsys.readouterr().out


def test_uninstall_script_clears_luna_option_and_leaves_stub():
    text = (REPO / "uninstall.sh").read_text(encoding="utf-8")
    clear = text.index("--clear-luna")
    remove = text.index('rm -rf "${INSTALL_DIR}"')
    assert clear < remove, "launch options are cleared before the wrapper is deleted"
    assert 'LUNA_WRAPPER="${INSTALL_DIR}/bin/luna-launch"' in text
    stub = text[remove:]
    # The stub the script writes is the same passthrough stub VNPM leaves.
    for line in luna.PASSTHROUGH_SCRIPT.splitlines():
        assert f"'{line}'" in stub, line
    assert 'chmod 755 "${LUNA_WRAPPER}"' in stub
    assert luna.luna_wrapper_path(Path("/home/user/.local/share/vnpm")) == Path(
        "/home/user/.local/share/vnpm/bin/luna-launch"
    )
