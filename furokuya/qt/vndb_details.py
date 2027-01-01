"""What VNDB said about a novel, looked up once.

The scanner goes through every novel it knows to find one. That is too slow for each move over the covers.
"""

from __future__ import annotations

from typing import Any, Dict


def _kept(host: Any) -> Dict[str, Dict[str, Any]]:
    return host.__dict__.setdefault("_vndb_details", {})


def stored(host: Any, vn_id: str) -> Dict[str, Any]:
    kept = _kept(host)
    if vn_id not in kept:
        kept[vn_id] = host.vndb_scanner.stored_details(vn_id) or {}
    return kept[vn_id]


def note(host: Any, vn_id: str, details: Dict[str, Any]) -> None:
    """VNDB answered just now."""
    _kept(host)[vn_id] = details


def forget(host: Any) -> None:
    """A scan may have read newer ones."""
    _kept(host).clear()
