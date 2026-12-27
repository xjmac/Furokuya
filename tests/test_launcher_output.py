"""Where the installed launcher sends the output of the window, the daemon and commands such as ``--list``."""

import os
import pty
import socket
import subprocess
from pathlib import Path

import pytest

from tests._installed import RealInstall, write_script
from tests.test_launcher_runtime import Install

# Prints what it was started with, to both streams.
TALKS = '''#!/bin/bash
case "$1 $2" in
  "-m furokuya") echo "OUT ${*:3}"; echo "ERR ${*:3}" >&2; exit 4 ;;
esac
exit 1
'''


@pytest.fixture
def install(tmp_path):
    made = RealInstall(tmp_path)
    python = made.dir / "venv" / "bin" / "python3"
    python.unlink()
    write_script(python, TALKS)
    made.stamp()
    return made


@pytest.mark.parametrize("args", [("--list",), ("-l",), ("--lis", "-d"), ("--version",), ("--help",), ("--sync-vndb",),
                                  ("--no-such-option",), ("--daemon", "--list"), ("extra",)])
def test_commands_print_to_their_caller(install, args):
    result = install.run(*args)
    line = " ".join(args)
    assert (result.stdout, result.stderr, result.returncode) == (f"OUT {line}\n", f"ERR {line}\n", 4)
    assert not install.log.exists()


@pytest.mark.parametrize("args", [(), ("--debug",), ("-d",), ("--daemon",), ("--service", "-d"), ("--daem",)])
def test_the_window_and_a_daemon_write_to_the_log(install, args):
    result = install.run(*args)
    assert (result.stdout, result.stderr, result.returncode) == ("", "", 4)
    line = " ".join(("", *args))
    assert install.log.read_text(encoding="utf-8") == f"OUT{line or ' '}\nERR{line or ' '}\n"


def test_a_repair_never_writes_into_the_output_of_a_command(tmp_path):
    first = Install(tmp_path)
    result = first.run("--list")
    assert result.returncode == 0 and "stub-pip" in first.log_text()
    assert result.stdout == "" and "Preparing Furokuya's Python environment" in result.stderr


@pytest.mark.parametrize("args, window", [(("--list",), False), (("--furokuya-setup",), False), ((), True)])
def test_only_the_window_shows_its_error_in_a_window(tmp_path, args, window):
    broken = Install(tmp_path)
    result = broken.run(*args, offline=True)
    assert result.returncode == 1
    assert ("NOTICE" in broken.calls()) is window
    if not window:
        assert "could not be downloaded" in result.stderr
    assert "ERROR: " in broken.log_text()


# ------------------------------------------------------------------ the journal


@pytest.mark.parametrize("stream", ["right", "of another program"])
def test_the_daemon_leaves_its_output_to_the_journal(install, stream):
    ours, theirs = socket.socketpair()  # systemd connects a unit to the journal with a socket
    with ours, theirs:
        found = os.fstat(theirs.fileno())
        name = f"{found.st_dev}:{found.st_ino}" if stream == "right" else "8:12345"
        subprocess.run([str(install.launcher), "--daemon"], env=install.env(JOURNAL_STREAM=name), cwd=install.home,
                       stdin=subprocess.DEVNULL, stdout=theirs, stderr=theirs, timeout=30)
        theirs.shutdown(socket.SHUT_RDWR)
        journal = b"".join(iter(lambda: ours.recv(4096), b"")).decode()
    if stream == "right":
        assert journal == "OUT --daemon\nERR --daemon\n" and not install.log.exists()
    else:
        assert journal == "" and "OUT --daemon" in install.log.read_text(encoding="utf-8")


def test_with_a_terminal_everything_stays_there(install):
    main, side = pty.openpty()
    with os.fdopen(main, "rb", buffering=0) as screen:
        subprocess.run([str(install.launcher)], env=install.env(), stdin=side, stdout=side, stderr=side, timeout=30)
        os.close(side)
        assert b"OUT" in screen.read(4096)
    assert not install.log.exists()


# ------------------------------------------------------------------ rotation


def _lines(path: Path) -> list:
    return path.read_text(encoding="utf-8").splitlines()


def test_a_log_another_furokuya_writes_to_is_emptied_not_moved(install):
    install.log.write_text("x" * (1 << 20) + "\nlast old line\n", encoding="utf-8")
    writer = subprocess.Popen(["bash", "-c", 'exec >> "$1"; echo started; read -r _; echo "after the rotation"', "_", str(install.log)],
                              stdin=subprocess.PIPE)
    try:
        while "started" not in install.log.read_text(encoding="utf-8")[-50:]:
            pass
        install.run()
    finally:
        writer.communicate(b"\n", timeout=20)
    assert _lines(install.log)[-1] == "after the rotation" and "OUT" in _lines(install.log)[0]
    assert _lines(install.log.with_name("furokuya.log.1"))[-2:] == ["last old line", "started"]
    assert not list(install.dir.glob("*.furokuya-partial"))
