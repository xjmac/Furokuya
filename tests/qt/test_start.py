"""The start does what the old command line does before the window is shown."""

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from PySide6.QtGui import QGuiApplication, QOpenGLContext
from PySide6.QtQuick import QQuickWindow, QSGRendererInterface

from furokuya import cli
from furokuya.qt import app, display
from furokuya.vndb_scanner import VNDBScanner

ROOT = Path(__file__).resolve().parents[2]


def _env(home: Path, **extra) -> dict:
    env = os.environ.copy()
    env["HOME"] = str(home)
    env["XDG_CONFIG_HOME"] = str(home / ".config")
    env["XDG_CACHE_HOME"] = str(home / ".cache")
    env["XDG_DATA_HOME"] = str(home / ".local" / "share")
    env["XDG_STATE_HOME"] = str(home / ".local" / "state")
    env.update(extra)
    return env


def test_wrappers_then_the_window_then_the_thread_switch(monkeypatch):
    order = []
    real_open = app.open_window

    def open_and_note(**kwargs):
        order.append("open")
        opened = real_open(**kwargs)
        opened.host.after_closing = lambda: order.append("after")
        return opened

    monkeypatch.setattr(app, "open_window", open_and_note)
    monkeypatch.setattr(cli, "_refresh_wrappers", lambda: order.append("wrappers"))
    monkeypatch.setattr(app, "_favor_the_window", lambda: order.append("favor"))
    monkeypatch.setattr(QGuiApplication, "exec", lambda self: order.append("exec") or 0)
    cli.main([])
    assert order == ["wrappers", "open", "favor", "exec", "after"]


def test_list_and_daemon_do_not_open_the_window(monkeypatch):
    monkeypatch.setattr(app, "open_window", lambda **kwargs: (_ for _ in ()).throw(AssertionError("window")))
    monkeypatch.setattr(cli, "cmd_list_games", lambda args: 0)
    monkeypatch.setattr("furokuya.ipc_service.run_ipc_server", lambda: 0)
    cli.main(["--list"])
    cli.main(["--daemon"])


def test_offscreen_counts_as_a_display(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    assert display.display_problem() is None


@pytest.fixture
def no_screen(monkeypatch):
    for name in ("QT_QPA_PLATFORM", "DISPLAY", "WAYLAND_DISPLAY"):
        monkeypatch.delenv(name, raising=False)


def test_no_display_name(no_screen):
    assert display.display_problem() == "no display name"


def test_a_display_that_is_not_there(no_screen, monkeypatch):
    monkeypatch.setenv("DISPLAY", ":987")
    assert display.display_problem() == "couldn't connect to display"


def test_no_display_refreshes_wrappers_and_does_not_open(no_screen, monkeypatch):
    order = []
    monkeypatch.setattr(cli, "_refresh_wrappers", lambda: order.append("wrappers"))
    monkeypatch.setattr(app, "run", lambda: order.append("open"))
    with pytest.raises(SystemExit) as ended:
        cli.main([])
    assert ended.value.code == 1 and order == ["wrappers"]


def test_a_broken_qt_stops_before_the_wrappers(monkeypatch):
    order = []
    monkeypatch.setattr(display, "qt_problem", lambda: "Qt cannot be loaded.")
    monkeypatch.setattr(cli, "_say_in_a_window", order.append)
    monkeypatch.setattr(cli, "_refresh_wrappers", lambda: order.append("wrappers"))
    monkeypatch.setattr(app, "run", lambda: order.append("open"))
    with pytest.raises(SystemExit) as ended:
        cli.main([])
    assert ended.value.code == 1 and order == ["Qt cannot be loaded."]


def test_the_window_does_not_load_the_old_one_or_tk(tmp_path):
    script = tmp_path / "start.py"
    script.write_text(textwrap.dedent("""
        import gc
        import sys
        from PySide6.QtGui import QGuiApplication
        from furokuya import cli
        QGuiApplication.exec = lambda self: 0
        cli.main([])
        bad = [name for name in sys.modules if name.split(".")[0] in ("tkinter", "customtkinter")
               or name == "furokuya.gui" or name.startswith("furokuya.gui.")]
        print("INTERVAL", sys.getswitchinterval())
        print("BAD", bad)
        print("FREEZE", gc.get_freeze_count() > 0 if hasattr(gc, "get_freeze_count") else True)
    """))
    home = tmp_path / "home"
    done = subprocess.run(
        [sys.executable, str(script)],
        cwd=ROOT, env=_env(home, QT_QPA_PLATFORM="offscreen"), capture_output=True, text=True, timeout=60,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines()[-3:] == ["INTERVAL 0.0005", "BAD []", "FREEZE True"]
    assert [path.name for path in (home / ".cache").iterdir()] == ["furokuya"]  # Qt makes no folder of its own


# -- what Qt needs


def _broken(name: str) -> OSError:
    return OSError(f"{name}: cannot open shared object file: No such file or directory")


@pytest.mark.parametrize("platform", ["xcb", "wayland"])
def test_a_missing_system_library_is_named(monkeypatch, platform):
    monkeypatch.setenv("QT_QPA_PLATFORM", platform)
    tried = []

    def load(path):
        tried.append(Path(path).name)
        raise _broken("libsample-cursor.so.0")

    monkeypatch.setattr(display.ctypes, "CDLL", load)
    said = display.qt_problem()
    assert said.startswith("Furokuya cannot open its window because the system library libsample-cursor.so.0 is missing.")
    assert tried and all(platform in name for name in tried)


def test_one_way_to_a_screen_is_enough(no_screen, monkeypatch, tmp_path):
    (tmp_path / "wayland-7").touch()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-7")
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(display, "_x_display_open", lambda _display: True)

    def load(path):
        if "wayland" in path:
            raise _broken("libsample-client.so.0")

    monkeypatch.setattr(display.ctypes, "CDLL", load)
    assert display.qt_problem() is None


@pytest.mark.parametrize("error, said", [
    ("libEGL.so.1: cannot open shared object file: No such file or directory", "the system library libEGL.so.1 is missing"),
    ("No module named 'PySide6'", "Qt cannot be loaded (No module named 'PySide6')"),
    ("/lib/libc.so.6: version `GLIBC_2.99' not found", "Qt cannot be loaded (/lib/libc.so.6: version `GLIBC_2.99' not found)"),
])
def test_a_qt_that_cannot_be_loaded_is_said(monkeypatch, error, said):
    class Broken:
        def find_spec(self, name, _path, _target=None):
            if name.startswith("PySide6"):
                raise ImportError(error)

    for name in [name for name in sys.modules if name.split(".")[0] == "PySide6"]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setattr(sys, "meta_path", [Broken(), *sys.meta_path])
    assert said in display.qt_problem()


def test_everything_is_there():
    assert display.qt_problem() is None


@pytest.mark.parametrize("game_mode, given, chosen", [
    (True, "", ["-platform", "xcb"]), (False, "", []), (True, "wayland", []),
])
def test_game_mode_gets_an_x11_window(monkeypatch, game_mode, given, chosen):
    monkeypatch.setenv("QT_QPA_PLATFORM", given)
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(display, "_x_display_open", lambda _display: True)
    monkeypatch.setattr(display.SteamOSHelper, "is_game_mode", staticmethod(lambda: game_mode))
    assert display.platform_choice() == chosen


@pytest.mark.parametrize("works", [True, False])
def test_without_opengl_the_processor_draws(monkeypatch, works):
    chosen = []
    monkeypatch.setenv("QT_QPA_PLATFORM", "xcb")  # only for the question; this test has its own screen
    for name in ("QT_QUICK_BACKEND", "QSG_RHI_BACKEND"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(QOpenGLContext, "create", lambda self: works)
    monkeypatch.setattr(QOpenGLContext, "makeCurrent", lambda self, _surface: works)
    monkeypatch.setattr(QOpenGLContext, "doneCurrent", lambda self: None)
    monkeypatch.setattr(QQuickWindow, "setGraphicsApi", staticmethod(chosen.append))
    display.draw_without_a_graphics_card()
    assert chosen == ([] if works else [QSGRendererInterface.GraphicsApi.Software])


def test_qt_keeps_its_own_files_with_the_others(empty):
    assert "QML_DISK_CACHE_PATH" not in os.environ  # it is not for the programs that Furokuya starts
    assert empty.window.graphicsConfiguration().pipelineCacheSaveFile() == str(VNDBScanner.CACHE_FILE.parent / "shaders")
