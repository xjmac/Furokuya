"""The small window that says why the installed Furokuya could not start."""

import os
import subprocess
import sys
import tkinter
from pathlib import Path

import pytest

from tests._isolation import has_display
from furokuya import launch_notice

SCRIPT = Path(launch_notice.__file__)
LOG = "/var/log/sample/furokuya.log"


@pytest.mark.parametrize(
    "args, text",
    [
        (["It is offline."], "It is offline."),
        (["It is offline.", LOG], f"It is offline.\n\nDetails are in {LOG}"),
        ([f"See {LOG}", LOG], f"See {LOG}"),
        (["  "], "Furokuya could not start."),
        ([], "Furokuya could not start."),
    ],
)
def test_the_text_without_a_display(args, text):
    """As the launcher runs it. It must also work where Furokuya's packages are missing (-I), and say that no window came."""
    env = {key: value for key, value in os.environ.items() if key not in ("DISPLAY", "WAYLAND_DISPLAY")}
    ended = subprocess.run([sys.executable, "-I", str(SCRIPT), *args], env=env, capture_output=True, text=True, timeout=30)
    assert ended.returncode == 3 and ended.stderr == text + "\n"


def test_the_window_shows_the_text_until_the_button_is_pressed(monkeypatch):
    seen = {}

    def use(root, _n=0):
        label, button = root.winfo_children()
        root.update()
        seen.update(title=root.title(), text=label.cget("text"), button=button.cget("text"))
        button.invoke()
        with pytest.raises(tkinter.TclError):
            root.winfo_exists()

    monkeypatch.setattr(tkinter.Tk, "mainloop", use)
    assert launch_notice.main(["It is offline.", LOG]) == 0
    assert seen == {
        "title": "Furokuya", "text": f"It is offline.\n\nDetails are in {LOG}", "button": "Close",
    }


PRESS_A_KEY = """
import sys, tkinter
from furokuya import launch_notice

def use(root, _n=0):
    root.focus_force()
    root.update()
    root.event_generate(sys.argv[1])
    try:
        root.winfo_exists()
    except tkinter.TclError:
        print("closed")

tkinter.Tk.mainloop = use
sys.exit(launch_notice.show("text"))
"""


@pytest.mark.parametrize("key", ["<Return>", "<KP_Enter>", "<Escape>", "<space>"])
def test_the_keys_a_pad_sends_close_the_window(key):
    """In a process of its own: Tk 8.6.13 crashes when it takes the focus after other windows were closed."""
    if not has_display():
        pytest.skip("no display; this process opens a window")
    ended = subprocess.run([sys.executable, "-c", PRESS_A_KEY, key], capture_output=True, text=True, timeout=30)
    assert (ended.returncode, ended.stdout) == (0, "closed\n"), ended.stderr


def test_a_python_without_tkinter(monkeypatch):
    monkeypatch.setitem(sys.modules, "tkinter", None)
    assert launch_notice.show("text") == 2
