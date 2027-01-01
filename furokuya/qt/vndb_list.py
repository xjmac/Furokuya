"""The list of visual novels from VNDB: how old it is, updating it from Settings, and a warning when that keeps failing."""

from __future__ import annotations

import functools
import logging
import threading
import time
from datetime import date
from typing import Any, Optional

from ..vndb_scanner import _SYNC_FAILING_SINCE
from . import jobs

logger = logging.getLogger(__name__)

SECTION = "advanced"  # of the settings page
WARN_AFTER_DAYS = 14
_LOG = "~/.local/share/furokuya/furokuya.log"


def _day(stamp: float) -> str:
    day = date.fromtimestamp(stamp)
    return f"{day.day} {day:%B %Y}"


def _when(stamp: float) -> str:
    """A day in words, by the calendar: yesterday evening is not today."""
    days = (date.today() - date.fromtimestamp(stamp)).days
    if days <= 0:
        return "today"
    return "yesterday" if days == 1 else f"{days} days ago" if days < 7 else f"on {_day(stamp)}"


class VndbList:
    """Belongs to the main window. Everything here runs on the main thread, except what a worker is given."""

    def __init__(self, app: Any):
        self.app = app
        self.note = ""
        self.problem = ""
        self._updating = False

    @property
    def _failing_since(self) -> Optional[float]:
        scanner = self.app.vndb_scanner
        # How old the list is takes a look at every novel in it. Nothing has failed, in nearly every case.
        return scanner.failing_since() if scanner.cache.get(_SYNC_FAILING_SINCE) is not None else None

    @property
    def stuck(self) -> bool:
        """Fetching the list has failed for so long that somebody should know."""
        since = self._failing_since
        return since is not None and time.time() - since >= WARN_AFTER_DAYS * 86400

    def age(self) -> str:
        stamp, own = self.app.vndb_scanner.list_date()
        if stamp is None:
            return "There is no list yet"
        return f"Updated {_when(stamp)}" if own else f"Came with Furokuya, from {_day(stamp)}"

    def warning(self) -> str:
        since = self._failing_since
        return (
            f"Updating it has not worked since {_day(since)}. If other things on the internet work on this device, Furokuya may be "
            "too old for VNDB, and a newer one can help."
        ) if since is not None else ""

    # -- the notice above the bottom bar

    def scanned(self) -> None:
        """A scan has asked VNDB, or found that it need not."""
        self.app.refresh_settings(SECTION)
        self._show_notice()

    def _show_notice(self) -> None:
        """Until the page about it was opened. It comes back when updating worked in between and then fails again."""
        app, page = self.app, self.app._settings_page
        if page is not None and page.section == SECTION:
            self.seen()
            return
        if self.stuck and app.config_manager.config.get("vndb_warning_seen") != self._failing_since:
            app.vndb_banner.say(
                "The list of visual novels is getting old. Furokuya could not update it for two weeks or longer, so new games "
                "and patches may be missing.",
                ("Show details", functools.partial(app._open_settings, SECTION)),
            )
        else:
            app.vndb_banner.hide()

    def seen(self) -> None:
        """The page about the list is open."""
        app = self.app
        if self.stuck and app.config_manager.config.get("vndb_warning_seen") != self._failing_since:
            app.config_manager.update_and_save({"vndb_warning_seen": self._failing_since})
        app.vndb_banner.hide()

    # -- updating it now

    def update(self) -> None:
        if self._updating:
            return
        self._updating = True
        self.note, self.problem = "Updating…", ""
        self.app.refresh_settings(SECTION)
        tell = jobs.on_main_thread(self.app, self._updated)
        scanner = self.app.vndb_scanner

        def _ask() -> None:
            worked = False
            try:
                scanner.clear_offline()
                worked = scanner.sync_vndb_snapshot(force=True)
            except Exception:
                logger.error("Updating the list of visual novels failed", exc_info=True)
            tell(worked)

        threading.Thread(target=_ask, name="FurokuyaVndbList", daemon=True).start()

    def _updated(self, worked: bool) -> None:
        self._updating = False
        self.note = "Up to date" if worked else ""
        self.problem = "" if worked else f"The list could not be updated, so the one from before stays in use. The reason is in {_LOG}"
        self.scanned()
        if worked:
            self.app.refresh_data()  # the library may have other games and patches now
