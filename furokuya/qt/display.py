"""What the window needs from the system: a display, Qt's libraries, and a way to draw.

Qt ends the whole program when one of them is missing. So they are looked at before Qt starts, and Furokuya says
in one sentence what is wrong.
"""

from __future__ import annotations

import ctypes
import logging
import os
import re
from pathlib import Path
from typing import List, Optional

from ..steamos_helper import SteamOSHelper

logger = logging.getLogger(__name__)

_HEADLESS = frozenset((
    "offscreen", "minimal", "minimalegl", "vnc", "linuxfb", "eglfs", "vkkhrdisplay",
))
_NOT_FOUND = re.compile(r"(\S+\.so[.\d]*): cannot open shared object file")


def _platform_name() -> str:
    raw = os.environ.get("QT_QPA_PLATFORM", "")
    return raw.split(";")[0].split(":")[0].strip()


def _x_display_open(display: str) -> bool:
    tail = display.rsplit(":", 1)[-1]
    number = tail.split(".")[0]
    if not number.isdigit():
        return False
    return Path(f"/tmp/.X11-unix/X{number}").exists()


def _wayland_open(name: str) -> bool:
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    if not name or not runtime:
        return False
    return Path(runtime, name).exists()


def display_problem() -> Optional[str]:
    """The phrase for a missing display, or None when Qt has somewhere to draw.

    A headless platform (``offscreen`` and the like) counts as a display: the
    tests and the picture tools use it. Qt aborts when it is asked to open a
    real screen that is not there, so this is decided before ``QGuiApplication``.
    """
    platform = _platform_name()
    if platform in _HEADLESS or platform.startswith("minimal"):
        return None
    display = os.environ.get("DISPLAY", "")
    wayland = os.environ.get("WAYLAND_DISPLAY", "")
    x_open = bool(display) and _x_display_open(display)
    wayland_open = _wayland_open(wayland)
    if platform == "xcb":
        if x_open:
            return None
    elif platform.startswith("wayland"):
        if wayland_open:
            return None
    elif platform in ("", "auto"):
        if x_open or wayland_open:
            return None
    else:
        return None
    if not display and not wayland:
        return "no display name"
    return "couldn't connect to display"


def platform_choice() -> List[str]:
    """What Qt's command line says about the kind of window. Nothing: Qt chooses.

    Game Mode shows X11 windows, and its focus and its keyboard work with those.
    """
    if not _platform_name() and SteamOSHelper.is_game_mode() and _x_display_open(os.environ.get("DISPLAY", "")):
        return ["-platform", "xcb"]
    return []


def _sentence(error: BaseException) -> str:
    found = _NOT_FOUND.search(str(error))
    if found is None:
        return f"Furokuya cannot open its window because Qt cannot be loaded ({error})."
    return (
        f"Furokuya cannot open its window because the system library {found.group(1)} is missing. "
        "Install it with the package manager of your system."
    )


def _plugins() -> List[str]:
    """The names of the plugins one of which has to work, as far as that can be told without starting Qt."""
    platform = _platform_name()
    if platform in _HEADLESS or platform.startswith("minimal"):
        return []
    if platform == "xcb" or platform.startswith("wayland"):
        return ["xcb" if platform == "xcb" else "wayland"]
    wayland = _wayland_open(os.environ.get("WAYLAND_DISPLAY", ""))
    x = _x_display_open(os.environ.get("DISPLAY", ""))
    return [name for name, there in (("wayland", wayland), ("xcb", x)) if there] or ["xcb", "wayland"]


def qt_problem() -> Optional[str]:
    """Why Qt cannot open a window here, in one sentence, or None.

    Loads what Qt would load, so nothing has to be known about which version of Qt needs what. ``install.sh`` asks
    this too, before it replaces a version that works.
    """
    try:
        import PySide6
        from PySide6 import QtQuick, QtQuickControls2  # noqa: F401
    except ImportError as exc:
        return _sentence(exc)
    folder = Path(PySide6.__file__).parent / "Qt" / "plugins" / "platforms"
    problem = None
    for plugin in _plugins():
        for path in sorted(folder.glob(f"libq{plugin}*.so")):
            try:
                ctypes.CDLL(str(path))
                return None
            except OSError as exc:
                problem = problem or _sentence(exc)
                logger.warning("Qt cannot use %s: %s", path.name, exc)
    return problem


def draw_without_a_graphics_card() -> None:
    """Let Qt draw with the processor when OpenGL does not work. Call it before the first window."""
    from PySide6.QtGui import QOffscreenSurface, QOpenGLContext
    from PySide6.QtQuick import QQuickWindow, QSGRendererInterface

    if os.environ.get("QT_QUICK_BACKEND") or os.environ.get("QSG_RHI_BACKEND") or _platform_name() in _HEADLESS:
        return
    context, surface = QOpenGLContext(), QOffscreenSurface()
    surface.create()
    if context.create() and context.makeCurrent(surface):
        context.doneCurrent()
        return
    logger.warning("OpenGL does not work here, so the window is drawn without the graphics card. Motion can be slower.")
    QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Software)
