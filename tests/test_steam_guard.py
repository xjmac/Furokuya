"""Steam config files are never written while Steam runs (H4: A2-H1, A5-M1).

Owner decision D3: Desktop Mode refuses with an "Exit Steam and apply" choice;
Game Mode queues the change (applied by the Decky plugin through SteamClient, or
pending until Steam is closed); installer scripts print advice and skip.

The running Steam client is faked with a ``steam.pid`` in the test HOME and a
process tree under tmp_path (``steam_guard.PROC_ROOT``). Ported from the audit
repro tests (test_verify_launch_options.py, "steam running") and inverted.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import vdf

from furokuya import steam_guard
from furokuya import steam_launch_options as slo
from furokuya.ipc_service import IPCServer, FurokuyaClient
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


# ------------------------------------------------------------------ Decky plugin contract


def _start_server(tmp_path, service):
    sock_path = tmp_path / "plugin.sock"
    server = IPCServer(service=service, socket_path=sock_path)
    server.start(background=True)
    deadline = time.monotonic() + 2
    while not sock_path.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    return server, FurokuyaClient(socket_path=sock_path)


class FakePlugin:
    """Stands in for the Decky plugin: a SteamClient that records calls."""

    def __init__(self, client: FurokuyaClient, capabilities, *, fail: bool = False):
        self.client = client
        self.capabilities = capabilities
        self.fail = fail
        self.launch_options = {"900001": "-windowed"}
        self.calls: list = []

    def sync(self) -> list:
        self.client.steam_client_hello(self.capabilities, plugin_version="test")
        results = []
        for change in self.client.steam_changes_list()["changes"]:
            if self.fail:
                results.append(self.client.steam_change_done(change["id"], False, "SteamClient unavailable"))
                continue
            if change["kind"] == "luna_option":
                computed = self.client.steam_launch_options_compute(
                    self.launch_options.get(change["app_id"], ""), change["wrapper_path"], change["enabled"]
                )["launch_options"]
                self.calls.append(("SetAppLaunchOptions", change["app_id"], computed))
                self.launch_options[change["app_id"]] = computed
            results.append(self.client.steam_change_done(change["id"], True))
        return results


def test_plugin_applies_queued_change_through_steam_client(luna_share, tmp_path):
    service = MagicMock()
    service.steam_scanner.get_steam_root.return_value = None
    entry = steam_guard.queue_change(
        {"kind": "luna_option", "app_id": "900001", "enabled": True, "wrapper_path": "/home/user/luna-launch"}
    )
    steam_guard.queue_change({"kind": "clear_luna", "wrapper_path": "/home/user/luna-launch"})
    server, client = _start_server(tmp_path, service)
    try:
        assert steam_guard.plugin_can_apply("luna_option") is False
        plugin = FakePlugin(client, ["luna_option", "unknown_kind"])
        results = plugin.sync()
        assert results == [{"id": entry["id"], "status": "applied"}]
        assert plugin.calls == [("SetAppLaunchOptions", "900001", '"/home/user/luna-launch" %command% -windowed')]
        assert steam_guard.plugin_capabilities() == ["luna_option"]
        # The kind the plugin cannot do stays pending for the Steam-closed path.
        status = client.steam_changes_status()
        assert [c["kind"] for c in status["changes"]] == ["clear_luna"]
        assert status["label"] == "pending until Steam is closed"
    finally:
        server.stop()


def test_plugin_failure_falls_back_to_pending_queue(luna_share, tmp_path):
    service = MagicMock()
    entry = steam_guard.queue_change(
        {"kind": "luna_option", "app_id": "900001", "enabled": False, "wrapper_path": "/home/user/luna-launch"}
    )
    server, client = _start_server(tmp_path, service)
    try:
        results = FakePlugin(client, ["luna_option"], fail=True).sync()
        assert results == [{"id": entry["id"], "status": "pending", "label": "pending until Steam is closed"}]
        assert client.steam_changes_list()["changes"] == [], "a failed change is not offered again"
        pending = steam_guard.load_pending()
        assert pending[0]["plugin_failed"] is True
        assert pending[0]["plugin_error"] == "SteamClient unavailable"
        assert client.steam_change_done("missing-id", True) == {"id": "missing-id", "status": "missing"}
    finally:
        server.stop()


def test_plugin_hello_rules(luna_share, tmp_path):
    server, client = _start_server(tmp_path, MagicMock())
    try:
        with pytest.raises(RuntimeError, match="capabilities"):
            client.call("steam_client_hello", {"capabilities": "luna_option"})
        with pytest.raises(RuntimeError, match="wrapper_path"):
            client.call("steam_launch_options_compute", {"current": ""})
        hello = client.steam_client_hello(["remove_shortcut"])
        assert hello == {"protocol": 1, "accepted": ["remove_shortcut"], "pending": 0}
    finally:
        server.stop()
    assert steam_guard.plugin_can_apply("remove_shortcut") is True
    later = time.time() + steam_guard.PLUGIN_FRESH_SECONDS + 1
    assert steam_guard.plugin_capabilities(clock=lambda: later) == [], "a silent plugin counts as gone"


def test_daemon_start_applies_pending_changes_with_steam_closed(fake_proc, luna_share, tmp_path):
    from furokuya.ipc_service import FurokuyaService

    steam_root = tmp_path / "Steam"
    wrapper = "/home/user/luna-launch"
    cfg = _localconfig(steam_root / "userdata" / "10001", f'"{wrapper}" %command%')
    steam_guard.queue_change({"kind": "clear_luna", "wrapper_path": wrapper})
    cm = MagicMock()
    cm.config = {"mode": "local", "local_path": str(tmp_path / "patches")}
    service = FurokuyaService(config_manager=cm)
    service.steam_scanner = SimpleNamespace(get_steam_root=lambda: steam_root)

    server, client = _start_server(tmp_path, service)
    try:
        jobs = client.list_jobs()
        assert [job["method"] for job in jobs] == ["steam_changes_apply"]
        done = client.wait_job(jobs[0]["job_id"], timeout=5)
        assert done["status"] == "succeeded"
        assert len(done["result"]["applied"]) == 1
        assert _options(cfg) == ""
    finally:
        server.stop()
