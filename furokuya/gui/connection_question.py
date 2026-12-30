"""Whether Furokuya may change Steam while it runs: the question, asked once, and the switch for it in Settings."""

import logging
import socket
import threading
from pathlib import Path
from typing import Any, Callable, Optional

from .. import ipc_service, steam_connection, steam_guard
from ..steamos_helper import SteamOSHelper
from . import dialogs, jobs, links

logger = logging.getLogger(__name__)

SECTION = "steam"  # of the settings page
ASKED_KEY = "steam_connection_asked"
TITLE = "Update Steam without restarting it?"
WHAT = "add, rename, hide and remove your games in Steam, and change how they look and start,"  # what goes over the connection today
GUIDE = "https://github.com/xjmac/Furokuya/blob/main/docs/GUIDE.md#changing-steam-while-it-runs"

_STATES = {
    steam_connection.OFF: "Off",
    steam_connection.READY: "On. Works the next time you open Steam",
    steam_connection.RESTART: "Restart Steam once to finish turning this on",
    steam_connection.TAKEN: "On, but Steam isn't responding",
    steam_connection.ON: "On",
    steam_connection.ENDING: "Restart Steam to finish turning this off",
}


def _service_runs() -> bool:
    """Whether the background service is there. It applies what waits when no window is open."""
    try:
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(1)
            client.connect(str(ipc_service._current_socket_path()))
        return True
    except OSError:
        return False


def without_it() -> str:
    """What the user has to do for a change when the connection is off."""
    # Game Mode starts Steam again at once, and a restart by Steam itself may never look closed.
    desktop = " On SteamOS, you do that from Desktop Mode." if SteamOSHelper.is_steam_deck() or SteamOSHelper.is_game_mode() else ""
    keep = "" if _service_runs() else " Keep Furokuya open while you do."
    return f"close Steam, wait a few seconds and open it again before your changes show up.{desktop}{keep}"


def what_it_does() -> str:
    return (
        f"This setting turns on the Steam debugger, which lets Furokuya {WHAT} right away. "
        "It also gives other programs on this device access to the Steam debugger."
    )


def _question() -> str:
    return (
        f"{what_it_does()}\n\n"
        f"Without it, you'll have to {without_it()} With it, you only restart Steam once to set it up.\n\n"
        "You can change this any time in Settings. For more information, open the guide."
    )


def before_change(app: Any, go: Callable[[], None], *, host: Any = None) -> None:
    """Run ``go``, which changes Steam. The first time that would be easier with the connection, ask about it before.

    The change itself still goes the way it can go now, whatever the answer is: Steam has to be restarted first.
    """
    root = app.non_steam_manager.steam_root
    if (
        root is None or app.config_manager.config.get(ASKED_KEY) or steam_connection.is_on(root)
        or not steam_guard.is_steam_running(steam_root=root)
    ):
        go()
        return

    def answered(yes: Optional[bool]) -> None:
        if yes is None:  # the question waits below the link
            ask()
            links.open_link(app, GUIDE, host=host)
            return
        app._save_settings({ASKED_KEY: True})
        problem = app.steam_connection.switch(True) if yes else ""
        if problem:
            dialogs.notify(app, "Could not turn it on", problem, level="error", on_close=go, host=host)
        else:
            go()

    def ask() -> None:
        dialogs.choose(
            app, TITLE, _question(), [("Not now", False), ("Open the guide", None), ("Turn on", True)], answered,
            cancel_value=False, host=host,
        )

    ask()


class SteamConnection:
    """What Settings shows and switches. Belongs to the main window, and runs on the main thread except ``_look``."""

    def __init__(self, app: Any):
        self.app = app
        self.state = ""  # not known yet
        self.problem = ""
        self._looks = 0

    @property
    def root(self) -> Optional[Path]:
        root = self.app.non_steam_manager.steam_root
        return Path(root) if root is not None else None

    @property
    def on(self) -> bool:
        return steam_connection.is_on(self.root)

    @property
    def is_others(self) -> bool:
        """Decky or something else turned it on or needs it, so Furokuya does not turn it off."""
        return self.root is not None and self.on and not steam_connection.is_ours(self.root)

    def words(self) -> str:
        return _STATES.get(self.state, "On" if self.on else "Off")

    def check(self) -> None:
        """Ask Steam how it is, and show it when the answer is there."""
        self._looks += 1
        look, root = self._looks, self.root
        if root is None:
            return
        tell = jobs.on_main_thread(self.app, self._checked)

        def _look() -> None:
            found = ""
            try:
                found = steam_connection.state(root, steam_guard.is_steam_running(steam_root=root))
            except Exception:
                logger.error("Could not look at Steam's debugging connection", exc_info=True)
            tell(look, found)

        threading.Thread(target=_look, name="FurokuyaSteamConnection", daemon=True).start()

    def _checked(self, look: int, found: str) -> None:
        if look == self._looks and found != self.state:  # else something was switched meanwhile
            self.state = found
            self.app._refresh_settings(SECTION)

    def switch(self, on: bool) -> str:
        """Returns what went wrong, if anything."""
        root, self.problem, self.state = self.root, "", ""
        if root is not None:
            try:
                if on:
                    steam_connection.turn_on(root)
                else:
                    steam_connection.turn_off(root)
            except OSError as exc:
                logger.error("Could not switch Steam's debugging connection: %s", exc)
                self.problem = f"Steam's folder could not be changed: {exc}"
        self.app._refresh_settings(SECTION)
        self.check()
        return self.problem

    def chosen(self, on: bool) -> None:
        """In Settings, so the question is answered too."""
        self.app._save_settings({ASKED_KEY: True})
        self.switch(on)
