"""A luna-launch wrapper written by an older Furokuya is brought up to date, and nothing else is touched."""

import os
from unittest.mock import MagicMock

import pytest

from furokuya import cli, ipc_service, luna

OLDER = luna.WRAPPER_SCRIPT.split("set -u")[0] + 'set -u\n"$@"\n'


@pytest.fixture
def wrapper():
    exe = luna.luna_exe_path()
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"MZ")
    path = luna.write_wrapper()
    path.write_text(OLDER, encoding="utf-8")
    return path


def test_an_older_wrapper_is_replaced_by_a_rename(wrapper):
    # Bash reads a script while it runs: the old file must stay as it is.
    with open(wrapper, encoding="utf-8") as running:
        assert luna.refresh_wrapper() is True
        assert running.read() == OLDER
    assert luna.wrapper_is_full() and os.access(wrapper, os.X_OK)
    assert [path.name for path in wrapper.parent.iterdir()] == ["luna-launch"]
    written = wrapper.stat().st_mtime_ns
    assert luna.refresh_wrapper() is False and wrapper.stat().st_mtime_ns == written


@pytest.mark.parametrize("case", ["stub", "stub without luna", "luna removed", "missing", "another script", "a link"])
def test_anything_else_stays(wrapper, tmp_path, case):
    if case.startswith("stub"):
        luna.write_passthrough_wrapper()
    if case in ("stub without luna", "luna removed"):
        luna.luna_exe_path().unlink()
    if case == "missing":
        wrapper.unlink()
    if case == "another script":
        wrapper.write_text("#!/bin/sh\n# my own luna-launch\n", encoding="utf-8")
    if case == "a link":
        wrapper.rename(tmp_path / "real")
        wrapper.symlink_to(tmp_path / "real")
    before = wrapper.read_bytes() if wrapper.exists() else None
    assert luna.refresh_wrapper() is False
    assert (wrapper.read_bytes() if wrapper.exists() else None) == before


def test_a_wrapper_that_cannot_be_written_does_not_stop_furokuya(wrapper):
    wrapper.parent.chmod(0o555)
    try:
        assert luna.refresh_wrapper() is False
    finally:
        wrapper.parent.chmod(0o755)
    assert wrapper.read_text(encoding="utf-8") == OLDER


@pytest.mark.parametrize("mode", ["window", "old window", "daemon", "list"])
def test_the_window_and_the_daemon_refresh_it_when_they_start(wrapper, monkeypatch, mode):
    seen = []
    note = MagicMock(side_effect=lambda *_a: seen.append(luna.wrapper_is_full()))
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setattr("furokuya.qt.app.run", lambda: note() or 0)
    monkeypatch.setattr("furokuya.gui.FurokuyaApp", lambda: MagicMock(mainloop=note))
    monkeypatch.setattr("furokuya.gui.closing.close_on_signals", lambda _app: lambda: None)
    monkeypatch.setattr(ipc_service, "run_ipc_server", lambda: note() or 0)
    monkeypatch.setattr(cli, "cmd_list_games", lambda _args: note() or 0)
    cli.main({"window": [], "old window": ["--tk"], "daemon": ["--daemon"], "list": ["--list"]}[mode])
    assert seen == [mode != "list"]
