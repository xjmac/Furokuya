"""Runs the real install.sh and uninstall.sh in a home folder of their own.

curl serves files of the test or is offline, systemctl notes its calls, and
``python -m venv`` and pip are small stand-ins; Python itself, the source and the
packages are the ones of this test run. No network, no real home, no real Steam.
"""

import hashlib
import io
import os
import shutil
import signal
import subprocess
import sys
import tarfile
import time
from pathlib import Path

from tests._installed import write_script

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = (ROOT / "install.sh").read_text(encoding="utf-8")
DONE = "Installation Complete!"
COMMIT = "1234567" + "a" * 33
API = "https://api.github.com/repos/xjmac/Furokuya/commits/main"
SOURCE_URL = f"https://github.com/xjmac/Furokuya/archive/{COMMIT}.tar.gz"

# Stands in for the window and the daemon: says that it started, and on SIGTERM
# finishes the "job" that lasts until the file named by JOB is gone.
APP = '''
import os, signal, sys, time
from pathlib import Path
events = Path(os.environ["APP_EVENTS"])
def note(text):
    with events.open("a") as handle:
        handle.write(f"{text} {VERSION} {' '.join(sys.argv[1:])}".rstrip() + "\\n")
def stop(*_):
    job = Path(os.environ["APP_EVENTS"] + ".job")
    while job.exists():
        time.sleep(0.02)
    note("ended")
    os._exit(0)
signal.signal(signal.SIGTERM, stop)
note("started")
if "--version" in sys.argv:
    os._exit(0)
time.sleep(60)
'''


def script_value(name: str) -> str:
    """A constant from install.sh."""
    value = SCRIPT.split(f'\n{name}="', 1)[1].split('"', 1)[0]
    return value.replace("${SEVEN_ZIP_VERSION}", "26.04")


def tar_file(path: Path, files: dict, mode: str, **options) -> bytes:
    with tarfile.open(path, mode, **options) as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o755
            archive.addfile(info, io.BytesIO(data))
    return path.read_bytes()


class Computer:
    def __init__(self, tmp_path: Path, home: str = "home dir"):
        self.tmp = tmp_path
        self.home = tmp_path / home
        self.home.mkdir(parents=True)
        self.install_dir = self.home / ".local" / "share" / "furokuya"
        self.launcher = self.install_dir / "bin" / "furokuya"
        self.log = self.install_dir / "furokuya.log"
        self.unit = self.home / ".config" / "systemd" / "user" / "furokuya.service"
        self.tools = tmp_path / "tools"
        self.calls_file = tmp_path / "calls.log"
        self.calls_file.write_text("", encoding="utf-8")
        self.events = tmp_path / "events"
        self.events.write_text("", encoding="utf-8")
        self.offline = tmp_path / "offline"
        self.served = tmp_path / "served"
        self.served.mkdir()
        self.processes: list = []
        self.script = SCRIPT
        (tmp_path / "os-release").write_text("ID=somelinux\n", encoding="utf-8")
        write_script(self.tools / "curl", f"""#!/bin/bash
echo "curl $*" >> "{self.calls_file}"
[ -e "{self.offline}" ] && exit 6
out=/dev/stdout url="${{*: -1}}"
while [ $# -gt 0 ]; do [ "$1" = -o ] && out="$2"; shift; done
name="$(printf '%s' "$url" | md5sum)"
cat "{self.served}/${{name%% *}}" > "$out" || exit 22
""")
        self.systemctl()
        write_script(self.tools / "steam", "#!/bin/sh\nexit 0\n")
        # The system Python: real, but it makes an empty environment at once.
        write_script(self.tools / "python3", f"""#!/bin/bash
if [ "$1 $2" = "-m venv" ]; then
    echo "venv $3" >> "{self.calls_file}"
    mkdir -p "$3/bin" && ln -s "{sys.executable}" "$3/bin/python3"
    exit
fi
exec -a "$0" "{sys.executable}" "$@"
""")
        # With an __init__.py, or the real pip further down the path would win.
        write_script(tmp_path / "modules" / "pip" / "__init__.py", "")
        write_script(tmp_path / "modules" / "pip" / "__main__.py", f"""
import os, sys
with open({str(self.calls_file)!r}, "a") as calls:
    calls.write("pip " + " ".join(sys.argv[1:]) + "\\n")
sys.exit(os.path.exists({str(self.offline)!r}))
""")
        for name in ("PySide6", "customtkinter", "vdf", "smbprotocol", "PIL", "requests"):
            write_script(tmp_path / "modules" / "stand-ins" / f"{name}.py", "")
        self.packages = [str(tmp_path / "modules"), *(path for path in sys.path if path.endswith("site-packages"))]
        self.serve_7zip()

    # ------------------------------------------------------------ what the internet has

    def serve(self, url: str, data: bytes) -> None:
        (self.served / hashlib.md5(url.encode()).hexdigest()).write_bytes(data)

    def serve_7zip(self, program: str = '#!/bin/sh\n[ "$1" = i ] || exit 7\necho "7-Zip from the test"\n') -> None:
        data = tar_file(self.tmp / "7z.tar.xz", {"7zz": program.encode(), "License.txt": b"license"}, "w:xz")
        self.serve(script_value("SEVEN_ZIP_URL"), data)
        self.script = SCRIPT.replace(script_value("SEVEN_ZIP_SHA256"), hashlib.sha256(data).hexdigest())

    def serve_source(self, source: Path, commit: str = COMMIT) -> None:
        self.serve(API, f'{{"sha": "{commit}"}}'.encode())
        path = self.tmp / "source.tar.gz"
        with tarfile.open(path, "w:gz", format=tarfile.PAX_FORMAT, pax_headers={"comment": commit}) as archive:
            archive.add(source, arcname=f"Furokuya-{commit}")
        self.serve(SOURCE_URL, path.read_bytes())

    # ------------------------------------------------------------ the source

    def source(self, name: str = "source", *, app: bool = False) -> Path:
        """A copy of this repository. With ``app``, the window and the daemon are the stand-in, and a version file names it."""
        path = self.tmp / name
        for folder in ("furokuya", "assets", "scripts"):
            shutil.copytree(ROOT / folder, path / folder, ignore=shutil.ignore_patterns("__pycache__"))
        for file in ("furokuya.py", "vndb_steam_database.json"):
            shutil.copy(ROOT / file, path / file)
        write_script(path / "install.sh", self.script)
        if app:
            # It needs none of Furokuya's packages, so starting Python for it is quick.
            self.packages = [str(self.tmp / "modules"), str(self.tmp / "modules" / "stand-ins")]
            (path / "furokuya" / "__init__.py").write_text("", encoding="utf-8")
            (path / "furokuya" / "__main__.py").write_text(f"VERSION = {name!r}\n{APP}", encoding="utf-8")
            (path / "furokuya" / "qt" / "display.py").write_text("def qt_problem():\n    return None\n", encoding="utf-8")
            (path / "scripts" / "add_to_steam.py").write_text(
                "import sys\nsys.exit('--steam-running' in sys.argv)\n", encoding="utf-8"  # 1: Steam does not run
            )
            (path / "vndb_steam_database.json").write_text("{}", encoding="utf-8")
            for folder in ("furokuya", "assets", "scripts"):
                (path / folder / "which.txt").write_text(name, encoding="utf-8")
        return path

    # ------------------------------------------------------------ running

    def systemctl(self, active: str = "inactive", on: str = "") -> None:
        write_script(self.tools / "systemctl", f"""#!/bin/bash
echo "systemctl $*" >> "{self.calls_file}"
case "$2" in is-active) echo {active}; [ {active} = active ]; exit ;; esac
{on}
exit 0
""")

    def env(self, **extra) -> dict:
        return {
            "HOME": str(self.home), "PATH": f"{self.tools}:/usr/bin:/bin", "LC_ALL": "C.UTF-8",
            "PYTHONPATH": os.pathsep.join(self.packages), "PYTHONDONTWRITEBYTECODE": "1",
            "FUROKUYA_OS_RELEASE": str(self.tmp / "os-release"), "APP_EVENTS": str(self.events), "TMPDIR": str(self.tmp), **extra,
        }

    def install(self, source: Path, **kwargs) -> subprocess.CompletedProcess:
        return self.run(["bash", str(source / "install.sh")], **kwargs)

    def run(self, command: list, *, env=None, cwd=None, data: bytes = b"") -> subprocess.CompletedProcess:
        done = subprocess.run(
            command, env=self.env(**(env or {})), cwd=cwd or self.tmp, input=data,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60,
        )
        done.stdout = done.stdout.decode("utf-8", errors="replace")
        return done

    def start(self, *args, **env) -> subprocess.Popen:
        """The installed Furokuya, once it says that it runs."""
        before = len(self.started())
        process = subprocess.Popen(
            [str(self.launcher), *args], env=self.env(**env), cwd=self.home, start_new_session=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        self.processes.append(process)
        self.wait_for(lambda: len(self.started()) > before, "the start of Furokuya")
        return process

    def started(self) -> list:
        return [line for line in self.events.read_text(encoding="utf-8").splitlines() if line.startswith("started")]

    def calls(self, word: str = "") -> list:
        return [line for line in self.calls_file.read_text(encoding="utf-8").splitlines() if line.startswith(word)]

    @staticmethod
    def wait_for(done, what: str, seconds: float = 20.0) -> None:
        end = time.monotonic() + seconds
        while not done():
            assert time.monotonic() < end, f"timed out: {what}"
            time.sleep(0.02)

    def installed(self, skip: tuple = ("venv", "furokuya.log", ".furokuya-install.lock", ".furokuya-setup.lock", script_value("PY_DIR"))) -> dict:
        return {
            str(path.relative_to(self.install_dir)): path.read_bytes()
            for path in sorted(self.install_dir.rglob("*"))
            if path.is_file() and path.relative_to(self.install_dir).parts[0] not in skip
        }

    def versions(self) -> set:
        """Which source each part of the installed Furokuya is from."""
        return {(self.install_dir / folder / "which.txt").read_text() for folder in ("furokuya", "assets", "scripts")}

    def started_version(self) -> str:
        """Start the installed stand-in. Returns the source it is from."""
        before = len(self.started())
        result = self.run([str(self.launcher), "--version"])
        assert result.returncode == 0 and len(self.started()) == before + 1, result.stdout
        return self.started()[-1].split()[1]

    def leftovers(self) -> list:
        return sorted(
            path.name for folder in (self.install_dir, self.install_dir / "bin") for path in folder.iterdir()
            if ".furokuya-" in path.name and not path.name.endswith(".lock") or path.name in ("venv.new", "venv.old")
        )

    def clean_up(self) -> None:
        for process in self.processes:
            process.poll() is None and process.kill()
            process.wait()
        for entry in Path("/proc").glob("[0-9]*"):
            try:
                if f"HOME={self.home}\0".encode() in (entry / "environ").read_bytes():
                    os.kill(int(entry.name), signal.SIGKILL)
            except OSError:
                pass
