"""The files in Steam's grid folder that belong to one app: five slots, each in any picture format."""

from __future__ import annotations

import logging
from pathlib import Path

__all__ = ["GRID_SLOT_PATTERNS", "remove_art", "slot_files"]

logger = logging.getLogger(__name__)

GRID_SLOT_PATTERNS = {
    "capsule": ("{app_id}p.*",),
    "wide": ("{app_id}.jpg", "{app_id}.png", "{app_id}.jpeg", "{app_id}.webp"),
    "hero": ("{app_id}_hero.*",),
    "logo": ("{app_id}_logo.*",),
    "icon": ("{app_id}_icon.*",),
}


def slot_files(grid_dir: Path, app_id: str, slot: str) -> list[Path]:
    """The pictures one slot of ``app_id`` has now."""
    found: list[Path] = []
    for pattern in GRID_SLOT_PATTERNS[slot]:
        for path in grid_dir.glob(pattern.format(app_id=app_id)):
            if path.is_file() and path not in found:
                found.append(path)
    return found


def remove_art(grid_dir: Path, app_id: int) -> None:
    """Delete every picture of ``app_id``, whatever its format. Pictures of other apps stay."""
    for slot in GRID_SLOT_PATTERNS:
        for path in slot_files(grid_dir, str(int(app_id)), slot):
            try:
                path.unlink()
            except OSError as exc:
                logger.warning("Could not remove Steam %s art %s: %s", slot, path.name, exc)
