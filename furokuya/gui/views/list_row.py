"""
Row for a game in the library's list: a small cover, the title, and a round sign when there is a patch.

The stage beside the list says the rest about the selected game.
"""

import functools
from typing import Any, Callable, Dict, Optional

import customtkinter as ctk
from PIL import Image

from ...types import LibraryGame, LibraryStatusInfo
from ..icons import disc
from ..library_layout import LibraryLayout
from ..look import BADGES, first_lines
from ..status import status_word
from ..theme import COLOR_ON_PRIMARY, COLOR_TEXT_MUTED, COLOR_TEXT_PRIMARY
from ..touch import bind_tap_recursive, hear_the_mouse

ROW_INSET = 6  # from the edge of a row to its cover: the ring of the selected one has room there
_BESIDE_COVER = 16
_SIGN = 26
_RIGHT = 14
_SCROLLBAR = 26  # and the room beside it


def row_sign(word: str) -> str:
    """The status the row has a sign for, or nothing."""
    return word if word in BADGES else ""


@functools.lru_cache(maxsize=4)
def _sign(word: str) -> Image.Image:
    name, color = BADGES[word]
    return disc(name, 2 * _SIGN, color, COLOR_ON_PRIMARY)


def create_list_row(
    parent: Any,
    app_id: str,
    game_data: LibraryGame,
    status_info: LibraryStatusInfo,
    cover_manager: Any,
    on_select: Callable[[str, LibraryGame], None],
    layout: LibraryLayout,
    name: str,
    row_idx: int,
    ground: str,
    on_point: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """The whole row opens the game page. ``on_point`` hears that the mouse moves over it."""
    width, height = layout.cover
    card = ctk.CTkFrame(parent, fg_color=ground, corner_radius=0, border_width=0, height=height + 2 * ROW_INSET - 2)
    card.grid(row=row_idx, column=0, padx=(0, 6), sticky="ew")

    cover = cover_manager.get_cover_image(app_id, title=game_data.get("name", ""), size=layout.cover)
    lbl_cover = ctk.CTkLabel(card, text="", image=cover, width=width, height=height, corner_radius=0)
    lbl_cover.place(x=ROW_INSET, rely=0.5, anchor="w")
    font = ctk.CTkFont(size=16 if layout.compact else 18, weight="bold")
    begin = ROW_INSET + width + _BESIDE_COVER
    room = layout.list_width - (layout.margin - ROW_INSET) - _SCROLLBAR - begin - _SIGN - 2 * _RIGHT
    ctk.CTkLabel(
        card,
        text=first_lines(font, name, room, 1),
        font=font,
        height=height - 8,
        text_color=COLOR_TEXT_PRIMARY if status_info.get("is_installed", True) else COLOR_TEXT_MUTED,
        anchor="w",
    ).place(x=begin, rely=0.5, anchor="w")
    word = row_sign(status_info.get("status_word") or status_word(status_info))
    if word:
        image = ctk.CTkImage(light_image=_sign(word), dark_image=_sign(word), size=(_SIGN, _SIGN))
        ctk.CTkLabel(card, text="", image=image, width=_SIGN, height=_SIGN).place(relx=1, x=-_RIGHT, rely=0.5, anchor="e")

    entry: Dict[str, Any] = {}

    def _open(_event: Any = None) -> None:
        on_select(app_id, entry["game_data"])  # after a scan the row stands for the new record

    bind_tap_recursive(card, _open, getattr(parent, "_parent_canvas", None))
    if on_point is not None:
        hear_the_mouse(card, lambda _event: on_point(app_id))
    entry.update({
        "card": card,
        "app_id": app_id,
        "game_data": game_data,
        "open_detail": _open,
        "buttons": [],
        "default_button": None,
        "banner_label": lbl_cover,
        "banner_size": layout.cover,
        "ground": ground,
        "ring": card,
    })
    return entry
