"""The hints name the buttons of a pad from the first press on it until the last pad is unplugged."""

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


def said(app):
    return app.lbl_prompt_hints.cget("text").split("  ")[0]


def test_the_keys_are_named_until_the_pad_is_used_and_after_it_is_gone(app, pads):
    plug, unplug = pads
    app.update_controller_prompts()
    plug("js0")
    plug("js1")
    pump(app, lambda: len(app.controller_manager._open_devices) == 2)
    app.update()
    assert said(app) == "Enter"  # it is there, but nobody uses it
    app._handle_pad_action(cm.ACTION_DOWN)
    assert said(app) == "A"
    unplug("js0")
    pump(app, lambda: list(map(os.path.basename, app.controller_manager._open_devices)) == ["js1"])
    app.update()
    assert said(app) == "A"  # one pad is left
    unplug("js1")
    pump(app, lambda: said(app) == "Enter")


def test_the_names_stay_while_the_window_is_not_focused(app, pads):
    plug, _unplug = pads
    app.update_controller_prompts()
    plug("js0")
    pump(app, app.controller_manager.has_device)
    app._handle_pad_action(cm.ACTION_DOWN)
    app.controller_manager.set_active(False)  # another window has the focus: the pads are closed
    assert not app.controller_manager.has_device()
    app._sync_layout()
    app.update()
    assert said(app) == "A"


def test_game_mode_names_the_pad_without_one(app, pads, monkeypatch):
    monkeypatch.setattr(SteamOSHelper, "is_game_mode", lambda *a: True)
    app.update_controller_prompts()
    assert said(app) == "A"
