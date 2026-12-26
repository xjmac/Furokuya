"""Installed launcher, start-up setup and protontricks detection on SteamOS.

The launcher is the bash script install.sh writes to ~/.local/share/vnpm/bin/vnpm.
These tests cut it out of install.sh and run it under tmp_path with stub
Pythons, a stub curl and a fake /etc/os-release. Nothing is downloaded and no
real Python environment is built.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
INSTALL = (ROOT / "install.sh").read_text(encoding="utf-8")
LOCK = ROOT / "vnpatchmanager" / "requirements-lock.txt"

STEAMOS_RELEASE = 'NAME="SteamOS"\nID=steamos\nID_LIKE=arch\nVARIANT_ID=steamdeck\n'
DESKTOP_RELEASE = 'NAME="Some Linux"\nID=somelinux\nID_LIKE="arch steamos-like"\n'

TOOLS = (
    "bash", "cat", "date", "dirname", "grep", "ln", "mkdir", "mv", "readlink",
    "rm", "sha256sum", "stat", "touch",
)

# One stub for every Python: the bundled runtime, a system python3, and the
# venv's python3 (a symlink to its base, as a real venv has). `-m pip` fails
# when STUB_OFFLINE is set; the import check passes once pip has run in that
# venv.
STUB_PYTHON = r"""#!/bin/bash
echo "$0 $*" >> "$STUB_LOG"
here="$(dirname "$0")/.."
case "$1" in
  -m)
    case "$2" in
      venv)
        mkdir -p "$3/bin"
        ln -s "$(readlink -f "$0")" "$3/bin/python3"
        echo "home = stub" > "$3/pyvenv.cfg"
        exit 0 ;;
      pip)
        if [ -n "${STUB_OFFLINE:-}" ]; then
          echo "stub-pip: network is unreachable"
          exit 1
        fi
        echo "stub-pip: installed $*"
        touch "$here/.stub-packages"
        exit 0 ;;
      vnpatchmanager)
        shift 2
        echo "APP-RAN $*" >> "$STUB_LOG"
        exit 0 ;;
    esac ;;
  -c)
    case "$2" in
      "import tkinter") exit 0 ;;
    esac
    [ -f "$here/.stub-packages" ] && exit 0
    exit 1 ;;
  -I)
    shift
    echo "NOTICE $*" >> "$STUB_LOG"
    exit 0 ;;
esac
exit 0
"""


def _between(text: str, start: str, end: str) -> str:
    begin = text.index(start) + len(start)
    return text[begin:text.index(end, begin)]


def _launcher_text() -> str:
    body = _between(INSTALL, "cat >> \"${LAUNCHER}\" << 'EOF'\n", "\nEOF\n")
    return (
        "#!/usr/bin/env bash\n"
        'PY_URL="https://example.invalid/python.tar.gz"\n'
        'PY_SHA256="0000"\n'
        'PY_DIR="python-2"\n' + body + "\n"
    )


def _stub(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return path


class Install:
    """An installed VNPM folder under tmp_path plus the stub environment."""

    def __init__(self, tmp_path: Path, *, steamos: bool = True, runtime: bool = True):
        self.tmp = tmp_path
        self.dir = tmp_path / "home" / "user" / ".local" / "share" / "vnpm"
        self.launcher = _stub(self.dir / "bin" / "vnpm", _launcher_text())
        pkg = self.dir / "vnpatchmanager"
        pkg.mkdir(parents=True)
        shutil.copy(LOCK, pkg / "requirements-lock.txt")
        (pkg / "launch_notice.py").write_text("# stub\n", encoding="utf-8")
        self.stub_log = tmp_path / "calls.log"
        self.stub_log.write_text("", encoding="utf-8")
        self.runtime = self.dir / "python-2" / "bin" / "python3"
        if runtime:
            _stub(self.runtime, STUB_PYTHON)
        self.tools = tmp_path / "tools"
        self.tools.mkdir()
        for name in TOOLS:
            found = shutil.which(name)
            assert found, name
            os.symlink(found, self.tools / name)
        _stub(self.tools / "curl", "#!/bin/sh\necho 'curl: could not resolve host' >&2\nexit 6\n")
        self.os_release = tmp_path / "os-release"
        self.os_release.write_text(STEAMOS_RELEASE if steamos else DESKTOP_RELEASE, encoding="utf-8")
        self.venv = self.dir / "venv"
        self.log = self.dir / "vnpm.log"

    def add_system_python(self) -> Path:
        return _stub(self.tmp / "sysbin" / "python3", STUB_PYTHON)

    def old_working_venv(self, base: Path) -> None:
        """A venv from before this change: works, but has no stamp."""
        (self.venv / "bin").mkdir(parents=True)
        os.symlink(base, self.venv / "bin" / "python3")
        (self.venv / ".stub-packages").touch()
        (self.venv / "keep-me").write_text("old venv", encoding="utf-8")

    def run(self, *args: str, offline: bool = False, path_extra: Path | None = None, launcher: Path | None = None):
        env = {
            "HOME": str(self.tmp / "home" / "user"),
            "PATH": str(self.tools) + (f":{path_extra}" if path_extra else ""),
            "STUB_LOG": str(self.stub_log),
            "VNPM_OS_RELEASE": str(self.os_release),
        }
        if offline:
            env["STUB_OFFLINE"] = "1"
        return subprocess.run(
            ["bash", str(launcher or self.launcher), *args],
            env=env, capture_output=True, text=True, timeout=60,
        )

    def calls(self) -> str:
        return self.stub_log.read_text(encoding="utf-8")

    def log_text(self) -> str:
        return self.log.read_text(encoding="utf-8") if self.log.exists() else ""


# --- launcher: repair, stamp, offline ----------------------------------------


def test_first_launch_builds_a_pinned_venv_on_the_bundled_runtime(tmp_path):
    inst = Install(tmp_path)
    result = inst.run("--list")
    assert result.returncode == 0, result.stdout + result.stderr
    calls = inst.calls()
    assert f"{inst.runtime} -m venv {inst.venv}.new" in calls
    assert f"-m pip install --disable-pip-version-check --no-input -r {inst.dir}/vnpatchmanager/requirements-lock.txt" in calls
    assert "APP-RAN --list" in calls
    stamp = (inst.venv / ".vnpm-stamp").read_text(encoding="utf-8")
    assert stamp.startswith(f"base={inst.runtime.resolve()}\nlock=")
    assert not (inst.dir / "venv.new").exists()
    # Repair output goes to vnpm.log, not to a terminal nobody sees.
    log = inst.log_text()
    assert "stub-pip: installed" in log
    assert "Python environment ready" in log


def test_current_venv_starts_without_a_python_import_check(tmp_path):
    inst = Install(tmp_path)
    assert inst.run().returncode == 0
    inst.stub_log.write_text("", encoding="utf-8")

    result = inst.run("--list")
    assert result.returncode == 0, result.stdout + result.stderr
    calls = inst.calls().strip().splitlines()
    # The stamp replaces the import check: the only Python start is the app.
    assert len(calls) == 2, calls
    assert calls[0].endswith("-m vnpatchmanager --list")
    assert calls[1] == "APP-RAN --list"


def test_offline_repair_keeps_and_uses_the_working_venv(tmp_path):
    inst = Install(tmp_path)
    inst.old_working_venv(inst.runtime)

    result = inst.run("--list", offline=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (inst.venv / "keep-me").read_text(encoding="utf-8") == "old venv"
    assert not (inst.dir / "venv.new").exists()
    assert "APP-RAN --list" in inst.calls()
    log = inst.log_text()
    assert "stub-pip: network is unreachable" in log
    assert "Repair failed" in log and "starting with the existing environment" in log


def test_offline_repair_without_a_working_venv_fails_visibly(tmp_path):
    inst = Install(tmp_path)
    (inst.venv / "bin").mkdir(parents=True)
    gone = tmp_path / "gone" / "python3.11"
    os.symlink(gone, inst.venv / "bin" / "python3")

    result = inst.run(offline=True)
    assert result.returncode == 1
    calls = inst.calls()
    assert "APP-RAN" not in calls
    notice = [line for line in calls.splitlines() if line.startswith("NOTICE ")]
    assert len(notice) == 1
    assert f"{inst.dir}/vnpatchmanager/launch_notice.py" in notice[0]
    assert "internet" in notice[0]
    assert str(inst.log) in notice[0]
    assert "ERROR: VNPM could not start because VNPM's Python packages could not be downloaded" in inst.log_text()
    # The broken venv is left as it was; nothing was deleted.
    assert (inst.venv / "bin" / "python3").is_symlink()


def test_offline_without_the_runtime_on_steamos_fails_visibly_and_keeps_the_venv(tmp_path):
    inst = Install(tmp_path, runtime=False)
    sys_python = inst.add_system_python()
    inst.old_working_venv(sys_python)

    result = inst.run(offline=True)
    assert result.returncode == 0, result.stdout + result.stderr
    # The old venv still imports, so VNPM starts with it after a logged failure.
    assert "APP-RAN" in inst.calls()
    assert "the Python runtime could not be downloaded" in inst.log_text()
    assert (inst.venv / "keep-me").exists()

    shutil.rmtree(inst.venv)
    result = inst.run(offline=True, path_extra=sys_python.parent)
    assert result.returncode == 1
    calls = inst.calls()
    # No runtime: the system python3 shows the window (launch_notice.py).
    assert any(line.startswith("NOTICE ") and "runtime could not be downloaded" in line for line in calls.splitlines())


def _serve_runtime_archive(inst: Install, tmp_path: Path) -> None:
    """Make the stub curl hand out a real runtime archive that the launcher checks by sha256."""
    import hashlib
    import tarfile

    src = tmp_path / "archive-src" / "python" / "bin"
    src.mkdir(parents=True)
    _stub(src / "python3", STUB_PYTHON)
    archive = tmp_path / "python_runtime.tar.gz"
    with tarfile.open(archive, "w:gz") as tf:
        tf.add(tmp_path / "archive-src" / "python", arcname="python")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    inst.launcher.write_text(
        inst.launcher.read_text(encoding="utf-8").replace('"0000"', f'"{digest}"'), encoding="utf-8"
    )
    _stub(inst.tools / "curl", f'#!/bin/sh\ncp "{archive}" "$3"\n')
    for name in ("cp", "tar", "gzip"):
        found = shutil.which(name)
        assert found, name
        if not (inst.tools / name).exists():
            os.symlink(found, inst.tools / name)


def test_runtime_download_is_unpacked_aside_and_moved_into_place(tmp_path):
    inst = Install(tmp_path, runtime=False)
    _serve_runtime_archive(inst, tmp_path)

    result = inst.run()
    assert result.returncode == 0, result.stdout + result.stderr + inst.log_text() + inst.calls()
    assert inst.runtime.exists()
    assert not (inst.dir / ".python_tmp").exists()
    assert not (inst.dir / "python_runtime.tar.gz").exists()


def test_interrupted_runtime_extract_leaves_no_broken_runtime(tmp_path):
    inst = Install(tmp_path, runtime=False)
    _serve_runtime_archive(inst, tmp_path)
    # A tar that writes part of the runtime and then dies.
    (inst.tools / "tar").unlink()
    _stub(
        inst.tools / "tar",
        '#!/bin/sh\nmkdir -p "$4/python/bin"\necho partial > "$4/python/bin/python3"\nexit 1\n',
    )

    inst.run(offline=True)
    # Nothing half-written is left where the launcher looks for the runtime.
    assert not (inst.dir / "python-2").exists()
    assert not (inst.dir / ".python_tmp").exists()
    assert "the Python runtime could not be downloaded" in inst.log_text()


@pytest.mark.parametrize("steamos", [True, False])
@pytest.mark.parametrize("name", ["python", "python-1"])
def test_an_older_runtime_is_replaced_by_the_new_one(tmp_path, name, steamos):
    inst = Install(tmp_path, runtime=False, steamos=steamos)
    old = _stub(inst.dir / name / "bin" / "python3", STUB_PYTHON)
    inst.old_working_venv(old)
    lock = subprocess.run(["sha256sum", str(inst.dir / "vnpatchmanager/requirements-lock.txt")], capture_output=True, text=True)
    (inst.venv / ".vnpm-stamp").write_text(f"base={old.resolve()}\nlock={lock.stdout.split()[0]}\n", encoding="utf-8")

    # Without internet VNPM goes on with what is there.
    result = inst.run("--list", offline=True)
    assert result.returncode == 0 and "APP-RAN --list" in inst.calls(), result.stderr
    assert old.exists() and (inst.venv / "keep-me").exists()

    _serve_runtime_archive(inst, tmp_path)
    result = inst.run("--list")
    assert result.returncode == 0, result.stdout + result.stderr + inst.log_text()
    assert (inst.venv / "bin" / "python3").resolve() == inst.runtime.resolve()
    assert not (inst.dir / name).exists()

    inst.stub_log.write_text("", encoding="utf-8")
    assert inst.run().returncode == 0
    assert "-m venv" not in inst.calls()


def test_start_script_installs_the_pinned_lock():
    text = (ROOT / "start.sh").read_text(encoding="utf-8")
    assert "vnpatchmanager/requirements-lock.txt" in text
    assert 'install -r "$LOCK_FILE"' in text


def test_steamos_rebuilds_a_venv_made_on_the_system_python(tmp_path):
    inst = Install(tmp_path, steamos=False)
    sysbin = inst.add_system_python()
    # Off SteamOS without a runtime, the system python3 with Tkinter is used.
    (inst.dir / "python-2").rename(tmp_path / "runtime-aside")
    assert inst.run(path_extra=sysbin.parent).returncode == 0
    assert (inst.venv / ".vnpm-stamp").read_text(encoding="utf-8").startswith(f"base={sysbin.resolve()}\n")
    (tmp_path / "runtime-aside").rename(inst.dir / "python-2")

    inst.os_release.write_text(STEAMOS_RELEASE, encoding="utf-8")
    inst.stub_log.write_text("", encoding="utf-8")
    assert inst.run(path_extra=sysbin.parent).returncode == 0
    assert f"{inst.runtime} -m venv {inst.venv}.new" in inst.calls()
    assert (inst.venv / ".vnpm-stamp").read_text(encoding="utf-8").startswith(f"base={inst.runtime.resolve()}\n")


def test_missing_base_python_after_an_os_update_triggers_a_rebuild(tmp_path):
    inst = Install(tmp_path, steamos=False)
    sysbin = inst.add_system_python()
    (inst.dir / "python-2").rename(tmp_path / "runtime-aside")
    assert inst.run(path_extra=sysbin.parent).returncode == 0
    sysbin.unlink()
    (tmp_path / "runtime-aside").rename(inst.dir / "python-2")

    inst.stub_log.write_text("", encoding="utf-8")
    result = inst.run("--list")
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"{inst.runtime} -m venv {inst.venv}.new" in inst.calls()
    assert "APP-RAN --list" in inst.calls()


def test_a_new_lock_file_triggers_a_rebuild(tmp_path):
    inst = Install(tmp_path)
    assert inst.run().returncode == 0
    lock = inst.dir / "vnpatchmanager" / "requirements-lock.txt"
    lock.write_text(lock.read_text(encoding="utf-8") + "# changed\n", encoding="utf-8")
    inst.stub_log.write_text("", encoding="utf-8")
    assert inst.run().returncode == 0
    assert "-m pip install" in inst.calls()


def test_setup_mode_prepares_the_venv_and_does_not_start_the_app(tmp_path):
    inst = Install(tmp_path)
    result = inst.run("--vnpm-setup")
    assert result.returncode == 0, result.stdout + result.stderr
    assert (inst.venv / ".vnpm-stamp").is_file()
    assert "APP-RAN" not in inst.calls()

    shutil.rmtree(inst.venv)
    failed = inst.run("--vnpm-setup", offline=True)
    assert failed.returncode == 1
    assert not inst.venv.exists()
    # The installer shows the terminal message; no window in setup mode.
    assert "NOTICE" not in inst.calls()


def test_launcher_found_through_the_bin_symlink_uses_the_install_folder(tmp_path):
    inst = Install(tmp_path)
    link_dir = tmp_path / "home" / "user" / ".local" / "bin"
    link_dir.mkdir(parents=True)
    link = link_dir / "vnpm"
    os.symlink(inst.launcher, link)
    result = inst.run("--list", launcher=link)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (inst.venv / ".vnpm-stamp").is_file()
    assert not (tmp_path / "home" / "user" / ".local" / "venv").exists()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (STEAMOS_RELEASE, True),
        ('ID="steamos"\n', True),
        ("ID=arch\nVARIANT_ID=steamdeck\n", True),
        (DESKTOP_RELEASE, False),
        ("ID=holo-steamos-fork\n", False),
        ("PRETTY_NAME=\"not steamos\"\n", False),
    ],
)
def test_is_steamos_reads_id_and_variant_strictly(tmp_path, text, expected):
    release = tmp_path / "os-release"
    release.write_text(text, encoding="utf-8")
    for block in (
        _between(INSTALL, "# --- is_steamos ---", "# --- end is_steamos ---"),
        _between(_launcher_text(), "is_steamos() {", "\n}\n"),
    ):
        func = block if block.lstrip().startswith("#") else "is_steamos() {" + block + "\n}\n"
        script = tmp_path / "check.sh"
        script.write_text(func + "\nis_steamos\n", encoding="utf-8")
        env = {"PATH": os.environ.get("PATH", ""), "VNPM_OS_RELEASE": str(release)}
        result = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True)
        assert (result.returncode == 0) is expected, (text, block)


def test_installer_never_picks_the_system_python_on_steamos():
    step = _between(INSTALL, "# 1. Check Python and Tkinter availability", "# 2. Create Directory Structure")
    system_branch = step[step.index('BASE_PY="python3"') - 200:step.index('BASE_PY="python3"')]
    assert "! is_steamos" in system_branch
    # The installer builds the venv through the launcher, so both share one path.
    assert '"${LAUNCHER}" --vnpm-setup' in INSTALL
    assert "pip\" install customtkinter" not in INSTALL


def test_lock_file_pins_the_runtime_packages_of_uv_lock():
    try:
        import tomllib
    except ModuleNotFoundError:  # Python 3.10
        import tomli as tomllib  # type: ignore[no-redef]
    data = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    packages = data["package"]
    by_name: dict = {}
    for pkg in packages:
        by_name.setdefault(pkg["name"], []).append(pkg)

    wanted: set = set()
    todo = [dep for pkg in by_name["vnpatchmanager"] for dep in pkg.get("dependencies", [])]
    while todo:
        dep = todo.pop()
        versions = [dep["version"]] if "version" in dep else [p["version"] for p in by_name[dep["name"]]]
        for version in versions:
            key = (dep["name"], version)
            if key in wanted:
                continue
            wanted.add(key)
            for pkg in by_name[dep["name"]]:
                if pkg["version"] == version:
                    todo.extend(pkg.get("dependencies", []))

    pinned = set()
    for line in LOCK.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        match = re.match(r"^([A-Za-z0-9_.-]+)==([^ ;]+)", line)
        assert match, line
        pinned.add((match.group(1), match.group(2)))
    assert pinned == wanted


def _toml(path: Path) -> dict:
    try:
        import tomllib
    except ModuleNotFoundError:  # Python 3.10
        import tomli as tomllib  # type: ignore[no-redef]
    return tomllib.loads(path.read_text(encoding="utf-8"))


def _environments():
    """The computers pip could read the lock file on, as far as a marker in it can tell them apart."""
    for python in ("3.10.4", "3.11.0", "3.12.3", "3.13.0", "3.14.2"):
        for system, platform in (("Linux", "linux"), ("Windows", "win32")):
            yield {
                "python_full_version": python, "python_version": python.rpartition(".")[0],
                "sys_platform": platform, "platform_system": system,
                "platform_python_implementation": "CPython", "implementation_name": "cpython",
            }


def _wants(marker, environment) -> bool:
    from packaging.markers import Marker

    return not marker or Marker(marker).evaluate(environment)


def test_lock_file_installs_what_uv_lock_installs_on_every_python():
    """The pins above are right, and so are their conditions ("python_full_version < '3.11'")."""
    from packaging.requirements import Requirement

    packages = _toml(ROOT / "uv.lock")["package"]
    (project,) = [package for package in packages if package["name"] == "vnpatchmanager"]
    pins = [Requirement(text) for line in LOCK.read_text(encoding="utf-8").splitlines() if (text := line.split("#")[0].strip())]
    for environment in _environments():
        wanted, todo = set(), list(project["dependencies"])
        while todo:
            dependency = todo.pop()
            if not _wants(dependency.get("marker"), environment):
                continue
            found = [
                package for package in packages
                if package["name"] == dependency["name"]
                and package["version"] == dependency.get("version", package["version"])
            ]
            (package,) = found
            pin = f"{package['name']}=={package['version']}"
            if pin not in wanted:
                wanted.add(pin)
                todo += package.get("dependencies", [])
        installed = {f"{pin.name}{pin.specifier}" for pin in pins if pin.marker is None or pin.marker.evaluate(environment)}
        assert installed == wanted, environment


def test_requirements_txt_is_the_runtime_list_of_pyproject():
    from packaging.requirements import Requirement

    declared = _toml(ROOT / "pyproject.toml")["project"]["dependencies"]
    lines = (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
    listed = [text for line in lines if (text := line.split("#")[0].strip())]
    assert sorted(str(Requirement(text)) for text in listed) == sorted(str(Requirement(text)) for text in declared)


# --- start-up path: logging and theme ----------------------------------------


def test_no_argument_start_sets_up_logging_and_dark_theme_before_the_app(monkeypatch):
    import vnpatchmanager.__main__ as entry

    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    order = []
    for handler in saved_handlers:
        root.removeHandler(handler)
    try:
        monkeypatch.setattr(sys, "argv", ["vnpatchmanager"])
        app = MagicMock()

        def build_app():
            order.append("app")
            return app

        with patch("customtkinter.set_appearance_mode", side_effect=lambda mode: order.append(f"mode:{mode}")), \
             patch("customtkinter.set_default_color_theme"), \
             patch("vnpatchmanager.gui.VNPatchManagerApp", side_effect=build_app):
            entry.main()
        added = [h for h in root.handlers if h not in saved_handlers]
        assert added, "no log handler was set up"
        assert root.level == logging.INFO
        fmt = added[0].formatter
        assert fmt is not None and "%(asctime)s" in fmt._fmt and fmt.datefmt.startswith("%Y-%m-%d")
        assert order == ["mode:Dark", "app"]
        app.mainloop.assert_called_once()
    finally:
        for handler in root.handlers[:]:
            if handler not in saved_handlers:
                root.removeHandler(handler)
        for handler in saved_handlers:
            root.addHandler(handler)
        root.setLevel(saved_level)


def test_desktop_entry_window_class_matches_the_tk_class():
    wm_class = re.search(r"^StartupWMClass=(.*)$", INSTALL, re.M)
    assert wm_class
    window = (ROOT / "vnpatchmanager" / "gui" / "app_window.py").read_text(encoding="utf-8")
    tk_class = re.search(r'className="([^"]+)"', window)
    assert tk_class
    assert wm_class.group(1) == tk_class.group(1)


# --- protontricks-launch: PATH, ~/.local/bin, Flatpak -------------------------


@pytest.fixture
def pt_env(tmp_path, monkeypatch):
    from vnpatchmanager import luna

    home = tmp_path / "home" / "user"
    home.mkdir(parents=True)
    path_dir = tmp_path / "pathbin"
    path_dir.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(path_dir))
    monkeypatch.setattr(luna, "FLATPAK_SYSTEM_DIRS", (tmp_path / "var-lib-flatpak",))
    return home, path_dir


def _flatpak_app(home: Path) -> None:
    (home / ".local" / "share" / "flatpak" / "app" / "com.github.Matoking.protontricks").mkdir(parents=True)


def test_protontricks_found_in_local_bin_when_not_on_path(pt_env):
    from vnpatchmanager import luna

    home, _ = pt_env
    assert luna.protontricks_launch_command() is None
    assert not luna.protontricks_available()
    tool = _stub(home / ".local" / "bin" / "protontricks-launch", "#!/bin/sh\n")
    assert luna.protontricks_launch_command() == ("~/.local/bin", [str(tool)])
    assert luna.protontricks_available()


def test_protontricks_found_as_flatpak(pt_env, tmp_path):
    from vnpatchmanager import luna

    home, path_dir = pt_env
    flatpak = _stub(path_dir / "flatpak", "#!/bin/sh\n")
    assert luna.protontricks_launch_command() is None
    _flatpak_app(home)
    assert luna.protontricks_launch_command() == (
        "Flatpak",
        [str(flatpak), "run", "--command=protontricks-launch", "com.github.Matoking.protontricks"],
    )
    assert luna.protontricks_launch_kind() == "Flatpak"
    library = tmp_path / "Steam"
    (library / "steamapps" / "compatdata" / "900001").mkdir(parents=True)
    exe = luna.luna_exe_path()
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"MZ")
    assert luna.can_launch_with_luna("900001", {"library_path": library})
    assert luna.launch_disabled_reason("900001", {"library_path": library}) == ""


@pytest.mark.parametrize("missing", ["LunaTranslator", "protontricks", "prefix", "app id", None])
def test_the_luna_button_needs_everything_the_launch_needs(pt_env, tmp_path, missing):
    from vnpatchmanager import luna

    home, _ = pt_env
    library = tmp_path / "Steam"
    if missing != "protontricks":
        _stub(home / ".local" / "bin" / "protontricks-launch", "#!/bin/sh\n")
    if missing != "prefix":
        (library / "steamapps" / "compatdata" / "900001").mkdir(parents=True)
    if missing != "LunaTranslator":
        exe = luna.luna_exe_path()
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"MZ")
    app_id = "sample" if missing == "app id" else "900001"
    assert luna.can_launch_with_luna(app_id, {"library_path": library}) is (missing is None)
    assert bool(luna.launch_disabled_reason(app_id, {"library_path": library})) is (missing is not None)


def test_protontricks_on_path_wins(pt_env):
    from vnpatchmanager import luna

    home, path_dir = pt_env
    _flatpak_app(home)
    _stub(path_dir / "flatpak", "#!/bin/sh\n")
    _stub(home / ".local" / "bin" / "protontricks-launch", "#!/bin/sh\n")
    on_path = _stub(path_dir / "protontricks-launch", "#!/bin/sh\n")
    assert luna.protontricks_launch_command() == ("PATH", [str(on_path)])


def _wrapper_run(tmp_path, home: Path, path_dir: Path):
    from vnpatchmanager import luna

    share = tmp_path / "share"
    wrapper = luna.write_wrapper(share)
    exe = luna.luna_exe_path(share)
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_bytes(b"MZ")
    for name in ("bash", "cat", "date", "dirname", "env", "kill", "mkdir", "pgrep", "pkill", "sleep", "basename", "sh"):
        found = shutil.which(name, path=os.defpath + ":/usr/bin:/bin")
        if found and not (path_dir / name).exists():
            os.symlink(found, path_dir / name)
    game = _stub(tmp_path / "game", "#!/bin/sh\nsleep 2\n")
    env = {
        "PATH": str(path_dir),
        "HOME": str(home),
        "LUNA_DELAY": "0",
        "LUNA_EXE": str(exe),
        "VNPM_SHARE_DIR": str(share),
        "STEAM_COMPAT_DATA_PATH": str(tmp_path / "compat" / "900001"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
    }
    result = subprocess.run(["bash", str(wrapper), str(game)], env=env, capture_output=True, text=True, timeout=30)
    return result, exe


def test_wrapper_starts_luna_with_protontricks_from_local_bin(tmp_path):
    home = tmp_path / "home" / "user"
    path_dir = tmp_path / "pathbin"
    path_dir.mkdir(parents=True)
    record = tmp_path / "started.txt"
    _stub(
        home / ".local" / "bin" / "protontricks-launch",
        f'#!/bin/sh\necho "$* tag=${{VNPM_LUNA_TAG:-}}" > "{record}"\n',
    )
    result, exe = _wrapper_run(tmp_path, home, path_dir)
    assert result.returncode == 0, result.stderr
    started = record.read_text(encoding="utf-8")
    assert started.startswith(f"--appid 900001 {exe} tag=vnpm-luna-")


def test_wrapper_starts_luna_through_the_protontricks_flatpak(tmp_path):
    home = tmp_path / "home" / "user"
    home.mkdir(parents=True)
    path_dir = tmp_path / "pathbin"
    path_dir.mkdir()
    record = tmp_path / "started.txt"
    _stub(
        path_dir / "flatpak",
        "#!/bin/sh\n"
        'if [ "$1" = info ]; then [ "$2" = com.github.Matoking.protontricks ]; exit $?; fi\n'
        f'echo "$*" > "{record}"\n',
    )
    result, exe = _wrapper_run(tmp_path, home, path_dir)
    assert result.returncode == 0, result.stderr
    assert record.read_text(encoding="utf-8").strip() == (
        f"run --command=protontricks-launch com.github.Matoking.protontricks --appid 900001 {exe}"
    )


def test_settings_names_the_protontricks_form_found(temp_config_dir, tmp_path, monkeypatch):
    from tests._window import texts
    from vnpatchmanager import VNPatchManagerApp, luna

    exe = luna.luna_exe_path()
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_bytes(b"MZ")
    with patch.object(VNPatchManagerApp, "refresh_data"):
        app = VNPatchManagerApp()
    app.withdraw()
    home = tmp_path / "home" / "user"
    home.mkdir(parents=True)
    path_dir = tmp_path / "pathbin"
    path_dir.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(path_dir))
    monkeypatch.setattr(luna, "FLATPAK_SYSTEM_DIRS", (tmp_path / "var-lib-flatpak",))
    # Building the window may have stored a command found on the test host's
    # PATH; this case is "nothing stored and nothing found".
    luna.protontricks_store_path().unlink(missing_ok=True)
    try:
        app._open_settings("luna")
        assert "did not find protontricks-launch" in " ".join(texts(app._settings_page._side))
        _stub(path_dir / "flatpak", "#!/bin/sh\n")
        _flatpak_app(home)
        app._refresh_luna_settings()
        assert "protontricks-launch (Flatpak)" in " ".join(texts(app._settings_page._side))
    finally:
        app.destroy()
