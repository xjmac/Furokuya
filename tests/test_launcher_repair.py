"""Repairs of the installed launcher: one at a time, and what the daemon does while they fail."""

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from tests.test_launcher_runtime import INSTALL, STUB_PYTHON, Install, _stub


# Lines of the stub Python after which a test adds something.
AFTER = {
    "pip": 'echo "stub-pip: installed $*"',
    "app": 'echo "APP-RAN $*" >> "$STUB_LOG"',
    "notice": 'echo "NOTICE $*" >> "$STUB_LOG"',
}


def _open_files(pid: int) -> list:
    found = []
    for entry in Path(f"/proc/{pid}/fd").iterdir():
        try:
            found.append(os.readlink(entry))
        except OSError:
            pass
    return found


def _install(tmp_path: Path, **stubs) -> Install:
    made = Install(tmp_path)
    for name in ("flock", "sleep", "cp"):
        (made.tools / name).symlink_to(shutil.which(name))
    text = STUB_PYTHON
    for place, added in stubs.items():
        assert text.count(AFTER[place]) == 1
        text = text.replace(AFTER[place], f"{AFTER[place]}\n{added}")
    _stub(made.runtime, text)
    return made


def _start(install: Install, *args: str, **env) -> subprocess.Popen:
    return subprocess.Popen(
        ["bash", str(install.launcher), *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        env={"HOME": str(install.tmp / "home" / "user"), "PATH": str(install.tools), "STUB_LOG": str(install.stub_log),
             "FUROKUYA_OS_RELEASE": str(install.os_release), **env},
    )


def _wait_for(done, what: str, seconds: float = 20.0) -> None:
    end = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < end, f"timed out: {what}"
        time.sleep(0.02)


# ------------------------------------------------------------------ the lock


def test_two_launchers_build_the_environment_once(tmp_path):
    install = _install(tmp_path, pip="sleep 1")
    first = _start(install, "--list")
    _wait_for(lambda: "-m pip" in install.calls(), "the first repair")
    second = _start(install, "--version")
    outputs = [process.communicate(timeout=30) for process in (first, second)]
    assert (first.returncode, second.returncode) == (0, 0), outputs
    calls = install.calls()
    assert calls.count("-m venv") == 1 and calls.count("-m pip") == 1
    assert "APP-RAN --list" in calls and "APP-RAN --version" in calls
    assert "Another Furokuya is preparing" in outputs[1][1] and "Another Furokuya" not in outputs[0][1]
    assert "Preparing" not in outputs[1][1]


def test_the_second_one_tries_itself_when_the_first_failed(tmp_path):
    install = _install(tmp_path)
    _stub(install.runtime, STUB_PYTHON.replace('if [ -n "${STUB_OFFLINE:-}" ]; then', 'if [ -n "${STUB_OFFLINE:-}" ]; then sleep 1'))
    first = _start(install, "--list", STUB_OFFLINE="1")
    _wait_for(lambda: "-m pip" in install.calls(), "the first repair")
    second = _start(install, "--list")
    first.communicate(timeout=30)
    second.communicate(timeout=30)
    assert (first.returncode, second.returncode) == (1, 0)


@pytest.mark.parametrize("offline, word", [(False, "APP-RAN"), (True, "NOTICE")])
def test_neither_the_app_nor_the_error_window_holds_the_lock(tmp_path, offline, word):
    install = _install(tmp_path, app="exec sleep 30", notice="exec sleep 30")
    first = _start(install, **({"STUB_OFFLINE": "1"} if offline else {}))
    try:
        _wait_for(lambda: word in install.calls(), word)
        lock = install.dir / ".furokuya-setup.lock"
        assert lock.exists()
        assert subprocess.run(["flock", "-n", str(lock), "true"]).returncode == 0
        children = Path(f"/proc/{first.pid}/task/{first.pid}/children").read_text(encoding="utf-8").split()
        for pid in (first.pid, *map(int, children)):
            assert str(lock) not in _open_files(pid)
    finally:
        subprocess.run(["pkill", "-P", str(first.pid)])
        first.kill()
        first.communicate()


def test_without_flock_furokuya_still_starts(tmp_path):
    install = _install(tmp_path)
    (install.tools / "flock").unlink()
    result = install.run("--list")
    assert result.returncode == 0 and "APP-RAN --list" in install.calls()


# ------------------------------------------------------------------ the daemon


def test_a_daemon_that_cannot_start_opens_no_window(tmp_path):
    install = _install(tmp_path)
    process = _start(install, "--daemon", STUB_OFFLINE="1")
    process.communicate(timeout=30)
    assert process.returncode == 1 and "NOTICE" not in install.calls()
    assert "ERROR: Furokuya could not start" in install.log_text()


def test_under_the_user_unit_failed_repairs_get_rarer(tmp_path):
    install = _install(tmp_path)
    process = _start(install, "--daemon", STUB_OFFLINE="1", FUROKUYA_SERVICE="1", FUROKUYA_RETRY_STEP="1")
    try:
        _wait_for(lambda: "tries again in 4 seconds" in install.log_text(), "the third try")
        assert process.poll() is None
        assert install.calls().count("-m pip") == 3 and "NOTICE" not in install.calls()
        waits = [line.split("tries again in ")[1] for line in install.log_text().splitlines() if "tries again in" in line]
        assert waits == ["1 seconds", "2 seconds", "4 seconds"]
        # Another start with internet repairs it: the daemon notices and does not build a second one.
        assert install.run("--list").returncode == 0
        process.communicate(timeout=10)
        assert process.returncode == 0 and "APP-RAN --daemon" in install.calls()
        assert install.calls().count("-m pip") == 4
    finally:
        process.kill()
        process.communicate()


def test_stopping_the_unit_ends_the_wait_at_once(tmp_path):
    install = _install(tmp_path)
    process = _start(install, "--daemon", STUB_OFFLINE="1", FUROKUYA_SERVICE="1", FUROKUYA_RETRY_STEP="5")
    _wait_for(lambda: "tries again" in install.log_text(), "the first failure")
    process.terminate()
    assert process.wait(3) == -15
    process.stdout.close()
    process.stderr.close()


def test_the_unit_still_restarts_a_daemon_that_waits_for_an_older_one(tmp_path):
    """Exit code 10 can come for up to 4 hours: no start limit, and the launcher passes the code on."""
    install = _install(tmp_path, app="exit 10")
    process = _start(install, "--daemon", FUROKUYA_SERVICE="1")
    process.communicate(timeout=30)
    assert process.returncode == 10
    unit = INSTALL.split("cat > \"${unit}\" << UNIT\n")[1].split("\nUNIT\n")[0]
    assert "Environment=FUROKUYA_SERVICE=1" in unit
    assert "Restart=on-failure" in unit and "RestartSec=10" in unit
    assert "StartLimit" not in unit and "RestartPrevent" not in unit
