"""Text keeps its size on a desktop that makes text larger: the layout is in the dots of the window and does not grow."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

import furokuya

_MEASURE = """
from tests.qt.helpers import close, find, opened, resize
window = opened()
resize(window, 1280, 800)
names = ("btnSearch", "btnScan", "footerHints", "btnSettings")
from tests.qt.helpers import seek
found = [item for item in (seek(window, name) for name in names) if item is not None]
sizes = [round(item.width()) for item in found]
def texts(item):
    if item.property("lineCount") is not None and item.property("text"):
        yield round(item.property("contentWidth"), 1), round(item.property("contentHeight"), 1)
    for child in item.childItems():
        yield from texts(child)
print(sizes, sorted(texts(window.window.contentItem())))
close(window)
"""


def _sizes(tmp_path, dpi: int) -> str:
    home = tmp_path / str(dpi)
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "QT_FONT_DPI": str(dpi), "HOME": str(home),
           "XDG_CONFIG_HOME": str(home / "config"), "XDG_CACHE_HOME": str(home / "cache"), "XDG_DATA_HOME": str(home / "data")}
    run = subprocess.run([sys.executable, "-c", _MEASURE], env=env, cwd=Path(furokuya.__file__).parents[1],
                         capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    return run.stdout


@pytest.mark.parametrize("dpi", [125, 200])
def test_text_keeps_its_size_on_a_desktop_that_makes_text_larger(tmp_path, dpi):
    normal = _sizes(tmp_path, 96)
    assert "(" in normal and _sizes(tmp_path, dpi) == normal
