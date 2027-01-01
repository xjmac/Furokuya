"""Steam config files are never written while Steam runs (H4: A2-H1, A5-M1).

Owner decision D3: Desktop Mode refuses with an "Exit Steam and apply" choice;
Game Mode queues the change, pending until Steam is closed; installer scripts print advice and skip.

The running Steam client is faked with a ``steam.pid`` in the test HOME and a
process tree under tmp_path (``steam_guard.PROC_ROOT``). Ported from the audit
repro tests (test_verify_launch_options.py, "steam running") and inverted.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import vdf

from furokuya import steam_guard
from furokuya import steam_launch_options as slo
from furokuya.non_steam_manager import NonSteamManager

REPO = Path(__file__).resolve().parent.parent
STEAM_PID = 4242


# ------------------------------------------------------------------ fixtures


@pytest.fixture
def fake_proc(tmp_path, monkeypatch):
    proc = tmp_path / "proc"
    proc.mkdir()
    monkeypatch.setattr(steam_guard, "PROC_ROOT", proc)
    return proc


def _start_steam(proc: Path, *, pid: int = STEAM_PID, comm: str = "steam", pid_file: Path | None = None) -> Path:
    entry = proc / str(pid)
    entry.mkdir(parents=True, exist_ok=True)
    (entry / "comm").write_text(comm + "\n", encoding="utf-8")
    (entry / "cmdline").write_bytes(b"/home/user/.local/share/Steam/ubuntu12_32/" + comm.encode() + b"\0-silent\0")
    target = pid_file or Path.home() / ".steam" / "steam.pid"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(str(pid), encoding="utf-8")
    return entry


def _stop_steam(proc: Path, pid: int = STEAM_PID) -> None:
    shutil.rmtree(proc / str(pid), ignore_errors=True)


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


def _quiet_manager(steam_root: Path) -> NonSteamManager:
    return NonSteamManager(
        steam_root=steam_root,
        vndb_scanner=MagicMock(**{"get_cached_vns.return_value": {}}),
        cover_manager=MagicMock(),
    )


# ------------------------------------------------------------------ detection


def test_no_pid_file_means_steam_is_not_running(fake_proc):
    assert steam_guard.is_steam_running() is False


def test_live_steam_pid_file_means_running(fake_proc):
    _start_steam(fake_proc)
    assert steam_guard.is_steam_running() is True
    assert steam_guard.running_steam_clients() == [steam_guard.SteamClient(STEAM_PID, False)]


def test_stale_pid_file_after_steam_exit_is_ignored(fake_proc):
    _start_steam(fake_proc)
    _stop_steam(fake_proc)
    assert steam_guard.is_steam_running() is False


def test_reused_pid_of_another_program_is_ignored(fake_proc):
    _start_steam(fake_proc, comm="bash")
    assert steam_guard.is_steam_running() is False


def test_steam_sh_launcher_pid_counts_as_running(fake_proc):
    _start_steam(fake_proc, comm="steam.sh")
    assert steam_guard.is_steam_running() is True


def test_flatpak_and_steam_root_pid_files_are_checked(fake_proc, tmp_path):
    flatpak = Path.home() / ".var" / "app" / "com.valvesoftware.Steam" / ".steam" / "steam.pid"
    _start_steam(fake_proc, pid_file=flatpak)
    assert steam_guard.is_steam_running() is True
    flatpak.unlink()
    steam_root = tmp_path / "Steam"
    _start_steam(fake_proc, pid_file=steam_root / "steam.pid")
    assert steam_guard.is_steam_running() is False
    assert steam_guard.is_steam_running(steam_root=steam_root) is True


# ------------------------------------------------------------------ writers refuse (A2-H1)


def test_launch_option_write_refused_while_steam_runs(fake_proc, tmp_path):
    """Inverted from test_launch_option_write_ignores_running_steam_marker."""
    steam_root = tmp_path / "Steam"
    user = steam_root / "userdata" / "10001"
    cfg = _localconfig(user, "")
    before = cfg.read_bytes()
    _start_steam(fake_proc)
    wrapper = tmp_path / "bin" / "luna-launch"

    result = slo.apply_luna_launch_option("900001", True, wrapper_path=wrapper, steam_root=steam_root)

    assert result["success"] is False
    assert result["steam_running"] is True
    assert "Steam is running" in result["message"]
    assert cfg.read_bytes() == before
    assert list(cfg.parent.glob("*.bak")) == []

    _stop_steam(fake_proc)
    result = slo.apply_luna_launch_option("900001", True, wrapper_path=wrapper, steam_root=steam_root)
    assert result["success"] is True
    assert _options(cfg) == f'"{wrapper}" %command%'


def test_clear_refused_while_steam_runs(fake_proc, tmp_path):
    wrapper = tmp_path / "bin" / "luna-launch"
    user = tmp_path / "Steam" / "userdata" / "10001"
    cfg = _localconfig(user, f'"{wrapper}" %command%')
    _start_steam(fake_proc)

    result = slo.clear_luna_launch_options(wrapper_path=wrapper, userdata_dirs=[user])

    assert result["success"] is False
    assert result["steam_running"] is True
    assert result["changed"] == 0
    assert "Steam is running" in result["errors"][0]
    assert str(wrapper) in _options(cfg)


def test_non_steam_register_and_remove_refused_while_steam_runs(fake_proc, tmp_path):
    """Inverted from test_no_running_steam_check_in_writer_modules (behaviour, not text)."""
    steam_root = tmp_path / "Steam"
    config = steam_root / "userdata" / "10001" / "config"
    config.mkdir(parents=True)
    game = tmp_path / "SampleVN"
    game.mkdir()
    (game / "SampleVN.exe").write_bytes(b"MZ")
    mgr = _quiet_manager(steam_root)

    _start_steam(fake_proc)
    ok, message, _ = mgr.register_non_steam_game(game, "Sample VN")
    assert ok is False and "Steam is running" in message
    assert not (config / "shortcuts.vdf").exists()

    _stop_steam(fake_proc)
    ok, _, appid_32 = mgr.register_non_steam_game(game, "Sample VN")
    assert ok is True
    before = (config / "shortcuts.vdf").read_bytes()

    _start_steam(fake_proc)
    ok, message = mgr.remove_non_steam_game("Sample VN", appid_32=appid_32)
    assert ok is False and "Steam is running" in message
    assert (config / "shortcuts.vdf").read_bytes() == before


def test_installer_helper_skips_steam_steps_with_advice(fake_proc, tmp_path, capsys):
    from scripts import add_to_steam

    user = tmp_path / "Steam" / "userdata" / "10001"
    (user / "config").mkdir(parents=True)
    wrapper = Path("/home/user/.local/share/furokuya/bin/luna-launch")
    cfg = _localconfig(user, f'"{wrapper}" %command%')
    _start_steam(fake_proc)

    assert add_to_steam.register_shortcut(Path("/home/user/.local/bin/furokuya"), tmp_path, userdata_dirs=[user]) == 0
    assert not (user / "config" / "shortcuts.vdf").exists()
    assert add_to_steam.clear_luna_launch_option(wrapper, userdata_dirs=[user]) is False
    assert str(wrapper) in _options(cfg)
    assert add_to_steam.remove_shortcut() == 0
    out = capsys.readouterr().out
    assert out.count("Steam is running") == 3
    assert "Exit Steam, then run:" in out
    assert "--clear-luna" in out


def test_installer_helper_steam_running_flag(fake_proc, monkeypatch):
    from scripts import add_to_steam

    monkeypatch.setattr(sys, "argv", ["add_to_steam.py", "--steam-running"])
    with pytest.raises(SystemExit) as stopped:
        add_to_steam.main()
    assert stopped.value.code == 1
    _start_steam(fake_proc)
    with pytest.raises(SystemExit) as running:
        add_to_steam.main()
    assert running.value.code == 0


def test_uninstall_script_skips_steam_steps_while_steam_runs():
    text = (REPO / "uninstall.sh").read_text(encoding="utf-8")
    check = text.index('"${STEAM_HELPER}" --steam-running')
    assert check < text.index('"${STEAM_HELPER}" --remove')
    assert check < text.index('"${STEAM_HELPER}" --clear-luna')
    assert '[ "$STEAM_RUNNING" = false ]' in text.split("# 1. Remove Steam shortcut")[1].split("--remove")[0]
    assert '"$HAD_LUNA_WRAPPER" = true ] && [ "$STEAM_RUNNING" = false ]' in text


# ------------------------------------------------------------------ Exit Steam and apply


def _fake_steam_command(tmp_path: Path, monkeypatch, proc: Path) -> Path:
    """A ``steam`` on PATH whose -shutdown makes the fake client exit."""
    bindir = tmp_path / "fakebin"
    bindir.mkdir()
    log = tmp_path / "steam-calls.log"
    script = bindir / "steam"
    script.write_text(
        "#!/bin/sh\n"
        f'echo "$@" >> "{log}"\n'
        f'rm -rf "{proc / str(STEAM_PID)}"\n',
        encoding="utf-8",
    )
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:/usr/bin:/bin")
    return log


def test_shutdown_steam_waits_for_exit(fake_proc, tmp_path, monkeypatch):
    log = _fake_steam_command(tmp_path, monkeypatch, fake_proc)
    _start_steam(fake_proc)
    stopped, message = steam_guard.shutdown_steam(timeout=5, poll=0.01)
    assert stopped is True, message
    assert log.read_text(encoding="utf-8").strip() == "-shutdown"
    assert steam_guard.is_steam_running() is False


def test_shutdown_steam_times_out_when_steam_stays(fake_proc, tmp_path, monkeypatch):
    _start_steam(fake_proc)
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    stopped, message = steam_guard.shutdown_steam()
    assert stopped is False and "steam command" in message

    calls = []
    now = [0.0]

    def runner(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    def sleep(seconds):
        now[0] += seconds

    bindir = tmp_path / "bin2"
    bindir.mkdir()
    (bindir / "steam").write_text("#!/bin/sh\n", encoding="utf-8")
    (bindir / "steam").chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))
    stopped, message = steam_guard.shutdown_steam(timeout=3, poll=1, runner=runner, sleep=sleep, clock=lambda: now[0])
    assert stopped is False and "did not exit" in message
    assert calls == [[str(bindir / "steam"), "-shutdown"]]


# ------------------------------------------------------------------ Game Mode queue


def test_pending_changes_wait_while_steam_runs_and_failures_are_reported(fake_proc, luna_share, tmp_path):
    steam_root = tmp_path / "Steam"
    _localconfig(steam_root / "userdata" / "10001", "")
    steam_guard.queue_change({"kind": "luna_option", "app_id": "900002", "enabled": True, "wrapper_path": "/home/user/luna-launch"})
    _start_steam(fake_proc)

    summary = steam_guard.apply_pending_changes(steam_root=steam_root)
    assert summary["steam_running"] is True and summary["applied"] == [] and summary["pending"] == 1

    _stop_steam(fake_proc)
    summary = steam_guard.apply_pending_changes(steam_root=steam_root)
    assert summary["applied"] == []
    assert len(summary["failed"]) == 1 and "No existing Steam app" in summary["failed"][0]["error"]
    assert steam_guard.load_pending() == []


def test_queue_rejects_bad_changes(luna_share):
    with pytest.raises(ValueError):
        steam_guard.queue_change({"kind": "luna_option", "app_id": "abc", "wrapper_path": "/x"})
    with pytest.raises(ValueError):
        steam_guard.queue_change({"kind": "delete_everything"})
    with pytest.raises(ValueError):
        steam_guard.queue_change({"kind": "clear_luna"})
    assert steam_guard.load_pending() == []


