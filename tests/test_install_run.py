"""The whole install.sh against a home folder of its own: install, reinstall, offline, open windows, daemons, failures."""

import os
import pty
import select
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from tests._installed import write_script
from tests._installer import DONE, Computer
from furokuya import luna
from furokuya.patch_execution import resolve_tool
from furokuya.version import DEFAULT_VERSION

@pytest.fixture
def computer(tmp_path):
    made = Computer(tmp_path)
    yield made
    made.clean_up()


# ------------------------------------------------------------------ install and reinstall


def test_a_fresh_install_works_and_an_offline_reinstall_needs_no_download(computer):
    source = computer.source()
    result = computer.install(source)
    assert result.returncode == 0 and DONE in result.stdout, result.stdout
    assert computer.run([str(computer.home / ".local/bin/furokuya"), "--version"]).stdout.startswith("furokuya ")
    seven = computer.run([str(computer.install_dir / "bin/7z"), "i"])
    assert "7-Zip from the test" in seven.stdout
    before, downloads = computer.installed(), len(computer.calls("curl"))

    computer.offline.touch()
    result = computer.install(source)
    assert result.returncode == 0 and DONE in result.stdout, result.stdout
    assert computer.installed() == before
    assert len(computer.calls("curl")) == downloads and len(computer.calls("pip")) == 1
    assert computer.leftovers() == []


def test_a_new_version_replaces_every_file_of_the_old_one(computer):
    old, new = computer.source("old", app=True), computer.source("new", app=True)
    for name in ("furokuya/dropped.py", "assets/dropped.png", "scripts/dropped.py"):
        (old / name).write_text("dropped", encoding="utf-8")
    computer.install(old)
    for name in ("lunatranslator/LunaTranslator_x64/userconfig/a", "bin/luna-launch", "furokuya/__pycache__/x.pyc"):
        (computer.install_dir / name).parent.mkdir(parents=True, exist_ok=True)
        (computer.install_dir / name).write_text("mine", encoding="utf-8")
    result = computer.install(new)
    assert result.returncode == 0, result.stdout
    assert not list(computer.install_dir.rglob("dropped*")) and not list(computer.install_dir.glob("furokuya/__pycache__"))
    assert computer.versions() == {"new"} and computer.started_version() == "new"
    assert (computer.install_dir / "lunatranslator/LunaTranslator_x64/userconfig/a").read_text() == "mine"
    assert (computer.install_dir / "bin/luna-launch").read_text() == "mine"
    assert computer.leftovers() == []


def test_new_packages_that_cannot_be_downloaded_leave_the_old_version(computer):
    computer.install(computer.source("old", app=True))
    new = computer.source("new", app=True)
    with (new / "furokuya/requirements-lock.txt").open("a") as lock:
        lock.write("# another set\n")
    before = computer.installed()
    computer.offline.touch()
    result = computer.install(new)
    assert result.returncode == 1 and DONE not in result.stdout and "Nothing was changed" in result.stdout
    assert computer.installed() == before and computer.started_version() == "old" and computer.leftovers() == []


@pytest.mark.parametrize("wrong", ["library", "check"])
def test_a_version_that_could_not_open_its_window_does_not_replace_one_that_works(computer, wrong):
    computer.install(computer.source("old", app=True))
    new = computer.source("new", app=True)
    says = "return 'The system library libsample.so.0 is missing.'" if wrong == "library" else "raise RuntimeError('broken')"
    (new / "furokuya/qt/display.py").write_text(f"def qt_problem():\n    {says}\n", encoding="utf-8")
    before = computer.installed()
    result = computer.install(new)
    assert result.returncode == 1 and DONE not in result.stdout
    (said,) = [line for line in result.stdout.splitlines() if "❌" in line]
    assert ("libsample.so.0 is missing" if wrong == "library" else "could not be checked") in said
    assert said.endswith("Nothing was changed.")
    assert computer.installed() == before and computer.started_version() == "old" and computer.leftovers() == []


@pytest.mark.parametrize("glibc, free, said", [
    ("glibc 2.31", 9000, "glibc 2.31, and Furokuya needs 2.34 or newer"),
    ("glibc 2.9", 9000, "glibc 2.9, and Furokuya needs 2.34 or newer"),
    ("glibc 2.39", 650, "needs 700 MB of free space in your home folder to install, and only 650 MB are free"),
    ("glibc 2.34", 700, ""),
    ("", 9000, ""),  # a system that does not say
])
def test_what_the_computer_needs_is_looked_at_first(computer, glibc, free, said):
    write_script(computer.tools / "getconf", f"#!/bin/sh\necho '{glibc}'\n" if glibc else "#!/bin/sh\nexit 1\n")
    write_script(computer.tools / "df", f"#!/bin/sh\nprintf 'Filesystem 1M Used Available\\n/dev/sample 9999 1 {free} 1%% /\\n'\n")
    result = computer.install(computer.source(app=True))
    if not said:
        assert result.returncode == 0 and DONE in result.stdout, result.stdout
        return
    assert result.returncode == 1 and said in result.stdout and "Nothing was changed." in result.stdout
    assert computer.calls() == [] and {path.name for path in computer.install_dir.iterdir()} <= {".furokuya-install.lock"}


def test_an_environment_with_qt_needs_no_more_space(computer):
    source = computer.source(app=True)
    computer.install(source)
    (computer.install_dir / "venv/lib/python3.11/site-packages/PySide6").mkdir(parents=True)
    write_script(computer.tools / "df", "#!/bin/sh\nprintf 'Filesystem 1M Used Available\\n/dev/sample 9999 1 20 1%% /\\n'\n")
    assert computer.install(source).returncode == 0


def test_a_reinstall_repairs_a_damaged_environment(computer):
    source = computer.source()
    computer.install(source)
    python = computer.install_dir / "venv/bin/python3"
    python.unlink()
    write_script(python, "#!/bin/sh\nexit 1\n")
    stamp = computer.install_dir / "venv/.furokuya-stamp"
    lock = stamp.read_text(encoding="utf-8").split("\n", 1)[1]
    stamp.write_text(f"base={python.resolve()}\n{lock}", encoding="utf-8")  # it looks current
    result = computer.install(source)
    assert result.returncode == 0, result.stdout
    assert computer.run([str(computer.launcher), "--version"]).stdout.startswith("furokuya ")


# ------------------------------------------------------------------ an open window


def test_nothing_is_changed_while_a_window_is_open(computer):
    computer.install(computer.source("old", app=True))
    window = computer.start()
    before, calls = computer.installed(skip=()), computer.calls()
    result = computer.install(computer.source("new", app=True))
    assert result.returncode == 1, result.stdout
    assert f"Furokuya is open (process {window.pid})" in result.stdout and "Nothing was changed" in result.stdout
    assert computer.installed(skip=()) == before and computer.calls() == calls
    assert window.poll() is None


@pytest.mark.parametrize("script", ["install.sh", "uninstall.sh"])
def test_in_a_terminal_it_looks_again_after_the_window_is_closed(computer, script):
    computer.install(computer.source("old", app=True))
    new = computer.source("new", app=True)
    shutil.copy(Path(__file__).resolve().parents[1] / "uninstall.sh", new)
    window = computer.start("--debug")
    main, side = pty.openpty()
    process = subprocess.Popen(["bash", str(new / script)], env=computer.env(), cwd=computer.tmp, stdin=side, stdout=side, stderr=side)
    os.close(side)
    shown = b""
    try:
        answers = [(b"check again", b"\n"), (b"check again", b"\n"), (b"[y/N]", b"n\n")]
        while True:
            assert select.select([main], [], [], 30)[0], shown.decode()
            try:
                data = os.read(main, 4096)
            except OSError:
                break
            shown += data
            if answers and answers[0][0] in shown:
                shown = shown.split(answers[0][0], 1)[1]
                if len(answers) == 2:  # the second time, it is closed
                    window.terminate()
                    window.wait(10)
                os.write(main, answers.pop(0)[1])
        assert process.wait(20) == 0, shown.decode()
    finally:
        process.kill()
        process.wait()
        os.close(main)
    if script == "install.sh":
        assert computer.versions() == {"new"}
    else:
        assert not computer.install_dir.exists()


def test_the_uninstaller_deletes_nothing_while_a_window_is_open(computer):
    computer.install(computer.source("old", app=True))
    computer.start()
    before = computer.installed(skip=())
    result = computer.run(["bash", str(Path(__file__).resolve().parents[1] / "uninstall.sh")])
    assert result.returncode == 1 and "Furokuya is open" in result.stdout and "Nothing was deleted" in result.stdout
    assert computer.installed(skip=()) == before


def test_a_furokuya_of_another_folder_does_not_count(computer, tmp_path):
    other = Computer(tmp_path / "other")
    try:
        other.install(other.source("old", app=True))
        window, daemon = other.start(), other.start("--daemon")
        computer.install(computer.source("old", app=True))
        result = computer.install(computer.source("new", app=True))
        assert result.returncode == 0, result.stdout
        assert (window.poll(), daemon.poll()) == (None, None)
    finally:
        other.clean_up()


# ------------------------------------------------------------------ the daemon


def test_the_units_daemon_is_stopped_before_the_swap_and_started_after_it(computer):
    computer.install(computer.source("old", app=True))
    which = computer.install_dir / "furokuya/which.txt"
    computer.systemctl("active", on=f'echo "  with $(cat "{which}")" >> "{computer.calls_file}"')
    computer.calls_file.write_text("", encoding="utf-8")
    result = computer.install(computer.source("new", app=True))
    assert result.returncode == 0 and "it finishes what it is doing first" in result.stdout, result.stdout
    seen = [line for line in computer.calls() if line.startswith(("systemctl", "  with")) and "is-active" not in line]
    assert seen == [
        "systemctl --user stop furokuya.service", "  with old",
        "systemctl --user daemon-reload", "  with new",
        "systemctl --user enable furokuya.service", "  with new",
        "systemctl --user --no-block restart furokuya.service", "  with new",
    ]


def test_the_daemon_runs_again_when_the_installation_fails(computer):
    computer.install(computer.source("old", app=True))
    # A window is opened while the daemon finishes its job.
    opened = f'case "$2" in stop) setsid "{computer.launcher}" </dev/null >/dev/null 2>&1 & sleep 1 ;; esac'
    computer.systemctl("active", on=opened)
    computer.calls_file.write_text("", encoding="utf-8")
    result = computer.install(computer.source("new", app=True))
    assert result.returncode == 1 and "Furokuya is open" in result.stdout and "Starting the Furokuya daemon again" in result.stdout
    assert computer.calls("systemctl")[-1] == "systemctl --user --no-block start furokuya.service"
    assert computer.versions() == {"old"} and computer.leftovers() == []


@pytest.mark.parametrize("systemd", [True, False])
def test_a_daemon_started_by_hand_finishes_its_job_first(computer, systemd):
    computer.install(computer.source("old", app=True))
    if not systemd:
        (computer.tools / "systemctl").unlink()
        for name in os.listdir("/usr/bin"):  # a PATH without this computer's systemctl
            if name != "systemctl" and not (computer.tools / name).exists():
                (computer.tools / name).symlink_to(f"/usr/bin/{name}")
    env = {} if systemd else {"PATH": str(computer.tools)}
    job = Path(f"{computer.events}.job")
    job.touch()
    daemon = computer.start("--daemon")
    source = computer.source("new", app=True)
    installer = subprocess.Popen(
        ["bash", str(source / "install.sh")], env=computer.env(**env), cwd=computer.tmp,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    shown = ""
    while "it finishes what it is doing first" not in shown:
        line = installer.stdout.readline()
        assert line, shown
        shown += line
    time.sleep(0.8)
    assert daemon.poll() is None and computer.versions() == {"old"}
    job.unlink()
    shown += installer.communicate(timeout=30)[0]
    assert installer.returncode == 0, shown
    assert daemon.wait(10) == 0 and "ended old --daemon" in computer.events.read_text()
    assert computer.versions() == {"new"}
    if systemd:
        assert len(computer.started()) == 1  # the unit has taken over
    else:
        computer.wait_for(lambda: "started new --daemon" in computer.events.read_text(), "the daemon to run again")


def test_the_uninstaller_stops_a_daemon_started_by_hand(computer):
    computer.install(computer.source("old", app=True))
    daemon = computer.start("--daemon")
    result = computer.run(["bash", str(Path(__file__).resolve().parents[1] / "uninstall.sh")])
    assert result.returncode == 0, result.stdout
    assert daemon.wait(10) == 0 and not computer.install_dir.exists()


# ------------------------------------------------------------------ the source


def test_an_incomplete_source_is_refused(computer):
    source = computer.source("old", app=True)
    computer.install(source)
    shutil.rmtree(source / "scripts")
    result = computer.install(source)
    assert result.returncode == 1 and "scripts is not included" in result.stdout and computer.versions() == {"old"}


@pytest.mark.parametrize("item", ["assets", "scripts", "furokuya.py"])
def test_a_file_that_cannot_be_copied_stops_it_before_anything_changes(computer, item):
    computer.install(computer.source("old", app=True))
    before = computer.installed()
    # As on a full drive: a part arrives, and cp says that it failed.
    cp = shutil.which("cp")
    write_script(computer.tools / "cp", f"""#!/bin/bash
{cp} "$@"
case " $* " in *"/{item} "*) exit 1 ;; esac
""")
    result = computer.install(computer.source("new", app=True))
    assert result.returncode == 1 and "could not be copied. Nothing was changed" in result.stdout, result.stdout
    assert computer.installed() == before and computer.leftovers() == []


# ------------------------------------------------------------------ 7-Zip


def _older_7zip(computer: Computer, works: bool) -> Path:
    path = computer.install_dir / "bin" / "7z"
    write_script(path, f"#!/bin/sh\necho old; exit {int(not works)}\n")
    path.with_name("7z.version").write_text("20.00\n", encoding="utf-8")
    return path


def test_without_internet_a_working_older_7zip_is_kept(computer):
    source = computer.source()
    computer.install(source)
    seven = _older_7zip(computer, works=True)
    computer.offline.touch()
    result = computer.install(source)
    assert result.returncode == 0 and "goes on using" in result.stdout and DONE in result.stdout, result.stdout
    assert "echo old" in seven.read_text()


def _tool_furokuya_uses(computer: Computer, monkeypatch) -> str:
    monkeypatch.setenv("FUROKUYA_TOOL_BIN", str(computer.install_dir / "bin"))
    monkeypatch.setenv("PATH", computer.env()["PATH"])
    return resolve_tool("7z")


def test_without_internet_the_working_7zip_of_the_system_replaces_a_broken_one(computer, monkeypatch):
    source = computer.source()
    computer.install(source)
    own = _older_7zip(computer, works=False)
    system = write_script(computer.tools / "7z", "#!/bin/sh\nexit 0\n")
    computer.offline.touch()
    for _ in range(2):  # running it again changes nothing
        result = computer.install(source)
        assert result.returncode == 0 and f"goes on using {system}" in result.stdout, result.stdout
        assert _tool_furokuya_uses(computer, monkeypatch) == str(system)
    computer.offline.unlink()
    assert computer.install(source).returncode == 0
    assert _tool_furokuya_uses(computer, monkeypatch) == str(own)
    assert "7-Zip from the test" in computer.run([str(own), "i"]).stdout


def test_a_broken_7zip_stays_when_there_is_no_other(computer):
    source = computer.source()
    computer.install(source)
    _older_7zip(computer, works=False)
    write_script(computer.tools / "7z", "#!/bin/sh\nexit 1\n")
    before = computer.installed()
    computer.offline.touch()
    result = computer.install(source)
    assert result.returncode == 1 and "Nothing was changed" in result.stdout, result.stdout
    assert computer.installed() == before


def test_an_empty_7zip_does_not_count_as_a_working_one(computer):
    """A power cut can leave one."""
    source = computer.source()
    computer.install(source)
    own = computer.install_dir / "bin" / "7z"
    own.write_bytes(b"")
    computer.offline.touch()
    write_script(computer.tools / "7z", "#!/bin/sh\nexit 1\n")
    assert computer.install(source).returncode == 1
    computer.offline.unlink()
    assert computer.install(source).returncode == 0
    assert "7-Zip from the test" in computer.run([str(own), "i"]).stdout


@pytest.mark.parametrize("broken", ["7z", "version file only"])
def test_a_7zip_that_does_not_run_is_fetched_again(computer, broken):
    source = computer.source()
    computer.install(source)
    seven = computer.install_dir / "bin" / "7z"
    if broken == "7z":
        write_script(seven, "#!/bin/sh\nexit 1\n")
    else:
        seven.unlink()
    result = computer.install(source)
    assert result.returncode == 0, result.stdout
    assert "7-Zip from the test" in computer.run([str(seven), "i"]).stdout


def test_a_7zip_that_runs_right_now_can_be_replaced(computer):
    source = computer.source()
    computer.install(source)
    seven = computer.install_dir / "bin" / "7z"
    seven.unlink()
    shutil.copy(shutil.which("sleep"), seven)  # a script can be overwritten while it runs, a program cannot
    running = subprocess.Popen([str(seven), "30"])
    try:
        result = computer.install(source)
        assert result.returncode == 0 and DONE in result.stdout, result.stdout
        assert "7-Zip from the test" in computer.run([str(seven), "i"]).stdout
    finally:
        running.kill()
        running.wait()


# ------------------------------------------------------------------ after the swap


def test_the_installed_copy_says_which_version_it_is(computer):
    source = computer.source()
    assert computer.install(source).returncode == 0
    assert computer.run([str(computer.launcher), "--version"]).stdout == f"furokuya {DEFAULT_VERSION}\n"  # copied files, no history
    computer.serve_source(source)
    assert computer.run(["bash"], data=computer.script.encode()).returncode == 0
    assert computer.run([str(computer.launcher), "--version"]).stdout == f"furokuya {DEFAULT_VERSION}+g1234567\n"


def test_the_luna_wrapper_is_brought_up_to_date(computer):
    source = computer.source()
    computer.install(source)
    exe = luna.luna_exe_path(computer.install_dir)
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"MZ")
    wrapper = luna.write_wrapper(computer.install_dir)
    wrapper.write_text(luna.WRAPPER_SCRIPT.replace("set -u", "set -u # old"), encoding="utf-8")
    assert computer.install(source).returncode == 0
    assert luna.wrapper_is_full(computer.install_dir)
    luna.write_passthrough_wrapper(computer.install_dir)
    assert computer.install(source).returncode == 0
    assert wrapper.read_text(encoding="utf-8") == luna.PASSTHROUGH_SCRIPT


def test_a_step_after_the_swap_that_fails_is_named(computer):
    source = computer.source()
    applications = computer.home / ".local/share/applications"
    applications.mkdir(parents=True)
    applications.chmod(0o555)
    try:
        result = computer.install(source)
    finally:
        applications.chmod(0o755)
    assert result.returncode == 1 and DONE not in result.stdout
    assert "The application menu entry could not be written" in result.stdout.split("not everything worked")[1]
    assert computer.run([str(computer.launcher), "--version"]).returncode == 0
