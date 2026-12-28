"""The real daemon in a process of its own, on an invented Steam library: nothing in it is replaced.

Only Restore via Steam is left out, because it would start Steam.
"""

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from tests._daemon import wait_for
from tests._games import APP_ID, make_steam_game
from furokuya.install_lock import install_lock
from furokuya.ipc_service import EXIT_ALREADY_RUNNING, FurokuyaClient

ROOT = Path(__file__).resolve().parents[1]
WAIT = 30.0

# 7z that says when it unpacks, and then waits for a sign.
SLOW_7Z = """#!/bin/sh
if [ "$1" = x ]; then
    : > "{folder}/unpacking"
    while [ ! -e "{folder}/go-on" ]; do sleep 0.02; done
fi
exec "{real}" "$@"
"""


class Daemon:
    def __init__(self, tmp_path: Path, home: Path) -> None:
        self.home, self.tmp_path = home, tmp_path
        self.runtime = tmp_path / "runtime"
        self.runtime.mkdir(mode=0o700)
        self.socket_path = self.runtime / "furokuya" / "furokuya.sock"
        self.client = FurokuyaClient(self.socket_path)
        self.tools = tmp_path / "tools"
        self.tools.mkdir()
        self.patches = tmp_path / "patches"
        self.game = make_steam_game(home / ".local" / "share")
        self.processes: list = []
        config = home / ".config" / "furokuya" / "config.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"mode": "local", "local_path": str(self.patches), "full_backup_steam": "always"}))
        cache = home / ".cache" / "furokuya" / "vndb_cache.json"
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps({
            "_schema_version": 3,
            APP_ID: {"is_vn": True, "has_18plus_en_patch": True, "vn_title": "Sample VN", "rating": 8.5},
        }))

    def add_patch(self, source: str, action: dict) -> Path:
        folder = self.patches / "Sample VN Patch"
        folder.mkdir(parents=True)
        (folder / "patch.json").write_text(json.dumps({
            "steam_app_id": APP_ID, "title": "Sample VN Patch",
            "actions": [{"source": source, "destination": "{game_dir}", **action}],
        }))
        return folder / source

    def start(self) -> subprocess.Popen:
        env = {
            "PATH": os.environ["PATH"], "HOME": str(self.home), "XDG_RUNTIME_DIR": str(self.runtime),
            "FUROKUYA_TOOL_BIN": str(self.tools), "LANG": "C.UTF-8",
        }
        process = subprocess.Popen(
            [sys.executable, "-m", "furokuya", "--daemon"], cwd=ROOT, env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
        )
        self.processes.append(process)
        return process

    def run(self) -> subprocess.Popen:
        process = self.start()
        assert wait_for(lambda: self.answers() or process.poll() is not None, WAIT)
        assert process.poll() is None, process.stderr.read()
        return process

    def answers(self) -> bool:
        try:
            return self.client.get_status()["status"] == "running"
        except OSError:
            return False

    def result(self, ticket: dict) -> dict:
        return self.client.wait_job(ticket["job_id"], timeout=WAIT, poll_interval=0.02)

    def exe(self) -> bytes:
        return (self.game / "game.exe").read_bytes()


@pytest.fixture
def daemon(tmp_path, furokuya_isolation):
    it = Daemon(tmp_path, furokuya_isolation.home)
    yield it
    for process in it.processes:
        process.kill()
        process.communicate(timeout=10)


@pytest.fixture
def patched_file(daemon):
    daemon.add_patch("game.exe", {"type": "copy_file", "destination": "{game_dir}/game.exe"}).write_bytes(b"PATCHED")


def test_scan_patch_restore_and_stop(daemon, patched_file):
    process = daemon.run()
    status = daemon.client.get_status()
    assert (status["mode"], status["local_path"], status["config_warning"]) == ("local", str(daemon.patches), None)
    assert status["patch_source"]["state"] == "not_scanned" and Path(status["steam_root"]).name == "Steam"

    scan = daemon.result(daemon.client.scan_games())
    assert list(scan["result"]) == [APP_ID] and scan["patch_source"]["state"] == "complete"
    entry = scan["result"][APP_ID]
    assert (entry["name"], entry["path"], entry["vndb_rating"]) == ("Sample VN", str(daemon.game), 8.5)
    assert (entry["has_local_patch"], entry["is_patched"], entry["has_backup"]) == (True, False, False)

    done = daemon.result(daemon.client.apply_patch(APP_ID))
    assert (done["status"], done["result"]["success"]) == ("succeeded", True), done
    assert daemon.exe() == b"PATCHED"
    entry = daemon.result(daemon.client.scan_games())["result"][APP_ID]
    assert (entry["is_patched"], entry["has_backup"], entry["has_clean_backup"]) == (True, True, True)

    done = daemon.result(daemon.client.restore_backup(APP_ID))
    assert (done["status"], done["result"]["success"]) == ("succeeded", True), done
    assert daemon.exe() == b"ORIGINAL-EXE"
    assert done["queued_at"] <= done["started_at"] <= done["finished_at"]

    assert daemon.result(daemon.client.apply_patch("900009"))["result"]["success"] is False
    assert daemon.client.call("stop") == {"status": "stopping"}
    assert process.wait(WAIT) == 0
    assert not daemon.socket_path.exists()


def test_cancel_while_another_furokuya_works_on_the_game(daemon, patched_file):
    process = daemon.run()
    with install_lock(daemon.game):
        job = daemon.client.apply_patch(APP_ID)["job_id"]
        assert wait_for(lambda: any("Waiting" in line for line in daemon.client.get_job(job)["logs"]), WAIT)
        assert daemon.client.cancel_job(job)["cancel_requested"] is True
        done = daemon.result({"job_id": job})
        assert (done["status"], done["result"]["error_code"]) == ("cancelled", "cancelled")

        waiting = daemon.client.apply_patch(APP_ID)["job_id"]
        assert wait_for(lambda: any("Waiting" in line for line in daemon.client.get_job(waiting)["logs"]), WAIT)
        process.send_signal(signal.SIGTERM)  # and a stop does not wait for the other one either
        assert daemon.result({"job_id": waiting})["status"] == "cancelled"
        assert process.wait(WAIT) == 0
    assert daemon.exe() == b"ORIGINAL-EXE"


@pytest.mark.skipif(shutil.which("7z") is None, reason="7z is not installed")
def test_a_stop_during_a_patch_finishes_it(daemon):
    """A second daemon finds the first one still busy, and takes over when it has ended."""
    archive = daemon.add_patch("patch.7z", {"type": "extract_archive"})
    (daemon.tmp_path / "game.exe").write_bytes(b"PATCHED")
    subprocess.run(["7z", "a", str(archive), "game.exe"], cwd=daemon.tmp_path, check=True, capture_output=True)
    slow = daemon.tools / "7z"
    slow.write_text(SLOW_7Z.format(folder=daemon.tmp_path, real=shutil.which("7z")))
    slow.chmod(0o755)

    first = daemon.run()
    job = daemon.client.apply_patch(APP_ID)["job_id"]
    queued = daemon.client.scan_games()["job_id"]
    assert wait_for((daemon.tmp_path / "unpacking").exists, WAIT), daemon.client.get_job(job)
    first.send_signal(signal.SIGTERM)
    assert wait_for(lambda: daemon.client.get_job(queued)["status"] == "cancelled", WAIT)
    with pytest.raises(RuntimeError, match="server is stopping"):
        daemon.client.scan_games()
    second = daemon.start()
    assert second.wait(WAIT) == EXIT_ALREADY_RUNNING
    assert "Another Furokuya daemon is already running" in second.stderr.read()
    first.send_signal(signal.SIGTERM)
    assert daemon.client.get_job(job)["status"] == "running" and daemon.exe() == b"ORIGINAL-EXE"

    (daemon.tmp_path / "go-on").write_text("")
    done = daemon.result({"job_id": job})
    assert done["result"]["success"] is True, done
    assert first.wait(WAIT) == 0
    assert daemon.exe() == b"PATCHED"

    third = daemon.run()
    assert daemon.result(daemon.client.scan_games())["result"][APP_ID]["is_patched"] is True
    third.send_signal(signal.SIGTERM)
    assert third.wait(WAIT) == 0


def test_two_daemons_and_a_crash(daemon):
    first = daemon.run()
    second = daemon.start()
    assert second.wait(WAIT) == EXIT_ALREADY_RUNNING
    first.kill()
    first.wait(WAIT)
    assert daemon.socket_path.exists()  # left behind, and no obstacle
    daemon.run()
    assert daemon.client.list_jobs() == []


def test_bad_requests_change_nothing(daemon):
    daemon.run()

    def ask(line: str) -> int:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(WAIT)
            sock.connect(str(daemon.socket_path))
            sock.sendall(line.encode() + b"\n")
            return json.loads(sock.makefile().readline())["error"]["code"]

    assert ask("{") == -32700
    assert ask("[]") == -32600
    assert ask('{"id": 1, "method": "nope"}') == -32601
    assert ask('{"id": 1, "method": "apply_patch"}') == -32602
    assert ask('{"id": 1, "method": "choose_patch_game", "params": {"patch": "p", "app_id": "1"}}') == -32000
    assert daemon.client.list_jobs() == []
