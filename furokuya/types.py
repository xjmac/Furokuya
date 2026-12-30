"""Type definitions and TypedDict schemas for Furokuya."""

from pathlib import Path
from typing import Callable, Iterable, List, Optional, TypedDict, Union

LogCallback = Callable[[str], None]


class UserNote(str):
    """A log line the user has to see after the action, not only in the log.

    ``FurokuyaService`` collects these in the result's ``notes``.
    """


class Progress(str):
    """A log line that also says how far a patch is.

    ``step`` is one of the four ``PATCH_*`` below, or 0 for the step that runs already. ``done`` and
    ``total`` count the files it copies. ``total`` is 0 when nobody knows how much there is to do.
    """

    step: int
    done: int
    total: int

    def __new__(cls, text: str, step: int = 0, done: int = 0, total: int = 0) -> "Progress":
        line = super().__new__(cls, text)
        line.step, line.done, line.total = step, done, total
        return line


PATCH_GET_READY, PATCH_APPLY, PATCH_BACK_UP, PATCH_PUT_IN_PLACE = 1, 2, 3, 4

# What a patch saves first: nothing, the original files it replaces, or a copy of the whole game.
BACKUP_NONE, BACKUP_LIGHT, BACKUP_FULL = "none", "light", "full"
BACKUP_KINDS = (BACKUP_NONE, BACKUP_LIGHT, BACKUP_FULL)


def file_progress(log_callback: LogCallback, text: str, total: int) -> Callable[[int], None]:
    """Logs ``text`` with the count, about fifty times for few files and every hundredth for many."""
    every = max(1, min(100, total // 50))

    def count(done: int) -> None:
        if done % every == 0 or done == total:
            log_callback(Progress(f"{text}: {done} of {total} files", done=done, total=total))

    return count


class HeldNotes:
    """A log callback that holds ``UserNote`` lines back until ``release``.

    They tell what a patch or restore did with the user's files. That is true only
    once the changed folder is in place: when the action stops before, they are dropped.
    """

    def __init__(self, log_callback: Optional[LogCallback]) -> None:
        self._log = log_callback
        self._held: List[UserNote] = []

    def __call__(self, message: str) -> None:
        if isinstance(message, UserNote):
            self._held.append(message)
        elif self._log is not None:
            self._log(message)

    def release(self) -> None:
        held, self._held = self._held, []
        tell_user(self._log, held)


def tell_user(log_callback: Optional[LogCallback], sentences: Iterable[str]) -> None:
    """Log each sentence as a ``UserNote``."""
    if log_callback is None:
        return
    for sentence in sentences:
        log_callback(UserNote(sentence))


class PatchAction(TypedDict, total=False):
    type: str  # e.g., "copy_file", "extract_archive", "extract_inno_setup"
    source: str
    destination: str
    target: str
    source_dir: str
    args: List[str]
    recognized: bool  # Furokuya made the step up itself, no patch.json asks for it
    alone: bool  # the installer needs no other files of its folder, except its own .bin files


class PatchData(TypedDict, total=False):
    steam_app_id: Union[int, str]
    title: str
    game_name: str
    patch_source_dir: str
    actions: List[PatchAction]
    vndb_id: Optional[str]
    notes: Optional[str]
    version: Optional[str]


class PatchCandidate(TypedDict):
    app_id: str
    name: str


class PatchQuestion(TypedDict):
    """A patch that may be for several games, or for one with a doubt."""

    patch: str  # where it is: its folder, or the archive in it
    name: str
    candidates: List[PatchCandidate]
    answer: Optional[str]  # the app id the user chose, "" for none of them, None while it is open
    one_of: int  # so many patches are for one game and its add-ons, or 0. Furokuya uses one of them


class PatchRelease(TypedDict, total=False):
    """An English 18+ patch as VNDB lists it."""

    id: str
    title: str
    url: str
    minage: Optional[int]


class VNInfo(TypedDict, total=False):
    """What ``VNDBScanner`` stores about one Steam app, also in the bundled database."""

    is_vn: bool  # False: VNDB does not know the app. Then there is only ``cached_at``
    vn_id: str
    vn_title: str
    steam_title: Optional[str]  # of the Steam release, which may be one part of the novel
    vndb_url: str
    original_language: Optional[str]  # VNDB's code for it, such as "ja" or "zh-Hans"
    other_titles: List[str]  # aliases, and the titles in other languages
    engine: Optional[str]  # of the Steam release
    rating: Optional[float]  # 1 to 10
    votecount: int
    is_natively_18: bool
    is_addon: bool  # the app is only a patch for the novel, such as an 18+ DLC
    has_18plus_en_patch: bool
    patch_releases: List[PatchRelease]
    cached_at: float
    unlisted_at: float  # VNDB did not list the app when it was last asked
    # Asked for when the page of the game is opened (``vndb_details``). Only what VNDB knows is there.
    developer: str
    released: str
    length_str: str
    description: str  # plain text, without spoilers
    usual_engine: str  # the one all its Windows releases share. "": VNDB names none, or several
    details_at: float


class _GameFolder(TypedDict):
    """What every game record has. ``GameData`` adds what only some have."""

    name: str
    path: Union[str, Path]


class GameData(_GameFolder, total=False):
    library_path: Union[str, Path]
    is_installed: bool
    is_non_steam: bool
    exe_path: str  # non-Steam games only: the executable Steam starts
    shortcut_app_id: str  # non-Steam games only: the id Steam names its prefix and art after
    appid: str
    steam_app_id: str
    state_flags: Optional[int]  # Steam games only: ``StateFlags`` of the manifest
    has_backup: bool
    is_clean: bool
    has_patch: bool
    is_patched: bool
    patch_data: Optional[PatchData]
    vn_info: Optional[VNInfo]


class ScanGameSummary(TypedDict, total=False):
    """One entry from FurokuyaService.scan_games. This is not a GameData record."""

    app_id: str
    name: str
    is_non_steam: bool
    is_installed: bool
    path: str
    library_path: str
    has_local_patch: bool
    patch_questions: List[PatchQuestion]  # only when a patch may be for this game
    has_vndb_18_patch: bool
    is_patched: bool
    has_backup: bool
    has_clean_backup: bool
    backup_unreadable: bool  # only when it cannot be told whether there is a backup
    no_patch_needed: bool  # only when the user said so
    vndb_rating: Optional[float]
    developer: Optional[str]
    released: Optional[str]
    installed_addons: List[str]  # only when there are any: the app ids of the DLC in the game's folder
    addons: List[str]  # and what those are called beside the title


class LibraryStatusInfo(TypedDict, total=False):
    """Card and game-page status computed by the desktop window."""

    is_installed: bool
    is_patched: bool
    has_backup: bool
    has_clean_backup: bool
    backup_unreadable: bool
    has_local_patch: bool
    has_vndb_18_patch: bool
    checking: bool
    no_patch_needed: bool  # the user said so. ``is_patched`` is true then as well
    is_non_steam: bool
    rating: Optional[float]
    vn_info: VNInfo
    patch_info: Optional[PatchData]
    search_haystack: str
    status_word: str
    status_text: str
    show_backup_mark: bool


class LibraryGame(TypedDict, total=False):
    """One desktop-library row. This is not a ScanGameSummary record."""

    name: str
    path: Union[str, Path]
    library_path: Union[str, Path]
    is_installed: bool
    is_non_steam: bool
    exe_path: str
    shortcut_app_id: str
    no_patch_needed: bool  # non-Steam games only: the user marked it as patched, or as a version that needs no patch
    old_app_id: str  # the id older Furokuya versions listed this shortcut under, when it is another one
    appid: str
    steam_app_id: str
    state_flags: Optional[int]  # Steam games only: ``StateFlags`` of the manifest
    has_backup: bool
    is_clean: bool
    has_patch: bool
    is_patched: bool
    patch_data: Optional[PatchData]
    vn_info: Optional[VNInfo]
    vndb: VNInfo
    installed_addons: List[str]  # the app ids of the DLC in the game's folder
    addons: List[str]  # and what those are called beside the title
    status_info: LibraryStatusInfo
