"""Turning Steam's debugging connection on and off, the question about it, and what the uninstaller leaves."""

import os
import socket
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from furokuya import steam_connection, steam_live
from furokuya.qt import connection_question
from tests.test_uninstall_script import machine  # noqa: F401 - a fixture


@pytest.fixture
def root(tmp_path, temp_config_dir):
    folder = tmp_path / "Steam"
    folder.mkdir()
    return folder


def switch(root):
    return root / steam_connection.SWITCH


# ------------------------------------------------------------ the file


def test_on_and_off_again(root):
    assert not steam_connection.is_on(root) and not steam_connection.is_on(None)
    steam_connection.turn_on(root)
    assert switch(root).read_bytes() == b"" and steam_connection.is_on(root) and steam_connection.is_ours(root)
    assert steam_connection.turn_off(root)
    assert not switch(root).exists() and not steam_connection._note_file().exists()


def test_a_file_that_was_there_before_stays(root):
    switch(root).touch()
    steam_connection.turn_on(root)
    assert not steam_connection.is_ours(root) and not steam_connection.turn_off(root)
    assert switch(root).exists()


@pytest.mark.parametrize("since", ["touched", "decky"])
def test_a_file_that_others_need_too_stays(root, furokuya_isolation, since):
    steam_connection.turn_on(root)
    if since == "touched":
        os.utime(switch(root), ns=(1, 1))
    else:
        loader = furokuya_isolation.home / steam_connection.DECKY
        loader.parent.mkdir(parents=True)
        loader.touch()
    assert not steam_connection.turn_off(root) and switch(root).exists()


def test_without_the_note_nothing_is_turned_on(root, monkeypatch):
    monkeypatch.setattr(steam_connection, "atomic_write_text", MagicMock(side_effect=OSError("full")))
    with pytest.raises(OSError):
        steam_connection.turn_on(root)
    assert not switch(root).exists()


@pytest.mark.parametrize("on, runs, steam_answers, ports, state", [
    (False, False, False, "free", steam_connection.OFF),
    (True, False, False, "free", steam_connection.READY),
    (False, True, False, "free", steam_connection.OFF),
    (True, True, False, "free", steam_connection.RESTART),
    (True, True, False, "second free", steam_connection.RESTART),
    (True, True, False, "no second", steam_connection.TAKEN),
    (True, True, False, "taken", steam_connection.TAKEN),
    (True, True, True, "taken", steam_connection.ON),
    (False, True, True, "taken", steam_connection.ENDING),
])
def test_how_it_is_now(root, monkeypatch, on, runs, steam_answers, ports, state):
    if on:
        steam_connection.turn_on(root)
    monkeypatch.setattr(steam_live, "connect", lambda: MagicMock() if steam_answers else None)
    monkeypatch.setattr(socket, "create_connection", MagicMock(side_effect={
        "free": ConnectionRefusedError,
        "taken": None,
        "second free": [MagicMock(), ConnectionRefusedError],
        "no second": [MagicMock(), OSError("Cannot assign requested address")],
    }[ports]))
    assert steam_connection.state(root, runs) == state


# ------------------------------------------------------------ the question and the setting


def test_the_link_leads_to_the_part_of_the_guide():
    guide = (Path(__file__).parent.parent / "docs" / "GUIDE.md").read_text(encoding="utf-8")
    headings = [line.lstrip("# ").lower().replace(" ", "-") for line in guide.splitlines() if line.startswith("#")]
    assert connection_question.GUIDE.split("#")[1] in headings


# ------------------------------------------------------------ the uninstaller


@pytest.mark.parametrize("case", ["ours", "touched", "decky"])
def test_the_uninstaller_turns_off_only_what_furokuya_turned_on(machine, monkeypatch, case):  # noqa: F811
    monkeypatch.setattr(steam_connection.config_manager, "_get_config_dir", lambda: machine.config.parent)
    machine.native.mkdir(parents=True)
    steam_connection.turn_on(machine.native)
    if case == "touched":
        os.utime(switch(machine.native))
    elif case == "decky":
        loader = machine.home / steam_connection.DECKY
        loader.parent.mkdir(parents=True)
        loader.touch()
    result = machine.run()
    assert result.returncode == 0, result.stdout
    assert switch(machine.native).exists() is (case != "ours")
    assert ("Decky or another program" in result.stdout) is (case != "ours")
    assert not (machine.config.parent / steam_connection.NOTE).exists() and machine.config.exists()
