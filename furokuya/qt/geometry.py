"""Which size the window opens at. The numbers live in ``constants``."""

from dataclasses import dataclass

from .constants import (
    MIN_HEIGHT_COMPACT,
    MIN_HEIGHT_DEFAULT,
    MIN_WIDTH_COMPACT,
    MIN_WIDTH_DEFAULT,
)


@dataclass(frozen=True)
class Geometry:
    width: int
    height: int
    min_width: int
    min_height: int
    origin: bool


def choose_geometry(screen_w: int, screen_h: int, *, game_mode: bool) -> Geometry:
    """Game Mode fills the Deck. A small screen uses the compact size. A failed read passes 1280×800.

    Qt makes the whole window larger where the desktop makes text larger. The Deck's own screen can then have
    fewer dots than 1280×800.
    """
    if game_mode:
        return Geometry(
            max(min(1280, screen_w), MIN_WIDTH_DEFAULT), max(min(800, screen_h), MIN_HEIGHT_DEFAULT),
            MIN_WIDTH_DEFAULT, MIN_HEIGHT_DEFAULT, True,
        )
    if screen_h <= 800 or screen_w <= 1280:
        return Geometry(1000, 610, MIN_WIDTH_COMPACT, MIN_HEIGHT_COMPACT, False)
    return Geometry(1060, 680, MIN_WIDTH_DEFAULT, MIN_HEIGHT_DEFAULT, False)
