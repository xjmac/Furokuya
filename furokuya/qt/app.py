"""Start Qt, the engine and the services, then run the window.

``cli.main`` has looked at the cache folder, the display and Qt itself before it calls ``run``. Then come the window,
the signal handlers, the thread switch and the first scan. ``after_closing`` runs once the window is gone.
"""

from __future__ import annotations

import gc
import logging
import os
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Optional, cast

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtGui import QFont, QFontDatabase, QGuiApplication, QIcon, QImage, QPixmap
from PySide6.QtQml import QQmlApplicationEngine, QQmlEngine
from PySide6.QtQuick import QQuickGraphicsConfiguration, QQuickWindow
from PySide6.QtQuickControls2 import QQuickStyle

from ..cli import _favor_the_window
from ..steamos_helper import SteamOSHelper
from ..version import APP_NAME
from ..vndb_scanner import VNDBScanner
from .closing import close_on_signals
from .collector import Collector
from .display import draw_without_a_graphics_card, platform_choice
from .errors import install_message_handler, qml_warnings
from .files import package_file
from .geometry import Geometry, choose_geometry
from .library import Library
from .provider import IconProvider, PictureProvider
from .services import build
from .theme import FONT_BODY, FONT_FAMILY, Theme
from .window import Host

logger = logging.getLogger(__name__)


@dataclass
class Opened:
    """What ``open_window`` keeps alive. The engine is deleted before the rest."""

    app: QGuiApplication
    engine: QQmlApplicationEngine
    host: Host
    theme: Theme
    provider: IconProvider
    pictures: PictureProvider
    window: QQuickWindow


def screen_size(app: object) -> tuple[int, int]:
    """The screen, or 1280×800 when it cannot be read. The compact rule then applies."""
    try:
        screen = app.primaryScreen()  # type: ignore[attr-defined]
        if screen is None:
            raise RuntimeError("no screen")
        size = screen.size()
        return int(size.width()), int(size.height())
    except Exception:
        return 1280, 800


def geometry_for(app: object) -> Geometry:
    width, height = screen_size(app)
    return choose_geometry(width, height, game_mode=SteamOSHelper.is_game_mode())


def load_fonts() -> str:
    """Register the package fonts. The family name is what QML asks for."""
    for name in ("ZenKakuGothicNew-Medium.ttf", "ZenKakuGothicNew-Bold.ttf"):
        path = package_file("fonts", name)
        if QFontDatabase.addApplicationFont(str(path)) < 0:
            logger.warning("Could not load the font %s", path)
    return FONT_FAMILY


def _icon_candidates() -> list[Path]:
    root = Path(__file__).resolve().parents[1]
    return [
        root / "assets" / "app_icon.png",
        package_file("assets", "app_icon.png"),
        Path.home() / ".local" / "share" / "furokuya" / "assets" / "app_icon.png",
        root / "assets" / "steam_icon.jpg",
    ]


def window_icon():
    """The first icon file that exists, at 64 pixels, or None."""
    from PIL import Image

    for path in _icon_candidates():
        if not path.is_file():
            continue
        try:
            image = Image.open(path).convert("RGBA").resize((64, 64), Image.Resampling.LANCZOS)
            raw = image.tobytes()
            qimage = QImage(raw, 64, 64, 64 * 4, QImage.Format.Format_RGBA8888).copy()
            # QIcon's signature names QImage, and then rejects one. A pixmap is what it takes.
            return QIcon(QPixmap.fromImage(qimage))
        except Exception as exc:
            logger.debug("Failed to set window icon: %s", exc)
    return None


def apply_geometry(window: object, geometry: Geometry) -> None:
    """Size the window. Game Mode's ``+0+0`` is the frame's corner: a platform with a frame reports the client a few pixels in."""
    window.setMinimumWidth(geometry.min_width)  # type: ignore[attr-defined]
    window.setMinimumHeight(geometry.min_height)  # type: ignore[attr-defined]
    window.resize(geometry.width, geometry.height)  # type: ignore[attr-defined]
    if geometry.origin:
        window.setFramePosition(QPoint(0, 0))  # type: ignore[attr-defined]


def _own_cache(name: str) -> Path:
    """Where Qt keeps what it prepared, for a faster next start. It would make a second cache folder otherwise."""
    return VNDBScanner.CACHE_FILE.parent / name


@contextmanager
def _cache_folder_of_qml() -> Iterator[None]:
    """Qt reads the name when it loads the first file, and keeps it. Programs that Furokuya starts must not get it."""
    name = "QML_DISK_CACHE_PATH"
    if name in os.environ:
        yield
        return
    os.environ[name] = str(_own_cache("qml"))
    try:
        yield
    finally:
        del os.environ[name]


def open_window(*, games: Optional[list] = None) -> Opened:
    """Build the window and show it. No scan and no signal handlers.

    The pad listener starts with the window. ``run`` adds the signals and the thread switch.

    The caller keeps the returned object. Dropping it while the engine is alive
    lets Python delete things the engine still draws with.
    """
    install_message_handler()
    QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_DisableShaderDiskCache)  # see ``_own_cache``
    existing = QGuiApplication.instance()
    app = cast(QGuiApplication, existing) if existing is not None else QGuiApplication(["furokuya", *platform_choice()])
    app.setApplicationName(APP_NAME)
    app.setDesktopFileName(APP_NAME.lower())  # furokuya.desktop, so the window gets its icon and name on Wayland
    app.setQuitOnLastWindowClosed(False)
    QQuickStyle.setStyle("Basic")
    family = load_fonts()
    font = QFont(family)
    font.setPixelSize(FONT_BODY)
    font.setWeight(QFont.Weight.Medium)
    app.setFont(font)
    icon = window_icon()
    # A second open in this process must not keep an icon the first one set.
    app.setWindowIcon(icon if icon is not None else QIcon())

    draw_without_a_graphics_card()
    services = build()
    theme = Theme(family, title=f"{APP_NAME} - Steam Deck & Linux Native")
    host = Host(services, games=games)
    provider = IconProvider()
    pictures = PictureProvider()
    host.pictures = pictures
    covers = cast(Library, host.library).covers
    engine = QQmlApplicationEngine()
    QQmlEngine.setObjectOwnership(provider, QQmlEngine.ObjectOwnership.CppOwnership)
    QQmlEngine.setObjectOwnership(pictures, QQmlEngine.ObjectOwnership.CppOwnership)
    QQmlEngine.setObjectOwnership(covers, QQmlEngine.ObjectOwnership.CppOwnership)
    # QML holds on to the values of a game's page, so they last as long as it does.
    host.game_page.view.setParent(engine)
    engine.addImageProvider("furokuya", provider)
    engine.addImageProvider("picture", pictures)
    engine.addImageProvider("covers", covers)
    engine.rootContext().setContextProperty("theme", theme)
    engine.rootContext().setContextProperty("host", host)
    engine.setInitialProperties({"theme": theme, "host": host})
    qml = Path(__file__).resolve().parent / "qml" / "Main.qml"
    with _cache_folder_of_qml():
        engine.load(qml.as_uri())
    roots = engine.rootObjects()
    if not roots:
        details = "\n".join(qml_warnings())
        raise RuntimeError(f"The window could not be loaded\n{details}")
    window = cast(QQuickWindow, roots[0])
    graphics = QQuickGraphicsConfiguration()
    graphics.setPipelineCacheLoadFile(str(_own_cache("shaders")))
    graphics.setPipelineCacheSaveFile(str(_own_cache("shaders")))
    window.setGraphicsConfiguration(graphics)
    host.attach(window)
    window.setIcon(icon if icon is not None else QIcon())
    geometry = geometry_for(app)
    apply_geometry(window, geometry)
    window.show()
    # Showing can move the frame. Game Mode asks for the corner again.
    if geometry.origin:
        apply_geometry(window, geometry)
    opened = Opened(app, engine, host, theme, provider, pictures, window)
    # Held here as well, so a caller that only keeps the window still owns the engine.
    window._furokuya_opened = opened  # type: ignore[attr-defined]
    return opened


def shutdown(opened: Opened) -> None:
    """Close the window, delete the engine, then drop what it was drawing with."""
    window = opened.window
    if window is not None and hasattr(window, "_furokuya_opened"):
        delattr(window, "_furokuya_opened")
    host = opened.host
    if host is not None and not host.closed:
        host._quit_when_closed = False
        host.destroy()
    engine = opened.engine
    opened.engine = None  # type: ignore[assignment]
    opened.window = None  # type: ignore[assignment]
    pictures = opened.pictures
    if engine is not None:
        engine.deleteLater()
        # Now, because no loop runs any more that would do it. A page that is still there goes on drawing, and asks
        # for things that Python is just taking apart.
        QCoreApplication.sendPostedEvents(engine, QEvent.Type.DeferredDelete)
        opened.app.processEvents()
    if pictures is not None and hasattr(pictures, "clear"):
        pictures.clear()
    opened.pictures = None  # type: ignore[assignment]
    opened.provider = None  # type: ignore[assignment]
    opened.theme = None  # type: ignore[assignment]
    opened.host = None  # type: ignore[assignment]


def run() -> int:
    """Open the window and stay until it is closed. Returns the exit code."""
    gc.disable()  # nothing can be thrown away yet, and looking for it takes longer than all the pages
    try:
        opened = open_window()
    finally:
        gc.enable()
    opened.host._quit_when_closed = True
    restore = close_on_signals(opened.host)
    collector = Collector(opened.app)
    code = 0
    callback = None
    try:
        _favor_the_window()
        collector.start()
        opened.window.afterAnimating.connect(collector.wake)
        opened.host.schedule_first_scan()
        code = int(opened.app.exec() or 0)
    finally:
        restore()
        callback = opened.host.after_closing
        shutdown(opened)
        collector.stop()
    if callback is not None:
        callback()
    return code
