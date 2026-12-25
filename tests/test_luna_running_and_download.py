"""A running LunaTranslator is recognised and never replaced, and a download stops when it gets too big."""

import contextlib
import mmap
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from tests._luna_copies import OWN, app_dir, make_install, own_files, read, release
from vnpatchmanager import luna, running_game
from vnpatchmanager.exceptions import LunaError


@pytest.fixture
def share(tmp_path):
    return tmp_path / "Data (x86)" / "share"  # brackets are special characters for pgrep


# ------------------------------------------------------------------ recognising it


@contextlib.contextmanager
def _process(*argv, env=None):
    """A program that shows ``argv`` as its command line."""
    code = "import sys; print(1, flush=True); sys.stdin.read()"
    process = subprocess.Popen(
        [argv[0], "-c", code, *argv[1:]], executable=sys.executable, env={**os.environ, **(env or {})},
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
    )
    try:
        process.stdout.readline()
        yield process
    finally:
        process.stdin.close()
        process.wait(10)
        process.stdout.close()


@pytest.mark.parametrize("shown", ["unix", "wine", "wine lower case", "another drive", "helper", "argument"])
def test_a_running_luna_is_recognised(share, tmp_path, shown):
    app = make_install(share)
    exe = app / "LunaTranslator.exe"
    prefix = tmp_path / "pfx"
    (prefix / "dosdevices").mkdir(parents=True)
    (prefix / "dosdevices" / "e:").symlink_to(share)
    windows = "Z:" + str(exe).replace("/", "\\")
    argv = {
        "unix": [str(exe)],
        "wine": [windows],
        "wine lower case": [windows.lower()],
        "another drive": ["E:\\lunatranslator\\LunaTranslator_x64\\LunaTranslator.exe"],
        "helper": ["Z:" + str(app / "files/shared.exe").replace("/", "\\")],
        "argument": ["protontricks-launch", "--appid", "900001", str(exe)],
    }[shown]
    assert not luna.luna_is_running(share)
    with _process(*argv, env={"WINEPREFIX": str(prefix)}):
        assert luna.luna_is_running(share)
    assert not luna.luna_is_running(share)


def test_a_luna_that_hides_its_command_line_is_recognised_by_its_open_program_file(share):
    app = make_install(share)
    (app / "files/plugin.dll").write_bytes(b"x" * 8192)
    with open(app / "files/plugin.dll", "rb") as handle, mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ):
        assert not luna.luna_is_running(share)  # this process is VNPM itself
        with patch("vnpatchmanager.running_game.os.getpid", return_value=-1):
            assert luna.luna_is_running(share)


def test_other_programs_are_not_taken_for_luna(share):
    app = make_install(share)
    for argv in (
        ["Z:\\home\\user\\other\\LunaTranslator_x64\\LunaTranslator.exe"],
        ["editor", str(app / "userconfig/config.json")],
        ["Z:\\windows\\system32\\services.exe"],
    ):
        with _process(*argv):
            assert not luna.luna_is_running(share), argv


def test_without_proc_nothing_runs(share, tmp_path, monkeypatch):
    monkeypatch.setattr(running_game, "PROC_ROOT", tmp_path / "none")
    assert not luna.luna_is_running(share)


# ------------------------------------------------------------------ never replaced while it runs


def test_luna_started_during_the_download_is_not_replaced(share, monkeypatch):
    make_install(share)
    before = read(share)
    answers = iter([False, True])
    monkeypatch.setattr(luna, "luna_is_running", lambda *_a: next(answers))
    with release(), pytest.raises(LunaError, match="started in the meantime"):
        luna.install_luna(share_dir=share)
    assert read(share) == before


@pytest.mark.parametrize("action", ["install", "remove"])
def test_nothing_is_recovered_while_luna_runs(share, monkeypatch, action):
    make_install(share)
    (share / "lunatranslator").rename(share / "lunatranslator.vnpm-old")
    monkeypatch.setattr(luna, "luna_is_running", lambda *_a: True)
    with release(), pytest.raises(LunaError, match="running"):
        luna.install_luna(share_dir=share) if action == "install" else luna.remove_luna(share_dir=share)
    assert not (share / "lunatranslator").exists()


# ------------------------------------------------------------------ the size


def test_a_download_stops_as_soon_as_it_is_larger_than_announced(share):
    make_install(share)
    chunks = []

    def endless(chunk_size):
        while len(chunks) < 100:
            chunks.append(1)
            yield b"x" * 100

    answer = MagicMock(**{"iter_content.side_effect": endless})
    archive = share / "x.zip"
    with patch("vnpatchmanager.luna.requests.get", return_value=answer), pytest.raises(LunaError, match="larger"):
        luna._download_verified_zip("https://example.invalid/x", archive, size=250, sha256="0" * 64)
    assert len(chunks) == 3
    assert not archive.exists()
    answer.close.assert_called_once()


def test_an_absurd_size_is_refused_before_the_download(share):
    make_install(share)
    asset = {"name": luna.LUNA_ASSET_NAME, "size": 50 * 1024**3, "digest": "sha256:" + "ab" * 32,
             "browser_download_url": "https://example.invalid/luna.zip"}
    metadata = MagicMock(**{"json.return_value": {"tag_name": "v2", "assets": [asset]}})
    with patch("vnpatchmanager.luna.requests.get", return_value=metadata) as get, pytest.raises(LunaError, match="too large"):
        luna.install_luna(share_dir=share)
    assert get.call_count == 1
    assert own_files(share).items() >= OWN.items() and Path(app_dir(share) / "LunaTranslator.exe").is_file()
