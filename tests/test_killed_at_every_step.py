"""Furokuya is killed (SIGKILL) before each single file operation of a patch or restore.

Each time the game must be complete afterwards, the saves there, the backup
usable, and the next action must work and leave nothing behind. What a power
loss does to files that were not flushed cannot be tested like this; see
test_swap_flush.py for that.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


def _steps(tmp_path: Path, *args: str) -> int:
    run = subprocess.run(
        [sys.executable, "-m", "tests._crash_driver", str(tmp_path), *args],
        cwd=REPO, env={**os.environ, "HOME": str(tmp_path / "home")}, capture_output=True, text=True, timeout=120,
    )
    assert run.returncode == 0, run.stderr[-3000:]
    return int(re.fullmatch(r"(\d+) steps", run.stdout.strip()).group(1))


@pytest.mark.parametrize("action", ["patch", "second-patch", "restore", "steam-restore"])
def test_the_game_survives_a_kill_at_every_step(tmp_path, action):
    # At least the two renames, the flushes before and after them, and the deletes of the old copy.
    assert _steps(tmp_path, action) > 40


@pytest.mark.parametrize("action", ["patch", "second-patch", "restore", "steam-restore"])
def test_the_game_survives_with_a_light_backup(tmp_path, action):
    assert _steps(tmp_path, action, "light") > 30


@pytest.mark.parametrize("action", ["patch", "restore"])
def test_the_game_survives_on_a_drive_without_hardlinks(tmp_path, action):
    assert _steps(tmp_path, action, "no-hardlinks") > 40
    assert _steps(tmp_path / "light", action, "no-hardlinks", "light") > 30
