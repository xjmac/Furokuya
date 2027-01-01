"""Asks for the server, the share and the login of a network share."""

from __future__ import annotations

from functools import partial
from typing import Any, Callable, Dict, List, Sequence

from ..patch_repository import share_settings
from .column_page import ColumnPage, Item
from .look import Font, line_height
from .page_look import RING_SPACE
from .theme import COLOR_ERROR, COLOR_TEXT_SECONDARY

SHARE_KEYS = ("smb_server", "smb_share", "smb_path", "smb_username", "smb_password", "smb_guest")

_FIELDS = (
    ("Server", "smb_server", "192.168.1.20"),
    ("Share", "smb_share", "Patches"),
    ("Username", "smb_username", ""),
    ("Password", "smb_password", ""),
)
_LOGIN = ("smb_username", "smb_password")
_GUEST = "guest"


def share_error(config: Any) -> str:
    """The fields a network share still needs, read the way the scan reads them. "" when none is missing."""
    share = share_settings(config)
    missing = [name for key, name in (("smb_server", "Server"), ("smb_share", "Share")) if not share[key]]
    text = f"Fill in {' and '.join(missing)}. " if missing else ""
    if not share["smb_username"] and not share.get("smb_guest"):
        text += "Fill in Username, or turn on Guest login."
    return text.strip()


class ShareForm:
    """Puts the form on a page. What is typed goes into ``settings`` at once."""

    def __init__(
        self, page: Any, settings: Dict[str, Any], error: str, *, connect: Callable[[], Any], guest_changed: Callable[[], Any]
    ) -> None:
        """``page`` is a ColumnPage with ``type_into``."""
        self._page, self._settings, self._error = page, settings, error
        self._connect, self._guest_changed = connect, guest_changed

    @property
    def _guest(self) -> bool:
        return bool(self._settings.get("smb_guest"))

    def draw(self) -> None:
        page: ColumnPage = self._page
        compact = page.layout.compact
        height, size, gap = (48, 17, 8) if compact else (56, 18, 14)
        each = (page.width - 20) // 2
        label = line_height(Font(15)) + 4
        top = page._next
        fields: Dict[str, Item] = {}
        for index, (name, key, hint) in enumerate(_FIELDS):
            x, y = (index % 2) * (each + 20), top + (index // 2) * (label + height + 2 * RING_SPACE + gap)
            page._put_text(name, size=15, color=COLOR_TEXT_SECONDARY, x=x + RING_SPACE, y=y, width=each)
            page._put(
                "field", height + 2 * RING_SPACE,
                partial(self._field, key, hint, size),
                x=x, y=y + label, width=each + 2 * RING_SPACE, key=key,
            )
            fields[key] = Item(key, key, partial(self._page.type_into, key), "Type")
        page._next += gap - RING_SPACE
        items = [fields["smb_server"], fields["smb_share"], *(fields[key] for key in _LOGIN if not self._guest)]
        page.items.extend(items)
        page._put(
            "switch", 48, lambda: {"name": "Guest login, for a share without accounts", "size": 16, "on": self._guest}, key=_GUEST,
        )
        page.items.append(Item(_GUEST, _GUEST, self._toggle_guest, "Turn on or off"))
        if self._guest:
            page._put_text(
                "A guest login is not protected: another device on the network could change the files on their way.",
                size=14, color=COLOR_TEXT_SECONDARY,
            )
        if self._error:
            page._put_text(self._error, size=15, color=COLOR_ERROR, above=4)
        page._next += gap
        page._put_button("Connect", self._connect, height=height, size=size + 1, main=True, name="connect", hint="Connect")

    def _field(self, key: str, hint: str, size: int) -> Dict[str, Any]:
        can = not (self._guest and key in _LOGIN)
        return {"hint": hint, "size": size, "secret": key == "smb_password", "can": can}

    def rows(self) -> List[Sequence[Any]]:
        """What the focus can be on, in rows."""
        items = self._page.items
        pairs = [items[:2]] if self._guest else [items[:2], items[2:4]]
        return [*pairs, *([item] for item in items[2 * len(pairs):])]

    def first(self) -> int:
        """The first empty field, or the button."""
        items = self._page.items
        empty = (index for index, item in enumerate(items) if item.hint == "Type" and not str(self._settings.get(item.key) or "").strip())
        return next(empty, len(items) - 1)

    def _toggle_guest(self) -> None:
        self._settings["smb_guest"] = not self._guest
        index = next(number for number, item in enumerate(self._page.items) if item.key == _GUEST)
        self._page._stop_typing()
        self._guest_changed()
        self._page._focus("items", index - 2 if self._guest else index + 2)
