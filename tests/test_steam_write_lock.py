"""One lock covers every read-change-write of localconfig.vdf and shortcuts.vdf, in every Furokuya process."""

import os
import select
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import vdf

from scripts import add_to_steam
from furokuya.exceptions import FurokuyaError
from furokuya.non_steam_manager import NonSteamManager
from furokuya.shortcuts_vdf import load_shortcuts_vdf, shortcuts_write_lock

REPO = Path(__file__).resolve().parent.parent
LOCK_NAME = "shortcuts-vdf.lock"

HOLD = """
import sys
from furokuya.shortcuts_vdf import shortcuts_write_lock
with shortcuts_write_lock():
    print("held", flush=True)
    sys.stdin.readline()
print("free", flush=True)
"""

NESTED = """
import sys
from furokuya.shortcuts_vdf import shortcuts_write_lock
with shortcuts_write_lock():
    with shortcuts_write_lock():
        pass
    print("inner released", flush=True)
    sys.stdin.readline()
"""

# Every process makes 15 changes of its own to the same two files.
WRITER = """
import sys
from pathlib import Path
from types import SimpleNamespace
from furokuya.non_steam_manager import NonSteamManager
from furokuya.steam_launch_options import apply_luna_launch_option

job, root, games = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
user = root / "userdata" / "10001"
cover = SimpleNamespace(download_cover=lambda *a, **k: None, fill_grid_from_cache=lambda *a, **k: None)
manager = NonSteamManager(root, SimpleNamespace(cache={}, catalog_state=lambda: (), get_cached_vns=dict), cover)
print("ready", flush=True)
sys.stdin.readline()
for name in sys.argv[4:]:
    if job == "add":
        ok, message, _ = manager.register_non_steam_game(games / name, name)
    else:
        result = apply_luna_launch_option(
            name, True, wrapper_path=Path("/w/luna-launch"), is_non_steam=job == "shortcut", userdata_dirs=[user]
        )
        ok, message = result["success"], result["message"]
    print("ok" if ok else message, flush=True)
"""


def _python(code: str, *args: str) -> subprocess.Popen:
    env = {**os.environ, "PYTHONPATH": str(REPO)}
    return subprocess.Popen(
        [sys.executable, "-c", code, *args], env=env, text=True,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )


def test_changes_from_several_processes_at_once_all_land(tmp_path):
    root = tmp_path / "Steam"
    config = root / "userdata" / "10001" / "config"
    config.mkdir(parents=True)
    apps = [str(900001 + number) for number in range(30)]
    ids = [str(1000 + number) for number in range(30)]
    games = [f"game{number}" for number in range(30)]
    data = {"UserLocalConfigStore": {"Software": {"Valve": {"Steam": {"apps": {app: {"LaunchOptions": ""} for app in apps}}}}}}
    (config / "localconfig.vdf").write_text(vdf.dumps(data, pretty=True), encoding="utf-8")
    old = {str(n): {"appid": int(i), "AppName": f"old{i}", "Exe": f'"/old/{i}"'} for n, i in enumerate(ids)}
    (config / "shortcuts.vdf").write_bytes(vdf.binary_dumps({"shortcuts": old}))
    for game in games:
        (tmp_path / "games" / game).mkdir(parents=True)
        (tmp_path / "games" / game / "start.exe").write_bytes(b"MZ")

    writers = [
        _python(WRITER, job, str(root), str(tmp_path / "games"), *names[half::2])
        for job, names in (("app", apps), ("shortcut", ids), ("add", games)) for half in (0, 1)
    ]
    assert [writer.stdout.readline() for writer in writers] == ["ready\n"] * 6
    for writer in writers:  # together, so their changes overlap
        writer.stdin.write("go\n")
        writer.stdin.flush()
    said = [line for writer in writers for line in writer.communicate(timeout=50)[0].splitlines()]
    assert said == ["ok"] * 90

    text = (config / "localconfig.vdf").read_text(encoding="utf-8")
    written = vdf.loads(text)["UserLocalConfigStore"]["Software"]["Valve"]["Steam"]["apps"]
    entries = load_shortcuts_vdf(config / "shortcuts.vdf")["shortcuts"].values()
    assert [app for app in apps if "luna-launch" not in written[app]["LaunchOptions"]] == []
    assert [e["AppName"] for e in entries if e["AppName"].startswith("old") and not e.get("LaunchOptions")] == []
    assert sorted(e["AppName"] for e in entries if e["AppName"].startswith("game")) == sorted(games)


@pytest.mark.parametrize("remover", ["window", "uninstaller"])
def test_removing_a_shortcut_waits_for_the_lock_and_reads_the_file_after_it(furokuya_isolation, tmp_path, remover):
    root = tmp_path / "Steam"
    path = root / "userdata" / "10001" / "config" / "shortcuts.vdf"
    path.parent.mkdir(parents=True)
    own = {"appid": 5, "AppName": "Mine", "Exe": '"/opt/furokuya/bin/furokuya"'}
    path.write_bytes(vdf.binary_dumps({"shortcuts": {"0": own}}))

    def remove() -> None:
        if remover == "window":
            NonSteamManager(root, SimpleNamespace(cache={}, catalog_state=lambda: (), get_cached_vns=dict), SimpleNamespace()).remove_non_steam_game("Mine", 5)
        else:
            add_to_steam.remove_shortcut(Path("/opt/furokuya/bin/furokuya"), userdata_dirs=[root / "userdata" / "10001"])

    worker = threading.Thread(target=remove)
    with shortcuts_write_lock():
        worker.start()
        worker.join(0.3)
        assert worker.is_alive()
        other = {"appid": 6, "AppName": "Added meanwhile", "Exe": '"/games/b"'}
        path.write_bytes(vdf.binary_dumps({"shortcuts": {"0": own, "1": other}}))
    worker.join(10)
    assert [entry["AppName"] for entry in load_shortcuts_vdf(path)["shortcuts"].values()] == ["Added meanwhile"]


def test_a_thread_can_take_the_lock_again_and_releases_it_at_the_end():
    # In processes of their own: a lock that waits for itself would hang the test run.
    processes = [holder := _python(NESTED)]
    try:
        assert select.select([holder.stdout], [], [], 10)[0], "the thread waits for its own lock"
        assert holder.stdout.readline() == "inner released\n"
        processes.append(other := _python(HOLD))
        assert select.select([other.stdout], [], [], 0.8)[0] == []
        holder.communicate("\n", timeout=10)
        assert other.communicate("\n", timeout=10)[0].split() == ["held", "free"]
    finally:
        for process in processes:
            process.kill()
            process.wait()


def test_no_lock_file_means_no_write(furokuya_isolation, tmp_path):
    furokuya_isolation.share_dir.parent.mkdir(parents=True)
    furokuya_isolation.share_dir.write_text("a file where the folder belongs", encoding="utf-8")
    with pytest.raises(FurokuyaError, match="nothing was changed"):
        with shortcuts_write_lock():
            pytest.fail("runs without a lock")


def test_a_waiter_does_not_trust_a_lock_file_the_uninstaller_deleted(furokuya_isolation):
    holder = _python(HOLD)
    assert holder.stdout.readline() == "held\n"
    lock = furokuya_isolation.share_dir / LOCK_NAME
    seen = []

    def wait():
        with shortcuts_write_lock():
            seen.append(lock.exists())

    waiter = threading.Thread(target=wait, daemon=True)
    waiter.start()
    time.sleep(0.3)
    lock.unlink()
    holder.communicate("\n", timeout=10)
    waiter.join(10)
    assert seen == [True], "the waiter must hold the lock file that is there now"
