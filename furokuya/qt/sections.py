"""The rows of the library and of a game, as the pad walks them. The pages with a column walk their own.
"""

from functools import partial
from typing import Any, List

from ..controller_manager import ACTION_DOWN
from .constants import FILTER_ORDER
from .focus import Control, Section


def _chip(fid: str) -> str:
    return "chip" + fid[:1].upper() + fid[1:]


def library_sections(host: Any) -> List[Section]:
    """Tabs, the header, the games, then the notices under them."""
    shell = host.shell
    library = host.library
    filters = [
        Control(f"filter {fid}", _chip(fid), partial(shell.selectFilter, fid), (3, 0))
        for fid in FILTER_ORDER
        if fid != "hidden" or shell.hiddenShown
    ]
    search_item = "searchField" if shell.searchShown else "btnSearch"
    tabs = library.tab_controls()
    libraries = Section(
        "LIBRARIES",
        [tabs] if tabs else [],
        remembers="_focused_tab_idx",
        shown=bool(tabs) and not host._empty_folder,
    )
    header = Section(
        "HEADER",
        [[
            *filters,
            Control("search", search_item, shell.focusSearch, (3, 0)),
            Control("sort", "btnSort", shell.cycleSort, (3, 0)),
            Control("view", "btnView", shell.switchView, (3, 0)),
            Control("scan", "btnScan", host.manual_scan, (3, 0)),
            Control("add", "btnAdd", host.open_add_game, (3, 0)),
            Control("settings", "btnSettings", host.openSettings, (3, 0)),
        ]],
        remembers="_focused_header_idx",
        beside=lambda: _enter_notice(host),
        shown=shell.libraryBar,
    )
    cards = library.card_rows()
    first_run = Section(
        "LIBRARY",
        host.firstRun.rows(),
        remembers="_focused_first_run_idx",
        shown=host._empty_folder and host.firstRun.shown,
    )
    empty = Section(
        "LIBRARY",
        [host.emptyPage.controls()] if host.emptyPage.shown and not host._empty_folder else [],
        remembers="_focused_empty_idx",
        lands_on={ACTION_DOWN: 0},
        shown=host.emptyPage.shown and not host._empty_folder,
    )
    games = Section(
        "LIBRARY",
        cards,
        remembers="_focused_card_idx",
        lands_on={ACTION_DOWN: 0},
        shown=bool(cards) and not host._empty_folder and not host.emptyPage.shown,
    )
    notices = _notice_controls(host)
    notice = Section(
        "NOTICE",
        [[control] for control in notices],
        remembers="_focused_notice_idx",
        lands_on={ACTION_DOWN: 0},
        shown=bool(notices),
    )
    return [libraries, header, first_run, empty, games, notice]


def game_sections(host: Any) -> List[Section]:
    return [Section(
        "DETAIL",
        host.game_page.controls(),
        remembers="_focused_game_idx",
    )]


def _notice_controls(host: Any) -> List[Control]:
    controls = []
    status = host.status
    if status.stripVisible and status.stripAction:
        controls.append(Control(
            "problem",
            "statusDismiss" if status.stripAction == "Dismiss" else "statusAction",
            status.press_action,
            (3, 0),
            label=status.stripAction,
        ))
    if host.configShown:
        controls.append(Control(
            "settings file", "configDismiss", host.dismissConfig, (3, 0), label="Dismiss",
        ))
    for name, item, notice in (("update", "updateAction", host.update_banner), ("VNDB list", "vndbAction", host.vndb_banner)):
        if notice.is_shown:
            controls.append(Control(name, item, notice.press, (3, 0), label=notice.action))
    return controls


def _enter_notice(host: Any) -> bool:
    """Right at the end of the header. False when no notice has a button."""
    if not _notice_controls(host):
        return False
    host._input.screen.zone = "NOTICE"
    return True
