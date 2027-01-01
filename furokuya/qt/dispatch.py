"""Work from other threads, run on the window thread.

A held direction repeats many times a second. When the window is busy those
repeats are dropped, or the focus keeps moving after the stick is released.
"""

from __future__ import annotations

from typing import Any, Callable, List, Tuple

from furokuya.controller_manager import (
    ACTION_DOWN,
    ACTION_LEFT,
    ACTION_RIGHT,
    ACTION_SCROLL_DOWN,
    ACTION_SCROLL_UP,
    ACTION_UP,
)

COALESCED_PAD_ACTIONS = frozenset((
    ACTION_UP, ACTION_DOWN, ACTION_LEFT, ACTION_RIGHT, ACTION_SCROLL_UP, ACTION_SCROLL_DOWN,
))

Queued = Tuple[Callable[..., Any], Tuple[Any, ...], dict]


def coalesce_pad_moves(handler: Callable[..., Any], pending: List[Queued]) -> List[Queued]:
    """Drop back-to-back repeats of the same pad move that piled up while the window was busy."""
    kept: List[Queued] = []
    previous_move = None
    for item in pending:
        func, args, _kwargs = item
        move = None
        if func == handler and args and args[0] in COALESCED_PAD_ACTIONS:
            move = args[0]
        if move is not None and move == previous_move:
            continue
        previous_move = move
        kept.append(item)
    return kept
