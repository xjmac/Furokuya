"""install.sh as the window runs it for an update, and what stands in for the window meanwhile."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from furokuya import updater
from furokuya.updater import Installation, Release, UpdateCancelled, UpdateError
from tests._installer import COMMIT, SCRIPT, Computer

RELEASE = Release("v9.8.7", COMMIT, "", "")


@pytest.fixture
def computer(tmp_path, monkeypatch):
    """An installed Furokuya, a release to update it to, and this process with the same home."""
    made = Computer(tmp_path)
    assert made.install(made.source("old", app=True)).returncode == 0
    made.serve_source(made.source("new", app=True))
    made.calls_file.write_text("", encoding="utf-8")
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)  # the installer was run without it
    for name, value in made.env().items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(updater, "_get", lambda url: Answer(made.script.encode()))
    yield made
    made.clean_up()


class Answer:
    status_code = 200

    def __init__(self, content):
        self.content = content


def leave(computer, replace_this_program):
    """What the end of the program does, in a process that has the installer as its child no more."""
    seen = []
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(updater.os, "execve", lambda *call: seen.append(call))
        replace_this_program()
    ((program, command, env),) = seen
    assert program == os.path.realpath(sys.executable) and command[1] == "-I"
    return json.loads(command[3]), Path(command[2]), env


def finish(order, script, monkeypatch):
    """Run the stand-in here, because the installer is a child of this process. Returns what it starts."""
    started = []
    spec = {"__name__": "update_window"}
    exec(compile(script.read_text(encoding="utf-8"), str(script), "exec"), spec)
    monkeypatch.setattr(os, "execv", lambda program, command: started.append(command))
    spec["show_until"] = lambda *_args: None
    spec["main"](order)
    return started


def test_an_update_is_prepared_beside_the_old_version_and_put_in_place_after_the_window(computer, monkeypatch):
    steps, before = [], computer.installed(skip=("venv", "furokuya.log", "update.log", ".furokuya-install.lock", ".furokuya-setup.lock"))
    installation = Installation(RELEASE)
    installation.prepare(steps.append)
    assert steps[0] == "Downloading Furokuya 9.8.7" and len(steps) == 3
    now = computer.installed(skip=("venv", "furokuya.log", "update.log", ".furokuya-install.lock", ".furokuya-setup.lock"))
    assert {name: data for name, data in now.items() if not name.startswith(".furokuya-stage.")} == before
    assert computer.versions() == {"old"}

    order, script, env = leave(computer, installation.hand_over("1280x800+0+0", start_again=True))
    assert str(computer.install_dir) not in env["PYTHONPATH"].split(os.pathsep)
    started = finish(order, script, monkeypatch)
    assert started == [[str(computer.launcher), *sys.argv[1:]]]
    assert computer.versions() == {"new"} and computer.started_version() == "new" and computer.leftovers() == []
    record = json.loads((computer.install_dir / "furokuya/build_info.json").read_text())
    assert record == {"version": "9.8.7", "commit": COMMIT}
    assert not any("commits/main" in call for call in computer.calls("curl"))
    assert not Path(order["folder"]).exists()

    monkeypatch.setattr(updater, "get_version", lambda: "9.8.7")
    assert updater.take_result() == updater.Result("9.8.7", True, "")
    assert updater.take_result() is None


def test_a_window_that_goes_without_a_word_changes_nothing(computer):
    installation = Installation(RELEASE)
    installation.prepare(lambda _step: None)
    installation._process.stdin.close()  # what the end of the program does
    assert installation._process.wait(20) == 1
    assert computer.versions() == {"old"} and computer.leftovers() == []


def test_cancelling_ends_the_installer_and_it_cleans_up(computer, monkeypatch):
    computer.systemctl("active", on='[ "$2" = stop ] && sleep 30')  # the daemon has a patch to finish
    installation = Installation(RELEASE)

    def _step(text):
        if text.startswith("Waiting"):
            computer.wait_for(lambda: any(" stop " in call for call in computer.calls("systemctl")), "the daemon")
            installation.cancel()

    began = time.monotonic()
    with pytest.raises(UpdateCancelled):
        installation.prepare(_step)
    assert time.monotonic() - began < 25 and installation._process.poll() is not None
    assert computer.versions() == {"old"} and computer.leftovers() == []
    assert computer.calls("systemctl")[-1].endswith("start furokuya.service")  # it runs again


def test_a_failed_download_is_told_in_the_installers_words(computer):
    computer.offline.touch()
    with pytest.raises(UpdateError, match="Failed to download Furokuya source"):
        Installation(RELEASE).prepare(lambda _step: None)
    assert computer.versions() == {"old"} and computer.leftovers() == []


def test_a_second_window_is_named(computer):
    computer.start()
    with pytest.raises(UpdateError, match="^Furokuya is open a second time. Close the other window first.$"):
        Installation(RELEASE).prepare(lambda _step: None)
    assert computer.calls("curl") == []


def test_the_window_that_updates_may_be_open_until_go(computer):
    window = computer.start()
    process = subprocess.Popen(
        ["bash", str(write(computer))], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        env=computer.env(FUROKUYA_RELEASE="v9.8.7", FUROKUYA_COMMIT=COMMIT, FUROKUYA_UPDATE_WINDOW=str(window.pid)),
    )
    said = ""
    while "@ready" not in said:
        line = process.stdout.readline()
        assert line, said
        said += line
    assert window.poll() is None
    process.stdin.write("go\n")
    process.stdin.flush()
    time.sleep(0.5)
    assert computer.versions() == {"old"}  # it waits for the window
    window.terminate()
    window.wait(10)
    process.communicate(timeout=30)
    assert process.returncode == 0 and computer.versions() == {"new"}


def write(computer):
    folder = computer.tmp / "alone"
    folder.mkdir()
    script = folder / "install.sh"
    script.write_text(computer.script, encoding="utf-8")
    return script


@pytest.mark.parametrize("script", [b"<html>", b"#!/bin/bash\necho old\n"])
def test_only_an_installer_that_can_update_is_run(computer, monkeypatch, script):
    monkeypatch.setattr(updater, "_get", lambda url: Answer(script))
    with pytest.raises(UpdateError, match="could not be downloaded"):
        Installation(RELEASE).prepare(lambda _step: None)
    assert not list(computer.tmp.glob("furokuya-update-*"))


def test_an_installer_that_died_after_ready_is_noticed(computer):
    installation = Installation(RELEASE)
    installation.prepare(lambda _step: None)
    installation._process.kill()
    installation._process.wait()
    with pytest.raises(UpdateError):
        installation.hand_over("1x1", start_again=True)
    installation.stop()


def test_the_real_stand_in_shows_itself_and_starts_the_launcher(tmp_path):
    """As a program of its own, with a stand-in for the installer that it did not start: that counts as failed."""
    launcher = tmp_path / "launcher"
    launcher.write_text(f'#!/bin/sh\necho "$@" > "{tmp_path}/started"\n')
    launcher.chmod(0o755)
    work = tmp_path / "work"
    work.mkdir()
    order = {
        "pid": 1, "version": "9.8.7", "geometry": "640x400+0+0", "folder": str(work), "result": str(tmp_path / "result"),
        "start": [str(launcher), "--debug"],
    }
    script = Path(updater.__file__).with_name("update_window.py")
    subprocess.run([sys.executable, "-I", str(script), json.dumps(order)], check=True, timeout=30)
    assert (tmp_path / "started").read_text() == "--debug\n" and not work.exists()
    assert json.loads((tmp_path / "result").read_text()) == {"version": "9.8.7", "code": 1}
    # The user asked to close: nothing is started, and no window comes up.
    (tmp_path / "started").unlink()
    subprocess.run([sys.executable, "-I", str(script), json.dumps({**order, "start": []})], check=True, timeout=30)
    assert not (tmp_path / "started").exists()


def test_the_words_between_an_old_window_and_a_new_installer_stay():
    for word in ("FUROKUYA_RELEASE", "FUROKUYA_COMMIT", "FUROKUYA_UPDATE_WINDOW", "@step %s", "@ready", "= go ]"):
        assert word in SCRIPT
