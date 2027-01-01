"""Shared library status words for cards, filters, and the game page."""

from __future__ import annotations

from typing import Any, Dict, Mapping, Optional, Tuple

from ..proton_builds import ProtonUse
from ..types import LibraryStatusInfo, VNInfo
from .theme import STRIP_MISSING, STRIP_OTHER, STRIP_PATCHED, STRIP_READY

_STRIPS: Dict[str, Tuple[str, str]] = {
    "Patched": STRIP_PATCHED,
    "Ready": STRIP_READY,
    "Missing": STRIP_MISSING,
}


def status_word(status_info: LibraryStatusInfo) -> str:
    """One word for a game: Patched, Ready, Missing, Backup, Clean, or Checking.

    Checking is only the saved first view in SMB mode, before the share has
    answered: the patch map is unknown, so no patch word is claimed.
    """
    if not status_info:
        return "Clean"
    if status_info.get("checking"):
        return "Checking"
    if status_info.get("is_patched"):
        return "Patched"
    if status_info.get("has_local_patch"):
        return "Ready"
    if status_info.get("has_vndb_18_patch"):
        return "Missing"
    if status_info.get("has_clean_backup"):
        return "Backup"
    return "Clean"


_STRIP_TEXTS = {
    "Ready": "Ready to patch",
    "Missing": "Patch missing",
    "Backup": "Backup saved",
    "Clean": "No patch known",
}


def strip_text(word: str) -> str:
    """The status word as the strip on a game says it."""
    return _STRIP_TEXTS.get(word, word)


def ready_first(status_info: LibraryStatusInfo) -> int:
    """The place of a game in the order that starts with what can be patched now."""
    word = status_info.get("status_word") or status_word(status_info)
    if word == "Ready":
        return 0 if status_info.get("is_installed", True) else 1
    return {"Patched": 2, "Missing": 3}.get(word, 4)


def strip_colors(word: str) -> Tuple[str, str]:
    """The colours of the strip that shows this status word, and of the text on it."""
    return _STRIPS.get(word, STRIP_OTHER)


def show_backup_mark(status_info: LibraryStatusInfo) -> bool:
    """A clean backup sits beside Patched or Ready instead of replacing that word."""
    return bool(status_info.get("has_clean_backup")) and status_word(status_info) in ("Patched", "Ready")


def status_lines(status_info: LibraryStatusInfo) -> Tuple[str, ...]:
    """What the status means for the user, in one or two sentences."""
    word = status_info.get("status_word") or status_word(status_info)
    saved = "A backup of the original game is saved."
    undo = "A backup is saved, so the patch can be undone."
    backup = bool(status_info.get("has_clean_backup"))
    if word == "Ready":
        if not status_info.get("is_installed", True):
            return "Your patch is in the folder.", "Install the game in Steam first."
        return "Your patch is in the folder.", saved if backup else "There is no backup of the original game yet."
    if word == "Patched" and status_info.get("no_patch_needed"):
        return "Nothing to do. You said that this game needs no patch.", *((saved,) if backup else ())
    if word == "Patched":
        return "Nothing to do. The patch is in place.", undo if backup else "There is no backup of the original game."
    if word == "Missing":
        return "You don't have a patch for this game yet.", "VNDB lists one. Save it to your patch folder, then scan."
    if word == "Backup":
        return "The original game is in place.", saved
    if word == "Checking":
        return ("Furokuya looks for a patch.",)
    return "VNDB lists no English 18+ patch for this game.", "If you have one, save it to your patch folder, then scan."


def facts(novel: Mapping[str, Any], status_info: LibraryStatusInfo, on_vndb: bool = True) -> str:
    """Who made it and when, how long it is, and what VNDB's readers think."""
    made = ", ".join(part for part in (novel.get("developer"), (novel.get("released") or "")[:4]) if part)
    length = (novel.get("length_str") or "").split(" (")[0]
    rating = (status_info.get("vn_info") or {}).get("rating") or status_info.get("rating")
    liked = f"rated {float(rating):.1f}{' on VNDB' if on_vndb else ''}" if rating else ""
    read = ", ".join(part for part in (f"{length} length" if length else "", liked) if part)
    rest = "" if status_info.get("is_installed", True) else "Not installed"
    return " ".join(f"{part[0].upper()}{part[1:]}." for part in (made, read, rest) if part)


STEAMS_CHOICE = "Steam's choice"


def proton_text(proton: ProtonUse, ours: bool = False) -> str:
    """``ours``: Furokuya set it for the user."""
    return f"{proton.name}, set by you" if proton.chosen and not ours else proton.name


def how_it_runs(engine: str, proton: Optional[ProtonUse], waiting: Optional[str] = None, ours: bool = False) -> str:
    """The engine of a game and its Proton, without what is not known. ``waiting`` is the Proton it gets later."""
    made = f"{engine}{'' if engine.lower().endswith('engine') else ' engine'}." if engine else ""
    runs = f"{'Runs' if proton.chosen else 'Last ran'} with {proton_text(proton, ours)}." if proton else ""
    later = "" if waiting is None else f"{waiting or STEAMS_CHOICE} once Steam is closed."
    return " ".join(filter(None, (made, runs, later)))


def vndb_url(status_info: LibraryStatusInfo) -> Optional[str]:
    """The page of the novel on VNDB."""
    vn_info = status_info.get("vn_info") or VNInfo()
    if address := vn_info.get("vndb_url"):
        return address
    return f"https://vndb.org/{vn_id}" if (vn_id := vn_info.get("vn_id")) else None
