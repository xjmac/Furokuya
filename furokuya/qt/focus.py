"""Where a press of the pad moves the focus.

A screen lists its controls in rows, as they stand on it, and a press moves through what it is
given. The controls are counted in reading order, so another arrangement needs other rows and
nothing else.
"""

from dataclasses import dataclass, field
from typing import Any, Callable, List, Mapping, Optional, Sequence, Tuple, TypeVar

from ..controller_manager import ACTION_DOWN, ACTION_LEFT, ACTION_RIGHT, ACTION_UP

T = TypeVar("T")
Rows = Sequence[Sequence[Any]]

MOVES = (ACTION_UP, ACTION_DOWN, ACTION_LEFT, ACTION_RIGHT)


@dataclass(frozen=True, eq=False)
class Control:
    """Something the focus can be on."""

    name: str
    widget: Any  # the item that gets the ring (its object name, in this window)
    press: Callable[[], Any]
    ring: Tuple[int, int] = (2, 1)  # width of the border with the focus and without it
    label: str = ""  # the hint for A, when it is not the name
    point: bool = False  # the pointer can rest here and take the focus, as a card does


@dataclass(frozen=True, eq=False)
class Section:
    """A part of a screen that remembers its focus. Up and Down lead to the sections above and below."""

    zone: str
    rows: Sequence[Sequence[Control]]
    remembers: str = ""  # the key the screen keeps this section's index under
    lands_on: Mapping[str, int] = field(default_factory=dict)  # by the press that leads here, instead of the last focus
    beside: Optional[Callable[[], bool]] = None  # Right at the end of a row. False when nothing is there.
    shown: bool = True

    @property
    def controls(self) -> List[Control]:
        return [control for row in self.rows for control in row]


def in_rows(controls: Sequence[T], columns: int) -> List[Sequence[T]]:
    """A grid that is filled row by row."""
    return [controls[start:start + columns] for start in range(0, len(controls), columns)]


def _place(rows: Rows, index: int) -> Tuple[int, int]:
    """Row and column of a control."""
    for number, row in enumerate(rows):
        if index < len(row):
            return number, index
        index -= len(row)
    raise IndexError("There is no such control")


def ends_row(rows: Rows, index: int) -> bool:
    """True for the last control of a row, and where there are no controls."""
    if not any(rows):
        return True
    row, column = _place(rows, index)
    return column == len(rows[row]) - 1


def step(rows: Rows, index: int, action: str) -> Optional[int]:
    """The control a press leads to, or None when there is none further that way.

    Left and Right follow the reading order, so they go on in the next row. Up and Down keep
    the column, or take the last control of a shorter row. An index below 0 means that nothing
    has the focus yet: every press leads to the first control then.
    """
    rows = [row for row in rows if row]
    count = sum(len(row) for row in rows)
    if not count:
        return None
    if index < 0:
        return 0
    if action in (ACTION_LEFT, ACTION_RIGHT):
        target = index + (1 if action == ACTION_RIGHT else -1)
        return target if 0 <= target < count else None
    row, column = _place(rows, index)
    row += 1 if action == ACTION_DOWN else -1
    if not 0 <= row < len(rows):
        return None
    return sum(len(above) for above in rows[:row]) + min(column, len(rows[row]) - 1)
