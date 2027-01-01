"""LunaTranslator removal never leaves a dead wrapper in Steam launch options.

Covers A1-H1 / A2-H2 / A5-H3 (removal and uninstall) and A2-M7 (clear reports
errors). Ported from the audit repro tests and inverted to assert the fix.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import vdf

from furokuya import luna
from furokuya import steam_launch_options as slo
from furokuya.shortcuts_vdf import load_shortcuts_vdf, write_shortcuts_vdf

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture
def luna_share(tmp_path, monkeypatch):
    share = tmp_path / "furokuya-share"
    share.mkdir()
    monkeypatch.setenv("FUROKUYA_SHARE_DIR", str(share))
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


# ------------------------------------------------------------ per-game switch without Luna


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

    wrapper = Path("/home/user/.local/share/furokuya/bin/luna-launch")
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

    wrapper = Path("/home/user/.local/share/furokuya/bin/luna-launch")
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

    wrapper = Path("/home/user/.local/share/furokuya/bin/luna-launch")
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
    # The stub the script writes is the same passthrough stub Furokuya leaves.
    for line in luna.PASSTHROUGH_SCRIPT.splitlines():
        assert f"'{line}'" in stub, line
    assert 'chmod 755 "${wrapper}"' in stub
    assert luna.luna_wrapper_path(Path("/home/user/.local/share/furokuya")) == Path(
        "/home/user/.local/share/furokuya/bin/luna-launch"
    )
