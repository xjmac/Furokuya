"""Luna wrapper: finding the game's own wineserver and closing only its LunaTranslator.

No real game, Steam, Proton or LunaTranslator is started. Fake processes are
symlinks to ``sleep`` named ``wineserver`` or ``LunaTranslator.exe`` under
tmp_path; fake ``steam`` and ``protontricks-launch`` scripts come first on PATH.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Dict, List, Optional

from furokuya import luna

HELPERS = (
    "proc_env_has",
    "proc_cmdline_has",
    "in_prefix",
    "find_prefix_wineserver",
    "luna_pids",
    "close_luna",
)


def _script_fn(name: str) -> str:
    match = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", luna.WRAPPER_SCRIPT, re.S | re.M)
    assert match, f"{name} missing from the wrapper script"
    return match.group(0)


def _run_helpers(tmp_path: Path, call: str, *, tag: str = "furokuya-luna-test") -> subprocess.CompletedProcess:
    body = "set -u\nLOG=/dev/null\nlog() { :; }\n" + f"LUNA_TAG={tag}\n"
    body += "".join(_script_fn(name) for name in HELPERS)
    body += call + "\n"
    script = tmp_path / "helpers.sh"
    script.write_text(body, encoding="utf-8")
    return subprocess.run(["bash", str(script)], capture_output=True, text=True, timeout=20, check=False)


def _fake_proc(bin_dir: Path, name: str, env_extra: Optional[Dict[str, str]] = None, seconds: str = "30") -> subprocess.Popen:
    bin_dir.mkdir(parents=True, exist_ok=True)
    link = bin_dir / name
    if not link.exists():
        sleep = shutil.which("sleep")
        assert sleep
        link.symlink_to(sleep)
    env = {k: v for k, v in os.environ.items() if k not in ("STEAM_COMPAT_DATA_PATH", "WINEPREFIX", "FUROKUYA_LUNA_TAG")}
    env.update(env_extra or {})
    return subprocess.Popen([str(link), seconds], env=env)


def _alive(pid: int) -> bool:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except (FileNotFoundError, ProcessLookupError):
        return False
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


def _wait_dead(pid: int, seconds: float = 5.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not _alive(pid):
            return True
        time.sleep(0.05)
    return not _alive(pid)


def _wait_env_visible(proc: subprocess.Popen, text: str) -> None:
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        try:
            if text.encode() in Path(f"/proc/{proc.pid}/environ").read_bytes():
                return
        except OSError:
            pass
        time.sleep(0.02)
    raise AssertionError(f"{text} not visible in /proc/{proc.pid}/environ")


def _stop(procs: List[subprocess.Popen]) -> None:
    for proc in procs:
        if proc.poll() is None:
            proc.kill()
        proc.wait()


def test_wrapper_finds_the_games_wineserver_from_its_environment(tmp_path):
    ours = tmp_path / "compatdata" / "900001"
    other = tmp_path / "compatdata" / "900002"
    # Proton passes the prefix in the environment; argv is just "wineserver".
    mine = _fake_proc(tmp_path / "a" / "bin", "wineserver", {"WINEPREFIX": f"{ours}/pfx"})
    time.sleep(0.2)
    newer = _fake_proc(tmp_path / "b" / "bin", "wineserver", {"STEAM_COMPAT_DATA_PATH": str(other)})
    try:
        _wait_env_visible(mine, str(ours))
        _wait_env_visible(newer, str(other))
        found = _run_helpers(tmp_path, f'find_prefix_wineserver "{ours}"')
        assert found.stdout.strip() == str(mine.pid)
        found_other = _run_helpers(tmp_path, f'find_prefix_wineserver "{other}/"')
        assert found_other.stdout.strip() == str(newer.pid)
        missing = _run_helpers(tmp_path, f'find_prefix_wineserver "{tmp_path / "compatdata" / "90000"}"')
        assert missing.returncode == 1
        assert missing.stdout.strip() == ""
    finally:
        _stop([mine, newer])


def test_wrapper_no_longer_uses_argv_grep_or_newest_wineserver():
    assert "pgrep -n wineserver" not in luna.WRAPPER_SCRIPT
    assert "pgrep -af wineserver" not in luna.WRAPPER_SCRIPT
    assert 'pkill -f "LunaTranslator' not in luna.WRAPPER_SCRIPT


def test_close_luna_closes_only_the_luna_this_wrapper_started(tmp_path):
    ours_prefix = tmp_path / "compatdata" / "900001"
    other_prefix = tmp_path / "compatdata" / "900002"
    mine = _fake_proc(tmp_path / "game1", "LunaTranslator.exe", {"FUROKUYA_LUNA_TAG": "furokuya-luna-ours"})
    others = _fake_proc(
        tmp_path / "game2",
        "LunaTranslator.exe",
        {"FUROKUYA_LUNA_TAG": "furokuya-luna-other", "STEAM_COMPAT_DATA_PATH": str(other_prefix)},
    )
    starter = _fake_proc(tmp_path / "starter", "sleep-helper")
    try:
        _wait_env_visible(mine, "furokuya-luna-ours")
        _wait_env_visible(others, "furokuya-luna-other")
        result = _run_helpers(tmp_path, f'close_luna {starter.pid} "{ours_prefix}"', tag="furokuya-luna-ours")
        assert result.returncode == 0, result.stderr
        starter.wait(3)
        mine.wait(3)
        assert others.poll() is None, "another game's LunaTranslator was closed"
    finally:
        _stop([mine, others, starter])


def test_close_luna_closes_an_untagged_luna_in_the_same_prefix_only(tmp_path):
    ours_prefix = tmp_path / "compatdata" / "900001"
    other_prefix = tmp_path / "compatdata" / "900002"
    same = _fake_proc(tmp_path / "same", "LunaTranslator.exe", {"WINEPREFIX": f"{ours_prefix}/pfx/"})
    other = _fake_proc(tmp_path / "other", "LunaTranslator.exe", {"WINEPREFIX": f"{other_prefix}/pfx"})
    unrelated = _fake_proc(tmp_path / "unrelated", "gamecmd", {"STEAM_COMPAT_DATA_PATH": str(ours_prefix)})
    starter = _fake_proc(tmp_path / "starter", "sleep-helper")
    try:
        for proc, text in ((same, str(ours_prefix)), (other, str(other_prefix)), (unrelated, str(ours_prefix))):
            _wait_env_visible(proc, text)
        result = _run_helpers(tmp_path, f'close_luna {starter.pid} "{ours_prefix}"')
        assert result.returncode == 0, result.stderr
        same.wait(3)
        assert other.poll() is None, "LunaTranslator of another prefix was closed"
        assert unrelated.poll() is None, "a non-Luna process of the game was closed"
    finally:
        _stop([same, other, unrelated, starter])


def test_close_luna_without_a_started_luna_closes_nothing(tmp_path):
    prefix = tmp_path / "compatdata" / "900001"
    same = _fake_proc(tmp_path / "same", "LunaTranslator.exe", {"STEAM_COMPAT_DATA_PATH": str(prefix)})
    try:
        _wait_env_visible(same, str(prefix))
        result = _run_helpers(tmp_path, f'close_luna "" "{prefix}"')
        assert result.returncode == 0, result.stderr
        time.sleep(0.2)
        assert same.poll() is None
    finally:
        _stop([same])


def _write_exec(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def test_steam_appid_launch_starts_luna_for_the_game_and_closes_only_it(tmp_path):
    share = tmp_path / "share"
    wrapper = luna.write_wrapper(share)
    exe = luna.luna_exe_path(share)
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"MZ")
    prefix = tmp_path / "Steam" / "steamapps" / "compatdata" / "900001"
    (prefix / "pfx").mkdir(parents=True)
    other_prefix = tmp_path / "Steam" / "steamapps" / "compatdata" / "900002"

    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    sleep = shutil.which("sleep")
    assert sleep
    (fake_bin / "wineserver").symlink_to(sleep)
    (fake_bin / "LunaTranslator.exe").symlink_to(sleep)
    pidfile = tmp_path / "luna.pid"
    # Fake Steam client: the game's wineserver gets the prefix only in its environment.
    _write_exec(
        fake_bin / "steam",
        '#!/bin/bash\nWINEPREFIX="$FAKE_PREFIX/pfx" "$FAKE_BIN/wineserver" 3 &\nexit 0\n',
    )
    _write_exec(
        fake_bin / "protontricks-launch",
        '#!/bin/bash\necho $$ >"$FAKE_LUNA_PIDFILE"\nexec "$FAKE_BIN/LunaTranslator.exe" 60\n',
    )
    other_luna = _fake_proc(
        tmp_path / "game2",
        "LunaTranslator.exe",
        {"STEAM_COMPAT_DATA_PATH": str(other_prefix), "FUROKUYA_LUNA_TAG": "furokuya-luna-other"},
        seconds="60",
    )
    env = {k: v for k, v in os.environ.items() if k not in ("WINEPREFIX", "FUROKUYA_LUNA_TAG")}
    env.update(
        {
            "PATH": f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
            "LUNA_DELAY": "0",
            "LUNA_EXE": str(exe),
            "FUROKUYA_SHARE_DIR": str(share),
            "STEAM_COMPAT_DATA_PATH": str(prefix),
            "XDG_CACHE_HOME": str(tmp_path / "cache"),
            "HOME": str(tmp_path),
            "FAKE_BIN": str(fake_bin),
            "FAKE_PREFIX": str(prefix),
            "FAKE_LUNA_PIDFILE": str(pidfile),
        }
    )
    luna_pid = None
    try:
        completed = subprocess.run(
            ["bash", str(wrapper), "--steam-appid", "900001"],
            env=env,
            capture_output=True,
            text=True,
            timeout=40,
            check=False,
        )
        log_text = (tmp_path / "cache" / "luna-launch.log").read_text(encoding="utf-8")
        assert completed.returncode == 0, completed.stderr
        assert "game process not found" not in log_text
        assert "LunaTranslator scheduled" in log_text
        assert "LunaTranslator closed" in log_text
        assert pidfile.is_file(), log_text
        luna_pid = int(pidfile.read_text(encoding="utf-8").strip())
        assert _wait_dead(luna_pid), "the game's LunaTranslator was left running"
        assert other_luna.poll() is None, "another game's LunaTranslator was closed"
    finally:
        if luna_pid is not None and _alive(luna_pid):
            os.kill(luna_pid, 9)
        _stop([other_luna])
