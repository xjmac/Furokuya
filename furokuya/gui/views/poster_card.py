"""
Portrait poster card for the library.
The strip with the status lies across the cover, the title is below.

With a stage above the covers they are bare: the stage says what the selected game is called and
where it stands. Only the ones with a patch have a round sign in the corner.
"""

import logging
from functools import partial
from typing import Any, Callable, Dict, Optional
import customtkinter as ctk

from ...types import LibraryGame, LibraryStatusInfo

from ..library_layout import RING_SPACE, STRIP_HEIGHT, STRIP_OVERHANG, LibraryLayout
from ..look import text_width
from ..theme import COLOR_CANVAS, COLOR_TEXT_MUTED, COLOR_TEXT_PRIMARY
from ..parts import StatusStrip
from ..status import status_word
from ..touch import bind_tap_recursive

logger = logging.getLogger(__name__)

_TITLE_HEIGHT = 44  # two lines
_STRIP_ABOVE_EDGE = 14


def _hear_the_mouse(widget: Any, moved: Callable[[Any], None]) -> None:
    """Tk tells only the widget right below the pointer."""
    widget.bind("<Motion>", moved, add="+")
    for child in widget.winfo_children():
        _hear_the_mouse(child, moved)


def in_two_lines(title: str, measure: Callable[[str], int], width: int) -> str:
    """The title on at most two lines of this width. What has no room there ends in "…"."""
    if measure(title) <= width:
        return title
    first = title
    while measure(first) > width and len(first) > 1:
        head, space, _word = first.rpartition(" ")
        first = head if space else first[:-1]  # one long word, or a language without spaces
    rest = title[len(first) :].strip()
    if measure(rest) > width:
        while rest and measure(rest + "…") > width:
            rest = rest[:-1]
        rest = rest.rstrip(" ,.:;-") + "…"
    return f"{first}\n{rest}"


def create_poster_card(
    parent: Any,
    app_id: str,
    game_data: LibraryGame,
    status_info: LibraryStatusInfo,
    cover_manager: Any,
    on_select: Callable[[str, LibraryGame], None],
    layout: LibraryLayout,
    name: str = "",
    row_idx: int = 0,
    col_idx: int = 0,
    ground: str = COLOR_CANVAS,
    on_point: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """Portrait card. The whole card opens the game page. ``on_point`` hears that the mouse moves over it.

    ``name`` stands below the cover when that is not only for this game.
    """
    width, height = layout.cover
    framed = (width + 2 * RING_SPACE, height + 2 * RING_SPACE)
    card = ctk.CTkFrame(
        parent, width=framed[0], height=framed[1] + (0 if layout.staged else _TITLE_HEIGHT), fg_color=ground, corner_radius=0
    )
    card.grid(row=row_idx, column=col_idx, padx=(0, layout.gap[0]), pady=(0, layout.gap[1]), sticky="nw")

    ring = card
    if not layout.staged:
        ring = ctk.CTkFrame(card, width=framed[0], height=framed[1], fg_color=ground, corner_radius=0, border_width=0)
        ring.place(x=0, y=0)
    marks = {"badge": status_info.get("status_word") or status_word(status_info)} if layout.staged else {}
    cover_img = cover_manager.get_cover_image(app_id, title=game_data.get("name", ""), size=layout.cover, **marks)
    lbl_banner = ctk.CTkLabel(ring, text="", image=cover_img, width=width, height=height, corner_radius=0)
    lbl_banner.place(x=RING_SPACE, y=RING_SPACE)
    if not layout.staged:
        StatusStrip(ring, status_info, size=14, width=width + 2 * STRIP_OVERHANG, height=STRIP_HEIGHT).place(
            x=RING_SPACE - STRIP_OVERHANG, y=RING_SPACE + height - _STRIP_ABOVE_EDGE - STRIP_HEIGHT
        )
        font = ctk.CTkFont(size=15, weight="bold")
        title = ctk.CTkLabel(
            card,
            text=in_two_lines(name or game_data.get("name", ""), partial(text_width, font), width),
            font=font,
            text_color=COLOR_TEXT_PRIMARY if status_info.get("is_installed", True) else COLOR_TEXT_MUTED,
            justify="left",
            anchor="nw",
        )
        title.place(x=RING_SPACE, y=framed[1])

    def _handle_click(event=None):
        on_select(app_id, game_data)

    canvas = getattr(parent, "_parent_canvas", None)

    # Opens on release when the pointer barely moved; a drag scrolls instead.
    bind_tap_recursive(card, _handle_click, canvas)
    if on_point is not None:
        _hear_the_mouse(card, lambda _event: on_point(app_id))

    if canvas:
        def _forward_mouse_wheel(event):
            bbox = canvas.bbox("all")
            if not bbox:
                return
            canvas_h = canvas.winfo_height()
            if (bbox[3] - bbox[1]) <= canvas_h:
                return
            if getattr(event, "num", None) == 4:
                canvas.yview_scroll(-3, "units")
                return "break"
            if getattr(event, "num", None) == 5:
                canvas.yview_scroll(3, "units")
                return "break"
            delta = getattr(event, "delta", 0)
            if delta != 0:
                step = -1 if delta > 0 else 1
                canvas.yview_scroll(step * 3, "units")
                return "break"

        def _bind_mouse_wheel_recursive(widget):
            for seq in ("<Button-4>", "<Button-5>", "<MouseWheel>"):
                try:
                    widget.bind(seq, _forward_mouse_wheel, add="+")
                except Exception:
                    pass
            for child in widget.winfo_children():
                _bind_mouse_wheel_recursive(child)

        _bind_mouse_wheel_recursive(card)

    return {
        "card": card,
        "app_id": app_id,
        "game_data": game_data,
        "open_detail": _handle_click,
        "buttons": [],
        "default_button": None,
        "banner_label": lbl_banner,
        "banner_size": layout.cover,
        "ground": ground,
        "ring": ring,
    }
