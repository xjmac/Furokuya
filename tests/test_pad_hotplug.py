"""The button hints follow the pad: they come when one is plugged in and go when it is unplugged."""

import os

import pytest

from tests._window import open_window, pump
from vnpatchmanager import controller_manager as cm
from vnpatchmanager.steamos_helper import SteamOSHelper


@pytest.fixture
def pads(tmp_path, monkeypatch):
    folder = tmp_path / "input"
    folder.mkdir()
    monkeypatch.setattr(cm.GamepadControllerManager, "JOYSTICK_GLOB", str(folder / "js*"))
    monkeypatch.setattr(cm, "HOTPLUG_INTERVAL", 0.05)
    keepers = {}

    def plug(name):
        os.mkfifo(folder / name)
        keepers[name] = os.open(folder / name, os.O_RDWR | os.O_NONBLOCK)

    def unplug(name):
        os.unlink(folder / name)
        os.close(keepers.pop(name))

    yield plug, unplug
    for fd in keepers.values():
        os.close(fd)


@pytest.fixture
def app(pads, temp_config_dir):
    with open_window() as window:
        window._app_has_focus = lambda: True  # a test window may never get the real focus
        yield window


def test_hints_come_and_go_with_the_pad(app, pads):
    plug, unplug = pads
    assert not app.lbl_prompt_hints.winfo_ismapped()
    plug("js0")
    pump(app, app.lbl_prompt_hints.winfo_ismapped)
    plug("js1")
    unplug("js0")
    pump(app, lambda: list(map(os.path.basename, app.controller_manager._open_devices)) == ["js1"])
    app.update()
    assert app.lbl_prompt_hints.winfo_ismapped()  # one pad is left
    unplug("js1")
    pump(app, lambda: not app.lbl_prompt_hints.winfo_ismapped())


def test_hints_stay_while_the_window_is_not_focused(app, pads):
    plug, _unplug = pads
    plug("js0")
    pump(app, app.lbl_prompt_hints.winfo_ismapped)
    app.controller_manager.set_active(False)  # another window has the focus: the pads are closed
    assert not app.controller_manager.has_device()
    app._sync_layout()
    app.update()
    assert app.lbl_prompt_hints.winfo_ismapped()


def test_hints_stay_in_game_mode_without_a_pad(app, pads, monkeypatch):
    monkeypatch.setattr(SteamOSHelper, "is_game_mode", lambda *a: True)
    app._sync_hint_bar()
    app.update()
    assert app.lbl_prompt_hints.winfo_ismapped()
