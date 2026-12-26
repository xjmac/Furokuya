"""A virtual display for each worker of ``pytest -n``.

The keyboard focus belongs to the display, so window tests that share one take it from each other.
"""

import os
import shutil
import subprocess


def start(env=os.environ):
    """In a worker, start an Xvfb and make it the display. Returns it, or None where none is needed.

    Without a display none is started: the window tests are to be skipped then. Without
    Xvfb the workers share the display there is.
    """
    if not env.get("PYTEST_XDIST_WORKER") or not env.get("DISPLAY") or not shutil.which("Xvfb"):
        return None
    read, write = os.pipe()
    try:
        # -noreset: by default it starts afresh when its last window closes, and refuses the next one meanwhile.
        server = subprocess.Popen(
            ["Xvfb", "-displayfd", str(write), "-screen", "0", "1280x1024x24", "-nolisten", "tcp", "-noreset"],
            pass_fds=[write], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    finally:
        os.close(write)
    with os.fdopen(read) as answer:
        number = answer.readline().strip()  # empty when it ended without a display
    if not number:
        raise RuntimeError(f"Xvfb did not start (exit code {server.wait()})")
    env["DISPLAY"] = f":{number}"
    return server


def stop(server):
    if server is not None:
        server.terminate()
        server.wait()
