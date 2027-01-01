"""Exceptions in slots, and QML warnings.

Qt prints an exception in a slot and goes on. The tests fail on it, and on
every QML warning.
"""

from __future__ import annotations

import logging
from typing import Callable, List, Optional, Tuple

logger = logging.getLogger(__name__)

_listeners: List[Callable[[BaseException], None]] = []
_qml: List[str] = []
_handler_installed = False


def report(exc: BaseException) -> None:
    """Tell the tests that a slot failed. The caller has already logged it."""
    for listener in list(_listeners):
        listener(exc)


def listen(callback: Callable[[BaseException], None]) -> Callable[[], None]:
    """Call ``callback`` for each slot error until the returned function is called."""
    _listeners.append(callback)

    def stop() -> None:
        try:
            _listeners.remove(callback)
        except ValueError:
            pass

    return stop


def qml_warnings() -> Tuple[str, ...]:
    return tuple(_qml)


def clear_qml_warnings() -> None:
    _qml.clear()


def _is_qml(message: str) -> bool:
    return ".qml" in message or message.startswith("QML ") or "QQml" in message


def install_message_handler() -> None:
    """Record QML warnings. Other Qt messages keep the handler that was there."""
    global _handler_installed
    if _handler_installed:
        return
    from PySide6.QtCore import QtMsgType, qInstallMessageHandler

    previous: List[Optional[Callable]] = [None]

    def handler(mode: QtMsgType, context: object, message: str) -> None:
        kind = int(mode)
        qml = _is_qml(message)
        record = kind == int(QtMsgType.QtFatalMsg) or (
            qml and kind in (int(QtMsgType.QtWarningMsg), int(QtMsgType.QtCriticalMsg), int(QtMsgType.QtInfoMsg))
        )
        if record:
            _qml.append(message)
            logger.warning("QML: %s", message)
            if kind == int(QtMsgType.QtFatalMsg) and previous[0] is not None:
                previous[0](mode, context, message)
            return
        if previous[0] is not None:
            previous[0](mode, context, message)

    previous[0] = qInstallMessageHandler(handler)
    _handler_installed = True


def call(func: Callable, args: tuple = (), kwargs: Optional[dict] = None):
    """Run ``func`` and log a failure the way the old window logged a queue item."""
    try:
        return func(*args, **(kwargs or {}))
    except Exception as exc:
        logger.error(f"Error executing GUI action on main thread: {exc}", exc_info=True)
        report(exc)
        return None
