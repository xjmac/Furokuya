"""install.sh is killed (SIGKILL), or one of its commands fails, at each single command that writes files.

Each time a Furokuya must be left that starts, all of one version, and the next
installation must work and leave nothing behind.
"""

import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from tests._installed import write_script
from tests._installer import DONE, Computer

TOOLS = ("cp", "mv", "rm", "mkdir", "ln", "chmod", "tar", "mktemp", "find")


def _break_at(computer: Computer, step: int, how: str) -> Path:
    """The ``step``-th command that writes a file fails, or the whole installation is killed right before it."""
    counter = computer.tmp / "count"
    counter.write_text("", encoding="utf-8")
    action = "kill -9 0" if how == "killed" else "exit 1"
    folder = computer.tmp / "breaking"
    for name in TOOLS:
        real = shutil.which(name, path="/usr/bin:/bin")
        write_script(folder / name, f"""#!/bin/bash
echo "{name} $*" >> "{counter}"
[ "$(wc -l < "{counter}")" = {step} ] && {{ {action}; }}
exec {real} "$@"
""")
    return folder


def _interrupted(tmp_path: Path, step: int, how: str, sources: list) -> int:
    """Runs one installation that is broken at ``step``. Returns the number of commands it got to."""
    computer = Computer(tmp_path / f"{how}-{step}")
    try:
        old, new = sources
        assert computer.install(old).returncode == 0
        folder = _break_at(computer, step, how)
        done = subprocess.run(
            ["bash", str(new / "install.sh")], env=computer.env(PATH=f"{folder}:{computer.tools}:/usr/bin:/bin"), cwd=tmp_path,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True, text=True, timeout=60,
        )
        steps = len((computer.tmp / "count").read_text().splitlines())
        where = f"{how} at step {step}: {(computer.tmp / 'count').read_text().splitlines()[-1]}\n{done.stdout}"
        if how == "failed" and done.returncode != 0:
            assert DONE not in done.stdout, where
        if done.returncode == 0:
            assert computer.versions() == {"new"}, where
        started = computer.started_version()  # this also finishes what was cut off
        assert computer.versions() == {started}, where
        assert not list(computer.install_dir.glob("*.furokuya-old")), where
        again = computer.install(new)
        assert again.returncode == 0 and DONE in again.stdout, where + again.stdout
        assert computer.started_version() == "new" and computer.versions() == {"new"}, where
        assert computer.leftovers() == [], where
        return steps
    finally:
        computer.clean_up()
        shutil.rmtree(computer.tmp)


@pytest.mark.parametrize("how", ["killed", "failed"])
def test_an_installation_that_stops_anywhere_leaves_a_furokuya_that_starts(tmp_path, how):
    maker = Computer(tmp_path / "maker")
    sources = [maker.source("old", app=True), maker.source("new", app=True)]
    steps = _interrupted(tmp_path, 10_000, how, sources)
    assert steps > 30
    with ThreadPoolExecutor(8) as pool:
        for result in [pool.submit(_interrupted, tmp_path, step, how, sources) for step in range(1, steps + 1)]:
            result.result()
