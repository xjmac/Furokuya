"""Furokuya on a Steam Deck: the background service as a user service, what a
refused restore offers, and SMB connection reset after a failure or a long gap.

Everything runs under tmp_path. The service install/remove functions are cut
out of install.sh/uninstall.sh by their markers and run with a stub systemctl;
the scripts themselves are never run.
"""

import re
import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from furokuya import patch_repository, steam_guard
from furokuya.backup_manager import BackupManager
from furokuya.config_manager import ConfigManager
from furokuya.service import BUILD_MISMATCH_ERROR_CODE, STEAM_RESTORE_LEFTOVERS_WARNING, FurokuyaService
from furokuya.patch_execution import STEAM_VALIDATE_STARTED_MESSAGE, PatchExecutionEngine
from furokuya.patch_repository import PatchRepository

ROOT = Path(__file__).resolve().parents[1]
INSTALL = (ROOT / "install.sh").read_text(encoding="utf-8")
UNINSTALL = (ROOT / "uninstall.sh").read_text(encoding="utf-8")


# ------------------------------------------------------------ user service


def _tool_bin(tmp_path, with_systemctl=True):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for tool in ("bash", "cat", "dirname", "mkdir", "rm", "sleep"):
        found = shutil.which(tool)
        assert found, tool
        (bindir / tool).symlink_to(found)
    if with_systemctl:
        stub = bindir / "systemctl"
        stub.write_text('#!/bin/bash\necho "$*" >> "$STUB_LOG"\n', encoding="utf-8")
        stub.chmod(0o755)
    return bindir


def _section(text, start, end):
    match = re.search(re.escape(start) + r"\n(.*?)" + re.escape(end), text, re.S)
    assert match, start
    return match.group(1)


def _run(tmp_path, script, bindir):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = {"HOME": str(home), "PATH": str(bindir), "STUB_LOG": str(tmp_path / "systemctl.log")}
    result = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    log = tmp_path / "systemctl.log"
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return home, result.stdout, calls


def _timeout_stop_sec(unit_text):
    match = re.search(r"^TimeoutStopSec=(\d+)$", unit_text, re.M)
    assert match
    return int(match.group(1))


def test_install_writes_and_enables_the_user_unit(tmp_path):
    func = _section(INSTALL, "# --- furokuya_user_service ---", "# --- end furokuya_user_service ---")
    launcher = "/home/user/.local/share/furokuya/bin/furokuya"
    home, out, calls = _run(tmp_path, func + f'\ninstall_furokuya_service "{launcher}"\n', _tool_bin(tmp_path))

    unit = (home / ".config" / "systemd" / "user" / "furokuya.service").read_text(encoding="utf-8")
    assert f'ExecStart="{launcher}" --daemon' in unit
    assert re.search(r"^Restart=on-failure$", unit, re.M)
    assert re.search(r"^KillMode=mixed$", unit, re.M)
    assert re.search(r"^WantedBy=default.target$", unit, re.M)
    assert "User=" not in unit  # a user unit, never root
    assert calls == [
        "--user daemon-reload",
        "--user enable furokuya.service",
        "--user --no-block restart furokuya.service",
    ]
    assert "installed as the user service" in out


HAND_STARTED_SCRIPT = r"""
export FUROKUYA_PROC_DIR="{proc}"
mkdir -p "$FUROKUYA_PROC_DIR"
fake() {{  # fake <pid> <cgroup text> <argv...>
    local pid="$1" cgroup="$2"
    shift 2
    mkdir -p "$FUROKUYA_PROC_DIR/$pid"
    printf '%s\0' "$@" > "$FUROKUYA_PROC_DIR/$pid/cmdline"
    printf '%s' "$cgroup" > "$FUROKUYA_PROC_DIR/$pid/cgroup"
    printf 'HOME=%s\0' "$HOME" > "$FUROKUYA_PROC_DIR/$pid/environ"
}}
sleep 60 & hand=$!
sleep 60 & via_python=$!
sleep 60 & unit=$!
sleep 60 & other_tool=$!
sleep 60 & not_daemon=$!
sleep 60 & starting=$!
fake "$hand" "0::/user.slice/app.slice" "{launcher}" --daemon
fake "$via_python" "0::/user.slice/app.slice" python3 -m furokuya --daemon
fake "$unit" "0::/user.slice/user@1000.service/app.slice/furokuya.service" "{launcher}" --daemon
fake "$other_tool" "0::/user.slice" /usr/bin/other-tool --daemon
fake "$not_daemon" "0::/user.slice" "{launcher}" --version
fake "$starting" "0::/user.slice" "{launcher}" --daemon
: > "$FUROKUYA_PROC_DIR/$starting/environ"
stop_hand_started_daemon "{launcher}"
for name in hand via_python unit other_tool not_daemon starting; do
    if kill -0 "${{!name}}" 2>/dev/null; then echo "alive $name"; else echo "stopped $name"; fi
done
kill "$unit" "$other_tool" "$not_daemon" "$starting" 2>/dev/null
"""


def test_install_stops_only_a_hand_started_furokuya_daemon(tmp_path):
    func = _section(INSTALL, "# --- furokuya_user_service ---", "# --- end furokuya_user_service ---")
    launcher = "/home/user/.local/share/furokuya/bin/furokuya"
    script = func + HAND_STARTED_SCRIPT.format(proc=tmp_path / "proc", launcher=launcher)
    _home, out, calls = _run(tmp_path, script, _tool_bin(tmp_path))

    states = dict(line.split()[::-1] for line in out.splitlines() if line.startswith(("alive ", "stopped ")))
    assert states == {
        "hand": "stopped",
        "via_python": "stopped",
        "unit": "alive",  # the unit-managed daemon is left to systemd
        "other_tool": "alive",  # another program that merely takes --daemon
        "not_daemon": "alive",  # the Furokuya launcher without --daemon (the app itself)
        "starting": "alive",  # /proc does not say yet whose home it has
    }
    assert "Stopped a Furokuya daemon that was started by hand" in out
    assert calls == []


def test_install_says_nothing_when_no_hand_started_daemon_runs(tmp_path):
    func = _section(INSTALL, "# --- furokuya_user_service ---", "# --- end furokuya_user_service ---")
    script = func + f'\nFUROKUYA_PROC_DIR="{tmp_path / "empty-proc"}" stop_hand_started_daemon "/home/user/furokuya"\n'
    (tmp_path / "empty-proc").mkdir()
    _home, out, _calls = _run(tmp_path, script, _tool_bin(tmp_path))
    assert "Stopped" not in out


def test_a_daemon_that_ends_meanwhile_does_not_stop_the_installation(tmp_path):
    func = _section(INSTALL, "# --- furokuya_user_service ---", "# --- end furokuya_user_service ---")
    launcher = "/home/user/.local/share/furokuya/bin/furokuya"
    entry = tmp_path / "proc" / "123"  # its environ is gone already
    entry.mkdir(parents=True)
    (entry / "cmdline").write_bytes(f"bash\0{launcher}\0--daemon\0".encode())
    script = f'set -e\n{func}\nFUROKUYA_PROC_DIR="{tmp_path / "proc"}"\nstop_hand_started_daemon "{launcher}"\necho "went on"\n'
    _home, out, _calls = _run(tmp_path, script, _tool_bin(tmp_path))
    assert out == "went on\n"


def test_install_stops_the_hand_started_daemon_before_restarting_the_unit():
    func = _section(INSTALL, "# --- furokuya_user_service ---", "# --- end furokuya_user_service ---")
    body = func[func.index("install_furokuya_service() {"):]
    assert body.index("stop_hand_started_daemon") < body.index("systemctl --user daemon-reload")


def test_systemd_waits_longer_for_it_than_a_change_waits_for_another_one():
    func = _section(INSTALL, "# --- furokuya_user_service ---", "# --- end furokuya_user_service ---")
    assert _timeout_stop_sec(func) >= 2 * steam_guard.WRITER_WAIT_SECONDS


def test_install_without_systemctl_keeps_going(tmp_path):
    func = _section(INSTALL, "# --- furokuya_user_service ---", "# --- end furokuya_user_service ---")
    home, out, calls = _run(
        tmp_path, func + '\ninstall_furokuya_service "/home/user/furokuya"\necho DONE\n',
        _tool_bin(tmp_path, with_systemctl=False),
    )
    assert "systemctl not found" in out and "DONE" in out
    assert calls == []


def test_uninstall_stops_disables_and_removes_the_unit(tmp_path):
    func = _section(UNINSTALL, "# --- furokuya_user_service_remove ---", "# --- end furokuya_user_service_remove ---")
    home = tmp_path / "home"
    unit = home / ".config" / "systemd" / "user" / "furokuya.service"
    unit.parent.mkdir(parents=True)
    unit.write_text("[Unit]\n", encoding="utf-8")

    _home, out, calls = _run(tmp_path, func + "\nremove_furokuya_service\n", _tool_bin(tmp_path))

    assert not unit.exists()
    assert calls == ["--user disable --now furokuya.service", "--user daemon-reload"]
    assert "Removed the user service" in out


def test_uninstall_runs_service_removal_before_deleting_files():
    call = UNINSTALL.index("\nremove_furokuya_service\n")
    assert call < UNINSTALL.index('rm -rf "${INSTALL_DIR}"')


# ------------------------------------------------------------ build mismatch actions


def _steam_game(tmp_path, build):
    steamapps = tmp_path / "Library" / "steamapps"
    game = steamapps / "common" / "SampleVN"
    game.mkdir(parents=True, exist_ok=True)
    (game / "game.exe").write_bytes(b"EXE-" + build.encode())
    (steamapps / "appmanifest_900001.acf").write_text(
        '"AppState"\n{\n\t"appid"\t\t"900001"\n\t"name"\t\t"Sample VN"\n'
        f'\t"installdir"\t\t"SampleVN"\n\t"buildid"\t\t"{build}"\n}}\n',
        encoding="utf-8",
    )
    return game


def test_build_mismatch_result_offers_both_restores_with_a_confirm(tmp_path):
    game = _steam_game(tmp_path, "111")
    BackupManager.create_backup(game, "900001", "Sample VN")
    _steam_game(tmp_path, "222")
    service = FurokuyaService.__new__(FurokuyaService)
    game_data = {"name": "Sample VN", "path": str(game), "steam_app_id": "900001"}

    result = service.restore_backup("900001", game_data=game_data)

    assert result["error_code"] == BUILD_MISMATCH_ERROR_CODE
    actions = {a["id"]: a for a in result["actions"]}
    assert actions["restore_via_steam"]["method"] == "restore_via_steam"
    assert actions["restore_via_steam"]["params"] == {"app_id": "900001"}
    assert actions["restore_via_steam"]["recommended"] is True
    anyway = actions["restore_anyway"]
    assert anyway["method"] == "restore_backup"
    assert anyway["params"] == {"app_id": "900001", "allow_build_mismatch": True}
    assert anyway["recommended"] is False
    assert all(a["confirm"] for a in actions.values())
    assert (game / "game.exe").read_bytes() == b"EXE-222"


# ------------------------------------------------------------ Steam restore leftovers


def _steam_restore(monkeypatch, tmp_path, success, validate_started):
    def fake_engine(game_data, patch_data, log_callback=None, **_kw):
        if validate_started:
            log_callback(STEAM_VALIDATE_STARTED_MESSAGE)
        if not success:
            log_callback("Could not remove patch file: data/extra.bin")
        return success

    # Steam itself is the I/O seam here (the engine starts steam://validate).
    monkeypatch.setattr(PatchExecutionEngine, "restore_via_steam", staticmethod(fake_engine))
    game = tmp_path / "SampleVN"
    game.mkdir(exist_ok=True)
    service = FurokuyaService.__new__(FurokuyaService)
    return service.restore_via_steam(
        "900001", game_data={"name": "Sample VN", "path": str(game)}, patch_data={"actions": []}
    )


def test_steam_restore_with_leftovers_is_flagged_as_a_warning(monkeypatch, tmp_path):
    result = _steam_restore(monkeypatch, tmp_path, success=False, validate_started=True)
    assert result["success"] is False
    assert result["validate_started"] is True
    assert result["warning"] is True
    assert result["warning_code"] == STEAM_RESTORE_LEFTOVERS_WARNING
    assert result["warning_message"]
    assert any("extra.bin" in line for line in result["logs"])


def test_steam_restore_failure_before_validate_is_no_warning(monkeypatch, tmp_path):
    result = _steam_restore(monkeypatch, tmp_path, success=False, validate_started=False)
    assert result["success"] is False
    assert result["validate_started"] is False
    assert "warning" not in result


def test_steam_restore_success_has_no_warning(monkeypatch, tmp_path):
    result = _steam_restore(monkeypatch, tmp_path, success=True, validate_started=True)
    assert result["success"] is True
    assert result["validate_started"] is True
    assert "warning" not in result


# ------------------------------------------------------------ SMB session reset


@pytest.fixture
def smb_state(monkeypatch):
    """Fresh module state and a controllable clock for the SMB pool tracking."""
    monkeypatch.setattr(patch_repository, "_smb_last_used", {})
    monkeypatch.setattr(patch_repository, "_smb_failed", set())
    monkeypatch.setattr(patch_repository, "_smb_in_use", 0)
    now = {"t": 1000.0}
    monkeypatch.setattr(patch_repository, "_smb_clock", lambda: now["t"])
    return now


CFG = {"smb_server": "nas.example", "smb_share": "VNShare", "smb_username": "u", "smb_password": "p"}


def test_smb_pool_kept_while_fresh_and_reset_after_a_long_gap(smb_state):
    with patch("smbclient.register_session"), patch("smbclient.reset_connection_cache") as reset:
        patch_repository.register_smb_session(CFG)
        smb_state["t"] += 60
        patch_repository.register_smb_session(CFG)
        assert reset.call_count == 0

        # A suspend or a long idle period: the pooled connection may be dead.
        smb_state["t"] += patch_repository.SMB_IDLE_RESET_SECONDS + 1
        patch_repository.register_smb_session(CFG)
        assert reset.call_count == 1


def test_smb_pool_reset_after_a_failed_call(smb_state):
    with patch("smbclient.register_session"), patch("smbclient.reset_connection_cache") as reset:
        with pytest.raises(OSError):
            with patch_repository.smb_session(CFG):
                raise OSError("connection reset by peer")
        assert reset.call_count == 0
        patch_repository.register_smb_session(CFG)
        assert reset.call_count == 1
        # The failure is forgotten once a fresh pool was opened.
        patch_repository.register_smb_session(CFG)
        assert reset.call_count == 1


def test_smb_pool_reset_after_a_failed_login(smb_state):
    with patch("smbclient.register_session", side_effect=[OSError("host down"), None]), \
            patch("smbclient.reset_connection_cache") as reset:
        with pytest.raises(OSError):
            patch_repository.register_smb_session(CFG)
        patch_repository.register_smb_session(CFG)
        assert reset.call_count == 1


def test_smb_pool_not_reset_while_another_transfer_uses_it(smb_state):
    patch_repository.mark_smb_session_failed("nas.example")
    with patch("smbclient.register_session"), patch("smbclient.reset_connection_cache") as reset:
        with patch_repository.smb_session(CFG):
            # A second caller (e.g. a scan while an apply copies) must not
            # close the connection under the first.
            patch_repository.register_smb_session(CFG)
        assert reset.call_count == 1  # only the outer session's reset ran
        assert "nas.example" not in patch_repository._smb_failed


def test_smb_scan_with_unlistable_folders_starts_fresh_next_time(smb_state, temp_config_dir):
    cm = ConfigManager()
    cm.config.update(mode="smb", **CFG)
    repo = PatchRepository(cm)
    with patch("smbclient.register_session"), patch("smbclient.reset_connection_cache") as reset, \
            patch("smbclient.listdir", side_effect=OSError(104, "connection reset")):
        repo.refresh_patches()
        assert reset.call_count == 0
        repo.refresh_patches()
        assert reset.call_count == 1
