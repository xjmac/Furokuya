"""How big the parts of a game's page are, for the room it has."""

from dataclasses import dataclass
from typing import Optional, Tuple

from .library_layout import is_compact

MAX_STORY = 680  # wider lines are hard to read
MIN_STORY = 120  # only passed through on the way to another size
MAX_ACTIONS = 720
BANNER_MIN = 76  # the button on the picture needs that much


@dataclass(frozen=True)
class PageLayout:
    """All sizes in the units of QML, before the screen scales them."""

    width: int
    height: int
    compact: bool
    margin: int  # from the side of the window to the texts
    strip: int  # the least height of the status strip
    line: int  # and of the lines below it
    gap: int  # above the story
    story: int  # the width of the column on the left
    actions: int  # and of the one on the right
    columns: int  # of the buttons in it
    cover: Tuple[int, int]  # when the user chooses a game by its cover

    def sized(self, large: int, small: int) -> int:
        """A size for the full screen of a Deck, and one for a small window."""
        return small if self.compact else large

    @property
    def actions_at(self) -> int:
        return self.width - self.margin - self.actions

    def banner(self, below: int, choosing: bool = False, rows: int = 4) -> int:
        """The height of the picture. ``below`` is what the lines under the strip take,
        ``rows`` how many of buttons there are.

        The rest of the page comes first: it should fit without scrolling.
        """
        if choosing:
            needed = 414 if self.compact else 504
        elif below:
            needed = 282 if self.compact else 296
        else:
            needed = 310 if self.compact else 320
        if not choosing:
            needed += 56 * max(rows - 4, 0)
        most = round(self.width * 0.3)
        return max(BANNER_MIN, min(self.height - self.strip - below - needed, most))


def page_layout(width: float, height: float, compact: Optional[bool] = None) -> PageLayout:
    """``compact`` keeps the sizes of the texts while the window goes through other widths."""
    if compact is None:
        compact = is_compact(width)
    margin, between = (24, 28) if compact else (48, 64)
    room = int(width) - 2 * margin - between
    actions = min(520, round(room * 0.563)) if compact else min(max(520, room // 2), MAX_ACTIONS)
    return PageLayout(
        width=int(width),
        height=int(height),
        compact=compact,
        margin=margin,
        strip=76 if compact else 84,
        line=52 if compact else 56,
        gap=22 if compact else 32,
        story=max(min(room - actions, MAX_STORY), MIN_STORY),
        actions=actions,
        columns=2 if actions >= 500 else 1,
        cover=(164, 246) if compact else (200, 300),
    )
