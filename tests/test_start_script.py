"""start.sh runs VNPM from a source folder and looks after its .venv.

The Pythons are one small script that keeps its "packages" in a file, and curl
is a stand-in, so nothing is downloaded and no real environment is built.
"""

import hashlib
import os
import shutil
import signal
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import pytest

from tests._installed import write_script

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ("bash", "cat", "dirname", "env", "grep", "gzip", "ln", "mkdir", "mv", "readlink", "rm", "sed", "sha256sum", "tar", "touch", "tr")

PYTHON = """#!/bin/bash
echo "$*" >> "{calls}"
venv="$(dirname "$(dirname "$0")")"
case "$*" in
    "-I -c import tkinter") exit {no_tkinter} ;;
    "-I -c import"*) [ -f "$venv/packages" ] && [ ! -f "$venv/broken" ]; exit ;;
    "-I - "*) exec "{python}" "$@" ;;
    "-m venv "*) mkdir -p "$3/bin" && ln -s "$(readlink -f "$0")" "$3/bin/python"
        printf '#!%s/bin/python\\n' "$3" > "$3/bin/pip"; echo "command = $3" > "$3/pyvenv.cfg"; exit ;;
    "-m pip --version") exit 0 ;;
    "-m pip install "*--dry-run*) grep -qxF "$(sha256sum < "${{@: -1}}")" "$venv/packages"; exit ;;
    "-m pip --disable-pip-version-check install "*) [ -e "{offline}" ] && exit 1; sha256sum < "${{@: -1}}" > "$venv/packages"; exit ;;
    "-m pip list "*) echo "requests==1"; echo "typing_extensions==1"; echo "pip==1"; cat "$venv/extra" 2>/dev/null; exit ;;
    *vnpatchmanager.py*) shift; echo "APP $*"; {app} ;;
esac
exit 1
"""


class Source:
    def __init__(self, tmp_path: Path, *, tkinter: bool = True, app: str = "exit 5"):
        self.tmp = tmp_path
        self.dir = tmp_path / "source dir"
        self.dir.mkdir()
        shutil.copy(ROOT / "start.sh", self.dir)
        shutil.copy(ROOT / "vnpatchmanager.py", self.dir)
        self.lock = self.dir / "vnpatchmanager" / "requirements-lock.txt"
        self.lock.parent.mkdir()
        shutil.copy(ROOT / "vnpatchmanager" / "requirements-lock.txt", self.lock)
        self.venv = self.dir / ".venv"
        self.calls = tmp_path / "calls"
        self.offline = tmp_path / "offline"
        self.tools = tmp_path / "tools"
        self.tools.mkdir()
        for name in TOOLS:
            (self.tools / name).symlink_to(shutil.which(name))
        self.app = app
        self.base = self.add_python("python3.90", tkinter)
        (self.tools / "python3").symlink_to(self.base)
        write_script(self.tools / "curl", "#!/bin/sh\nexit 6\n")

    def python_text(self, tkinter: bool = True) -> str:
        return PYTHON.format(
            calls=self.calls, offline=self.offline, python=sys.executable, no_tkinter=int(not tkinter), app=self.app
        )

    def add_python(self, name: str, tkinter: bool = True) -> Path:
        return write_script(self.tmp / "usr" / name, self.python_text(tkinter))

    def run(self, *args) -> subprocess.CompletedProcess:
        self.calls.write_text("", encoding="utf-8")
        return subprocess.run(
            [str(self.dir / "start.sh"), *args], env={"PATH": str(self.tools), "HOME": str(self.tmp)}, cwd=self.tmp,
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30,
        )

    def built(self) -> bool:
        return "-m venv" in self.calls.read_text(encoding="utf-8")

    def leftovers(self) -> list:
        return sorted(path.name for path in self.dir.iterdir() if path.name.startswith((".venv.", ".python_tmp", "python_runtime")))


@pytest.fixture
def source(tmp_path):
    return Source(tmp_path)


def _assert_app_ran(result, *args) -> None:
    assert (result.stdout, result.returncode) == (f"APP {' '.join(args)}\n", 5), result.stderr


def test_the_first_start_builds_the_environment_and_runs_vnpm(source):
    _assert_app_ran(source.run("--list", "a b"), "--list", "a b")
    assert source.built() and source.leftovers() == []
    # The commands of the environment work under its final name.
    assert (source.venv / "bin/pip").read_text() == f"#!{source.venv}/bin/python\n"
    assert (source.venv / "pyvenv.cfg").read_text() == f"command = {source.venv}\n"
    _assert_app_ran(source.run())
    assert not source.built()


def _change(source: Source, what: str) -> None:
    if what == "new package list":
        source.lock.write_text("requests==2\n", encoding="utf-8")
    elif what == "new system python":
        source.base.unlink()  # as after a system update
        (source.tools / "python3").unlink()
        (source.tools / "python3").symlink_to(source.add_python("python3.91"))
    elif what == "no pip, no packages":
        (source.venv / "packages").unlink()
        (source.venv / "bin/pip").unlink()
    elif what == "damaged package":
        (source.venv / "broken").touch()


@pytest.mark.parametrize("what", ["new package list", "new system python", "no pip, no packages", "damaged package"])
def test_a_stale_environment_is_built_again(source, what):
    source.run()
    _change(source, what)
    _assert_app_ran(source.run("--list"), "--list")
    assert source.built() and source.leftovers() == []
    _assert_app_ran(source.run())
    assert not source.built()


def test_without_internet_the_old_environment_is_kept_and_used(source):
    source.run()
    (source.venv / "extra").write_text("mine==1\n", encoding="utf-8")
    _change(source, "new package list")
    source.offline.touch()
    result = source.run("--list")
    _assert_app_ran(result, "--list")
    assert "could not be updated" in result.stderr
    assert (source.venv / "extra").exists() and source.leftovers() == []


def test_without_internet_and_environment_it_fails(source):
    source.offline.touch()
    result = source.run()
    assert result.returncode == 1 and result.stdout == "" and "check your internet connection" in result.stderr
    assert not source.venv.exists() and source.leftovers() == []


def test_a_developers_own_environment_is_used_as_it_is(source):
    """Made by hand, without a stamp, with all packages of the list and more."""
    source.run()
    (source.venv / ".vnpm-stamp").unlink()
    (source.venv / "extra").write_text("pytest==1\n", encoding="utf-8")
    _assert_app_ran(source.run())
    assert not source.built() and (source.venv / "extra").exists()


def test_extra_packages_that_get_lost_are_named_and_the_old_environment_is_kept(source):
    source.run()
    (source.venv / "extra").write_text("pytest==1\nvnpatchmanager @ file:///x\n", encoding="utf-8")
    source.lock.write_text("requests==2\ntyping-extensions==4\n", encoding="utf-8")
    result = source.run()
    _assert_app_ran(result)
    assert "the new one does not: pytest vnpatchmanager \n" in result.stderr
    assert (source.dir / ".venv.old" / "extra").exists()


def test_a_new_environment_that_cannot_be_moved_in_leaves_the_old_one(source):
    source.run()
    source.lock.write_text("requests==2\n", encoding="utf-8")
    mv = shutil.which("mv")
    (source.tools / "mv").unlink()
    write_script(source.tools / "mv", f"""#!/bin/bash
case "$*" in *".venv.new "*) exit 1 ;; esac
exec {mv} "$@"
""")
    old = (source.venv / "packages").read_text()
    result = source.run()
    _assert_app_ran(result)
    assert "Starting with the one that is there" in result.stderr
    assert (source.venv / "packages").read_text() == old and source.leftovers() == []


@pytest.mark.parametrize("state", ["only old", "old and unfinished new", "old and finished new"])
def test_a_start_cut_off_between_the_renames_is_finished(source, state):
    source.run()
    source.offline.touch()
    source.venv.rename(source.dir / ".venv.old")
    if state != "only old":
        shutil.copytree(source.dir / ".venv.old", source.dir / ".venv.new", symlinks=True)
        (source.dir / ".venv.new" / "new").touch()
    if state == "old and unfinished new":
        (source.dir / ".venv.new" / ".vnpm-stamp").unlink()
    _assert_app_ran(source.run())
    assert not source.built() and (source.venv / "new").exists() is (state == "old and finished new")


def test_stopping_the_script_stops_vnpm(tmp_path):
    source = Source(tmp_path, app="exec sleep 60")
    process = subprocess.Popen([str(source.dir / "start.sh")], env={"PATH": f"{source.tools}:/usr/bin"}, stdout=subprocess.PIPE)
    try:
        assert process.stdout.readline() == b"APP \n"
        end = time.monotonic() + 10
        while Path(f"/proc/{process.pid}/comm").read_text().strip() != "sleep":
            assert time.monotonic() < end, "VNPM is not in the place of the script"
            time.sleep(0.02)
        process.send_signal(signal.SIGTERM)
        assert process.wait(10) == -signal.SIGTERM
    finally:
        process.kill()
        process.wait()
        process.stdout.close()


def test_a_source_folder_without_vnpm_is_refused(source):
    (source.dir / "vnpatchmanager.py").unlink()
    result = source.run()
    assert result.returncode == 1 and "is missing" in result.stderr and not source.built()


# ------------------------------------------------------------------ the Python runtime


def _serve_runtime(source: Source, *, good: bool = True) -> None:
    folder = source.tmp / "archive" / "python" / "bin"
    write_script(folder / "python3", source.python_text())
    archive = source.tmp / "runtime.tar.gz"
    with tarfile.open(archive, "w:gz") as made:
        made.add(folder.parent, arcname="python")
    script = source.dir / "start.sh"
    old = script.read_text(encoding="utf-8").split('PY_SHA256="', 1)[1].split('"', 1)[0]
    if good:
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        script.write_text(script.read_text(encoding="utf-8").replace(old, digest), encoding="utf-8")
    write_script(source.tools / "curl", f'#!/bin/bash\n[ "$2" = -o ] && cat "{archive}" > "$3"\n')


def _runtime(source: Source) -> Path:
    return source.dir / (source.dir / "start.sh").read_text(encoding="utf-8").split('PY_DIR="', 1)[1].split('"', 1)[0]


@pytest.mark.parametrize("extra", [False, True])
def test_an_older_runtime_is_replaced_by_the_new_one(tmp_path, extra):
    source = Source(tmp_path, tkinter=False)
    _serve_runtime(source)
    source.run()
    old = source.dir / ".python"
    _runtime(source).rename(old)  # as an older start.sh left it
    for link in ("python", "python3"):
        (source.venv / "bin" / link).unlink(missing_ok=True)
        (source.venv / "bin" / link).symlink_to(old / "bin/python3")
    stamp = source.venv / ".vnpm-stamp"
    stamp.write_text(stamp.read_text().replace(str(_runtime(source)), str(old)), encoding="utf-8")
    if extra:
        (source.venv / "extra").write_text("pytest==1\n", encoding="utf-8")
    curl = (source.tools / "curl").read_text()

    write_script(source.tools / "curl", "#!/bin/sh\nexit 6\n")
    _assert_app_ran(source.run())  # without internet it goes on with what is there
    assert old.exists() and not source.built()

    write_script(source.tools / "curl", curl)
    _assert_app_ran(source.run())
    assert source.built() and (source.venv / "bin/python").resolve() == (_runtime(source) / "bin/python3").resolve()
    # A kept .venv.old still needs its Python.
    assert old.exists() is extra and (source.dir / ".venv.old").exists() is extra
    _assert_app_ran(source.run())
    assert not source.built()


def test_the_runtime_is_downloaded_when_the_system_has_no_tkinter(tmp_path):
    source = Source(tmp_path, tkinter=False)
    _serve_runtime(source)
    _assert_app_ran(source.run())
    assert (_runtime(source) / "bin/python3").is_file() and source.leftovers() == []


@pytest.mark.parametrize("problem", ["wrong checksum", "tar fails", "mv fails", "no internet"])
def test_a_runtime_that_did_not_arrive_is_not_said_to_be_there(tmp_path, problem):
    source = Source(tmp_path, tkinter=False)
    if problem != "no internet":
        _serve_runtime(source, good=problem != "wrong checksum")
    if problem in ("tar fails", "mv fails"):
        tool = source.tools / problem.split()[0]
        tool.unlink()
        write_script(tool, f"#!/bin/bash\n[ {problem[0]} = t ] && mkdir -p \"$4/python/bin\"\nexit 1\n")
    result = source.run()
    assert result.returncode == 1 and "ERROR" in result.stderr and "✓" not in result.stderr
    assert not _runtime(source).exists() and source.leftovers() == [] and not source.venv.exists()


# ------------------------------------------------------------------ the question it asks pip


@pytest.mark.parametrize("wanted, there", [("requests=={}", True), ("requests==0.0.1", False), ("no-such-package-vnpm==1", False)])
def test_pip_says_without_internet_whether_all_packages_are_there(tmp_path, wanted, there):
    import requests

    listed = tmp_path / "lock.txt"
    listed.write_text(f"# comment\n{wanted.format(requests.__version__)} ; python_version > '3'\n", encoding="utf-8")
    question = (ROOT / "start.sh").read_text(encoding="utf-8").split("has_all_packages() {\n", 1)[1].split("\n}", 1)[0]
    script = f'LOCK_FILE="{listed}"\nset -- "{tmp_path}"\n{question}'
    (tmp_path / "bin").mkdir()
    write_script(tmp_path / "bin" / "python", f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    env = {**os.environ, "PIP_CONFIG_FILE": os.devnull}
    assert (subprocess.run(["bash", "-c", script], env=env, timeout=60).returncode == 0) is there
