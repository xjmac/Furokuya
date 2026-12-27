"""The installed launcher from install.sh in a folder of its own, with the real package behind it."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INSTALL = (ROOT / "install.sh").read_text(encoding="utf-8")


def launcher_text() -> str:
    body = INSTALL.split("cat >> \"${LAUNCHER}\" << 'EOF'\n", 1)[1].split("\nEOF\n", 1)[0]
    return f'#!/usr/bin/env bash\nPY_URL="https://example.invalid/python.tar.gz"\nPY_SHA256="0000"\nPY_DIR="python-2"\n{body}\n'


def write_script(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return path


class RealInstall:
    """``furokuya`` as installed. Its environment is the one of this test run, with the stamp of a finished one."""

    def __init__(self, tmp_path: Path, python: str = sys.executable):
        self.home = tmp_path / "home"
        self.dir = self.home / ".local" / "share" / "furokuya"
        self.launcher = write_script(self.dir / "bin" / "furokuya", launcher_text())
        shutil.copytree(ROOT / "furokuya", self.dir / "furokuya", ignore=shutil.ignore_patterns("__pycache__"))
        self.log = self.dir / "furokuya.log"
        self.tools = tmp_path / "tools"
        write_script(self.tools / "curl", "#!/bin/sh\nexit 6\n")
        self.os_release = tmp_path / "os-release"
        self.os_release.write_text("ID=somelinux\n", encoding="utf-8")
        (self.dir / "venv" / "bin").mkdir(parents=True)
        (self.dir / "venv" / "bin" / "python3").symlink_to(python)
        self.stamp()

    def stamp(self) -> None:
        digest = subprocess.run(["sha256sum", str(self.dir / "furokuya/requirements-lock.txt")], capture_output=True, text=True)
        base = (self.dir / "venv/bin/python3").resolve()
        text = f"base={base}\nlock={digest.stdout.split()[0]}\n"
        (self.dir / "venv" / ".furokuya-stamp").write_text(text, encoding="utf-8")

    def env(self, **extra) -> dict:
        packages = os.pathsep.join(path for path in sys.path if path.endswith("site-packages"))
        return {
            "HOME": str(self.home), "PATH": f"{self.tools}:/usr/bin:/bin", "LC_ALL": "C.UTF-8",
            "PYTHONPATH": packages, "FUROKUYA_OS_RELEASE": str(self.os_release), **extra,
        }

    def run(self, *args, cwd=None, **kwargs) -> subprocess.CompletedProcess:
        extra = kwargs.pop("env", {})
        return subprocess.run(
            [str(self.launcher), *map(str, args)], cwd=cwd or self.home, env=self.env(**extra),
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60, **kwargs,
        )
