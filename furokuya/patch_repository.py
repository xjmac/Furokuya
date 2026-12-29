import codecs
import contextlib
import functools
import hashlib
import os
import re
import stat
import logging
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Set, Tuple, cast

from . import inno_setup
from .archive_types import first_volumes, is_split_piece, later_volume
from .backup_manager import BackupManager
from .config_manager import PATCH_CHOICES_KEY, ConfigManager, config_snapshot
from .exceptions import PatchSourceError
from .patch_manifest import MAX_MANIFEST_BYTES, ManifestError, parse_manifest
from .patch_titles import NO_MATCH, Match, TitleIndex, in_doubt, is_generic, repeats
from .scan_status import COMPLETE, FAILED, NOT_CONFIGURED, PARTIAL, ScanStatus, folder_problem, smb_problem
from .steam_addons import Addon
from .types import PatchData, PatchQuestion
from .utils import find_database_file as _find_db, redact_secret, user_folder

logger = logging.getLogger(__name__)

# A scan waits only this long (seconds) to reach the NAS, instead of
# smbprotocol's own default of about a minute.
SMB_CONNECT_TIMEOUT = 4
# A copy or other call for a patch may go this long (seconds) without any
# progress. A NAS that wakes its disks up needs a while; one that fell asleep or
# left the network never answers, and smbprotocol would wait for ever.
SMB_STALL_TIMEOUT = 60.0
# The same for the calls of a scan. It holds back other scans, and there is one
# such wait at most: after it the share counts as unreachable.
SMB_SCAN_STALL_TIMEOUT = 30.0
# How deep below the patch folder the scan looks. Links on a share that lead back
# to a folder above would otherwise never end.
MAX_SCAN_DEPTH = 10
# How many programs of one folder the scan looks into.
MAX_PROGRAMS = 10
# In the name of an installer: "Sample VN Setup.exe", "SampleVN_Setup_v1.1.exe".
_INSTALLER_WORD = re.compile(r"(?i)(?:^|[\s_.-])(?:setup|installer|install)(?=$|[\s_.-])")
# Folders a disk or a NAS makes by itself: often closed to the user, and never a place for patches.
_SYSTEM_FOLDERS = {"lost+found", "$recycle.bin", "system volume information", "#recycle", "@eadir"}
# After a failed connect the next scans skip the NAS for this long.
SMB_OFFLINE_RETRY_SECONDS = 120.0
# The reasons for that: trying again at once would only wait again, or lock the account.
_OFFLINE_REASONS = {
    "server_unreachable", "server_not_answering", "connection_lost", "connection_failed", "login_refused",
}

# Of a listing on a share: the attributes of an entry, and the bit of a reparse tag
# (in ``ea_size``) that symbolic links and junctions have, but not stored-away files.
_DIRECTORY = 0x10
_REPARSE_POINT = 0x400
_LEADS_ELSEWHERE = 0x20000000

try:
    import smbclient
    from smbprotocol.exceptions import SMBOSError, SMBResponseException
except ImportError:
    smbclient = None


@dataclass
class FoundPatch:
    """A patch the scan came across, and the game or games it may be for."""

    location: str  # the folder, or the archive in it
    name: str  # what the user knows it by
    record: Dict[str, Any]
    match: Match
    unused: List[str] = field(default_factory=list)  # other archives in its folder for the same game

    @property
    def explicit(self) -> bool:
        """True when its patch.json says which game it is for."""
        return "steam_app_id" in self.record


class PatchRepository:
    """Handles communicating with the NAS either via standard OS mounts or raw SMB."""

    @classmethod
    def find_database_file(cls, explicit_path: Optional[Path] = None) -> Path:
        return _find_db(explicit_path)

    def __init__(self, config_manager, bundled_db_path: Optional[Path] = None):
        self.cm = config_manager
        self.bundled_db_path = bundled_db_path or self.find_database_file()
        self.available_patches: Dict[str, PatchData] = {}
        # Patches that may be for several games. They are not in the map above.
        self.questions: List[PatchQuestion] = []
        # Archives that are not installed, because another one of the folder is used.
        self.unused_archives: Dict[str, List[str]] = {}
        self._building_patches: Optional[List[FoundPatch]] = None
        self._last_found: List[FoundPatch] = []
        # What the user can put right in the patch folder, from the last scan.
        self.scan_warnings: List[str] = []
        self._building_warnings: List[str] = []
        # How the last scan ended. A failed one keeps the map above.
        self.scan_status = ScanStatus()
        self._outcome = ScanStatus()
        # Where the patches in the map come from. None before the first scan.
        self._map_origin: Optional[tuple] = None
        # Patches of the last scan; those in a folder that is not read this time stay.
        self._keepable: List[FoundPatch] = []
        self._refresh_lock = threading.Lock()
        # Completed scans; a joining caller compares it before and after it waits.
        self._scan_generation = 0
        self._manual_scan = False
        self._titles: Optional[TitleIndex] = None
        self._blank_local_logged = False
        self._scan_config: Optional[Dict[str, object]] = None
        # The settings the last scan read the patches with.
        self.last_scan_config: Optional[Dict[str, Any]] = None
        # True when the last scan could not read the SMB share (``scan_status``
        # says why). ``_smb_offline_mark`` remembers (time, login) so scans in
        # the next SMB_OFFLINE_RETRY_SECONDS skip the connect wait.
        self.smb_offline = False
        self._smb_offline_mark: Optional[tuple] = None
        self._smb_offline_problem = ("", "")

    _PAYLOAD_SUFFIXES = (
        ".pfs.010", ".pfs.040", ".pfs.011", ".pfs.041", ".pfs.020", ".pfs.050", ".xp3", ".arc",
    )

    def _title_index(self) -> TitleIndex:
        """The titles of the games in Steam and in the database, read once per scan."""
        if self._titles is not None:
            return self._titles
        installed: Dict[str, Dict[str, Any]] = {}
        owned: Dict[str, Dict[str, Any]] = {}
        addons: Dict[str, Addon] = {}
        try:
            from .steam_scanner import SteamScanner

            installed = SteamScanner.get_installed_games()
            owned = SteamScanner.get_owned_games()
            addons = SteamScanner.get_addons({**owned, **installed})
        except Exception as e:
            logger.debug(f"Could not index Steam games for patch title map: {e}")
        titles = TitleIndex(installed, owned, self.find_database_file(self.bundled_db_path), addons)
        try:
            titles.load_database()
        except (OSError, ValueError) as e:
            logger.warning(f"Error loading title map for patch repository: {e}")
        self._titles = titles
        return titles

    def match_patch_name(self, query: str) -> Match:
        """The game a folder or archive name means, or the games it may mean."""
        return self._title_index().match(query)

    def match_title_to_app_id(self, query: str) -> tuple[Optional[str], Optional[str]]:
        """The Steam AppID and title a folder or archive name clearly means, else (None, None)."""
        found = self.match_patch_name(query)
        return found.app_id, found.title

    def _match(self, query: str) -> Match:
        app_id, title = self.match_title_to_app_id(query)
        if app_id:
            return Match(app_id, title)
        unclear = self.match_patch_name(query)
        return unclear if unclear.app_id is None else NO_MATCH

    def questions_for(self, app_id: str) -> List[PatchQuestion]:
        """The patches that may be for this game, also when the user has said which game they are for."""
        return [q for q in self.questions if any(c["app_id"] == str(app_id) for c in q["candidates"])]

    def refresh_patches(self, join_running: bool = False, manual: bool = False):
        """Scans the repository (Local or SMB) recursively and builds a map of available patches.

        ``join_running`` makes the call single-flight: when another scan is
        running, wait for it and use its map instead of walking the tree again.
        ``manual`` is a scan the user asked for: it ignores the recent-offline
        window and tries to connect at once (see ``_scan_smb``).
        """
        arrived = self._scan_generation
        # Build the new map on the side and swap it in whole, so readers never
        # see an empty or half-built map while a scan runs.
        with self._refresh_lock:
            if join_running and self._scan_generation != arrived:
                return
            self._manual_scan = manual
            # The title map reads the Steam library and the bundled database.
            # Rebuild it per scan so a long-lived daemon does not match against
            # a stale library.
            self._titles = None
            self.smb_offline = False
            building: List[FoundPatch] = []
            self._building_patches = building
            self._building_warnings = []
            # One locked copy for the whole scan, so a Settings save on the main
            # thread cannot change the mode, path or SMB login halfway through.
            self._scan_config = config_snapshot(self.cm)
            mode = self._scan_config.get("mode")
            folder = self._folder_of(self._scan_config)
            # Which folder it is, whatever the login. A share does not tell upper from lower case.
            origin = (mode, folder.lower() if mode == "smb" else folder)
            moved = self._map_origin is not None and self._map_origin != origin
            self._keepable = [] if moved else self._last_found
            self._outcome = ScanStatus(COMPLETE, folder=folder)

            try:
                if mode == "local":
                    self._scan_local()
                elif mode == "smb":
                    self._scan_smb()
            except Exception as exc:
                self.scan_status = replace(
                    self._outcome, state=FAILED, reason="error", message=f"The patch folder could not be read: {exc}"
                )
                raise
            finally:
                self._building_patches = None
                self.last_scan_config = self._scan_config
                self._scan_config = None
                self._manual_scan = False
            outcome = self._outcome
            if not outcome.failed:
                self._publish(building)
                self._map_origin = origin
            elif moved:
                self._publish([])  # what is known belongs to another folder
                self._map_origin = origin
            if outcome.state == COMPLETE and not building:
                # Also when a card is not in its reader: often the empty folder is still there.
                outcome = replace(outcome, reason="no_patches", message=f"No patches found in {outcome.folder}.")
            self.scan_warnings = self._building_warnings
            self.scan_status = replace(outcome, warnings=tuple(self._building_warnings))
            self._scan_generation += 1

    @staticmethod
    def _folder_of(config: Dict[str, Any]) -> str:
        """The folder a scan with this config reads."""
        if config.get("mode") == "smb":
            return smb_base_unc(config)
        return str(user_folder(config.get("local_path")) or "")

    def _end_scan(self, state: str, reason: str, message: str) -> None:
        self._outcome = replace(self._outcome, state=state, reason=reason, message=message)

    def _publish(self, found: List[FoundPatch]) -> None:
        """Work out which game gets which patch, and swap the new map in."""
        choices = self._choices()
        questions: List[PatchQuestion] = []
        # (rank, patch, app id, title): one with a patch.json comes before one the
        # user chose the game of, and that one before one Furokuya matched by its name.
        assigned: List[Tuple[int, FoundPatch, str, str]] = []
        game_of = self._title_index().game_of if found else {}
        rivals = self._rivals(found, game_of)
        for patch in found:
            match = patch.match
            if patch.explicit:
                assigned.append((0, patch, game_of.get(str(match.app_id), str(match.app_id)), ""))
                continue
            one_of = rivals.get(match.app_id or "", [])
            if one_of:
                match = in_doubt(match)
            names = {match.app_id: match.title or patch.name} if match.app_id else dict(match.candidates)
            choice = choices.get(patch.location)
            if match.app_id and choice is None:
                assigned.append((2, patch, match.app_id, names[match.app_id]))
                continue
            answer = self._valid_answer(choice, set(names))
            if one_of and answer is None and any(
                self._valid_answer(choices.get(other.location), set(names)) for other in one_of
            ):
                answer = ""  # the user chose another one of them
            questions.append({
                "patch": patch.location,
                "name": patch.name,
                "candidates": [{"app_id": app_id, "name": name} for app_id, name in names.items()],
                "answer": answer,
                "one_of": len(one_of),
            })
            if answer:
                assigned.append((1, patch, answer, names[answer]))

        patches: Dict[str, PatchData] = {}
        used: Dict[str, FoundPatch] = {}
        unused: Dict[str, List[str]] = {}
        # The first of each rank counts. A later one does not replace it.
        for _rank, patch, app_id, title in sorted(assigned, key=lambda item: item[0]):
            winner = used.setdefault(app_id, patch)
            if winner is patch:
                patches[app_id] = self._record_for(patch, app_id, title)
                if patch.unused:
                    unused[app_id] = list(patch.unused)
            elif self._archive_of(patch) and self._archive_of(winner):
                if patch.record["patch_source_dir"] == winner.record["patch_source_dir"]:
                    unused.setdefault(app_id, []).extend([self._archive_of(patch), *patch.unused])
        self._follow_shortcut_ids(patches, {app_id for app_id, patch in used.items() if not patch.explicit})
        self._last_found = found
        self.available_patches = patches
        self.questions = questions
        self.unused_archives = unused

    @staticmethod
    def _rivals(found: List[FoundPatch], game_of: Dict[str, str]) -> Dict[str, List[FoundPatch]]:
        """The patches of each game with add-ons that has several, so that the user has to choose one.

        One for "Season 2" and one for "Season 3" are both for the game that holds the seasons.
        """
        rivals: Dict[str, List[FoundPatch]] = {app_id: [] for app_id in game_of.values()}
        for patch in found:
            if not patch.explicit and patch.match.app_id in rivals:
                rivals[patch.match.app_id].append(patch)
        named = {game_of.get(str(patch.match.app_id), str(patch.match.app_id)) for patch in found if patch.explicit}
        return {app_id: patches for app_id, patches in rivals.items() if len(patches) > 1 and app_id not in named}

    def _choices(self) -> Dict[str, Any]:
        if isinstance(self.cm, ConfigManager):
            return self.cm.patch_choices()
        choices = config_snapshot(self.cm).get(PATCH_CHOICES_KEY)
        return choices if isinstance(choices, dict) else {}

    @staticmethod
    def _valid_answer(choice: Any, candidates: Set[str]) -> Optional[str]:
        """The stored answer, or None when it does not count (any more).

        A game that is gone, or whose part number does not fit, is no candidate.
        "None of these" holds until there is a game the user was not asked about.
        """
        if not isinstance(choice, dict):
            return None
        app_id, asked = choice.get("app_id"), choice.get("asked")
        if app_id in candidates:
            return str(app_id)
        if app_id == "" and isinstance(asked, list) and candidates <= set(map(str, asked)):
            return ""
        return None

    def choose_patch_game(self, location: str, app_id: str) -> bool:
        """Remember which game a patch is for ("" for none of them), and use the answer at once.

        Returns False when it could not be saved. It counts until Furokuya closes then.
        Raises ``ValueError`` when there is no such patch or it cannot be for that game.
        """
        question = next((q for q in self.questions if q["patch"] == location), None)
        if question is None:
            raise ValueError("This patch is not in the list any more. Scan again.")
        asked = [candidate["app_id"] for candidate in question["candidates"]]
        if app_id and app_id not in asked:
            raise ValueError(f"The patch {question['name']} cannot be for app {app_id}.")
        saved = self._remember(location, {"app_id": app_id, "asked": asked})
        if app_id and question["one_of"]:
            for other in self.questions:  # the one chosen before gives way
                if other is not question and other["one_of"] and other["answer"] == app_id:
                    saved = self._remember(other["patch"], {"app_id": "", "asked": asked}) and saved
        # A scan that runs now reads the answers when it is done.
        if self._refresh_lock.acquire(blocking=False):
            try:
                self._publish(self._last_found)
            finally:
                self._refresh_lock.release()
        return saved

    def _remember(self, location: str, choice: Dict[str, Any]) -> bool:
        if isinstance(self.cm, ConfigManager):
            return self.cm.remember_patch_choice(location, choice)
        self.cm.config.setdefault(PATCH_CHOICES_KEY, {})[location] = choice
        return True

    @staticmethod
    def _archive_of(patch: FoundPatch) -> str:
        """The archive or installer of a patch without a patch.json, or "" when it is neither."""
        action = {} if patch.explicit else patch.record["actions"][0]
        return str(action["source"]) if action.get("type", "copy_file") != "copy_file" else ""

    def unused_note(self, app_id: str) -> str:
        """A sentence about the other archives in the folder of this game's patch, or ""."""
        names = self.unused_archives.get(str(app_id))
        actions = self.available_patches.get(str(app_id), {}).get("actions")
        if not names or not actions:
            return ""
        return (
            f"Only {actions[0].get('source')} is installed. The same folder also holds "
            f"{BackupManager.name_some(names)} for this game. To install more than one, or another one, "
            "add a patch.json."
        )

    @staticmethod
    def _record_for(patch: FoundPatch, app_id: str, title: Optional[str]) -> PatchData:
        """The record of ``patch`` for one game. What a patch.json says about the game stays."""
        if patch.explicit:
            if str(patch.record["steam_app_id"]) != app_id:  # the one of an add-on
                return cast(PatchData, {**patch.record, "steam_app_id": app_id})
            return cast(PatchData, patch.record)
        return cast(PatchData, {"steam_app_id": app_id, "game_name": title or patch.name, **patch.record})

    def _follow_shortcut_ids(self, patches: Dict[str, PatchData], made_up: Set[str]) -> None:
        """Offer a patch whose patch.json names a shortcut's old, computed id under its real id too.

        ``made_up`` are the games whose patch has no patch.json: such a one gives way.
        """
        if not any(key.isdigit() and int(key) > 0x7FFFFFFF for key in patches):
            return  # no patch names a shortcut
        from .steam_scanner import SteamScanner

        for app_id, game in SteamScanner.get_installed_games().items():
            old_id = str(game.get("old_app_id") or "")
            record = patches.get(old_id)
            if record is not None and (app_id not in patches or (app_id in made_up and old_id not in made_up)):
                patches[app_id] = cast(PatchData, {**record, "steam_app_id": app_id})

    def _extract_readme_candidates(self, files: list[str], read_func) -> list[str]:
        """
        Inspects readme files in the patch directory to extract explicit game title candidates
        from official patch distributions (e.g. Shiravune, MangaGamer, JAST).
        """
        readme_files = [f for f in files if re.search(r"(?i)^readme.*\.txt$", f)]
        candidates = []
        for rf in readme_files:
            # 1. Check filename patterns like readme_CRBD2.txt -> Criminal Border 2 / Liminal Border Part 2
            m_code = re.search(r"(?i)readme_([a-z]+)(\d+)\.txt", rf)
            if m_code:
                code, num = m_code.group(1).lower(), m_code.group(2)
                if code == "crbd":
                    candidates.append(f"Liminal Border Part {num}")
                    candidates.append(f"Criminal Border {num}")

            # 2. Check content of readme
            try:
                raw_bytes = read_func(rf)
                if not raw_bytes:
                    continue
                content = decode_text(raw_bytes)
                if content:
                    matches = re.findall(
                        r'(?i)(?:patch for(?: the [a-z0-9_-]+ version of)?|installation folder of)\s+["“]([^"”\r\n]+)["”]',
                        content,
                    )
                    for m in matches:
                        for part in m.split("/"):
                            cand = part.strip()
                            if cand and cand not in candidates:
                                candidates.append(cand)
            except Exception as e:
                logger.debug(f"Error reading readme {rf}: {e}")
        return candidates

    def _warn(self, message: str) -> None:
        """Log something the user can put right, and keep it for ``scan_warnings``."""
        logger.warning("%s", message)
        self._building_warnings.append(message)

    def _found(self, patch: FoundPatch) -> None:
        if self._building_patches is not None:
            self._building_patches.append(patch)

    def _match_readme_or_name(self, readme_candidates, fallback: str) -> Match:
        unclear = NO_MATCH
        for name in (*readme_candidates, fallback):
            match = self._match(name)
            if match.app_id:
                return match
            if match.candidates and not unclear.candidates:
                unclear = match
        return unclear

    def _match_archive(self, title: str, folder: Match, folder_name: str) -> Match:
        """The game of an archive: the one its folder or readme names, unless its own name says another."""
        own = self._match(title)
        named = bool(own.app_id or own.candidates)
        if is_generic(title) or not named:
            match = self._title_index().match_in_folder(title, folder, folder_name)
            if match.app_id or match.candidates or folder.app_id or folder.candidates or not named:
                return match
        if own.app_id is None and any(app_id == folder.app_id for app_id, _name in own.candidates):
            own = folder  # the folder says which of them it is
        return in_doubt(own) if later_volume(title)[1] else own

    def _match_payload(self, readme_candidates: list, folder_name: str, parent_name: str) -> Match:
        """The game of a folder with game files. Its parent is asked only when its own name says no more."""
        match = self._match_readme_or_name(readme_candidates, folder_name)
        if match.app_id or match.candidates or not parent_name:
            return match
        if is_generic(folder_name) or repeats(folder_name, parent_name):
            return self._match(parent_name)
        return match

    @staticmethod
    def _auto(name: str, match: Match, actions: list, source_dir: str, archive: str = "") -> FoundPatch:
        """A patch without a patch.json, with the steps Furokuya made up for it.

        ``archive`` is given when the archive, and not its folder, is what names the game.
        """
        separator = "\\" if source_dir.startswith("\\\\") else "/"
        return FoundPatch(
            location=f"{source_dir}{separator}{archive}" if archive else source_dir,
            name=archive or name,
            record={"actions": actions, "patch_source_dir": source_dir},
            match=match,
        )

    @staticmethod
    def _installer_step(name: str, found: inno_setup.Format, own_folder: bool) -> Dict[str, Any]:
        """The step for an Inno Setup installer: unpack it, or run it when it is too new for that.

        One that runs may need the files beside it, if the folder is only for this patch.
        """
        if inno_setup.is_readable(found):
            return {
                "type": "extract_inno_setup", "source": name, "destination": "{game_dir}/",
                "recognized": True, "alone": True,
            }
        return {
            "type": "run_proton_executable", "source": name,
            "args": list(inno_setup.SILENT_ARGS),
            "recognized": True, "alone": not own_folder,
        }

    def _records_for_directory(
        self,
        *,
        folder_name: str,
        parent_name: str,
        files: list,
        subdir_names: list,
        readme_candidates: list,
        explicit: Optional[dict],
        source_dir: str,
        installer_format: Callable[[str], Optional[inno_setup.Format]] = lambda _name: None,
    ) -> tuple[List[FoundPatch], bool]:
        """Return the patches in one directory and whether descent should stop.

        An explicit patch.json, a matched RPA folder, and a matched engine payload
        stop descent even when that app id was already stored.
        """
        if explicit is not None and explicit.get("steam_app_id") is not None:
            data = dict(explicit)
            data["patch_source_dir"] = source_dir
            return [FoundPatch(source_dir, folder_name, data, Match(str(explicit.get("steam_app_id")), None))], True

        rpa_files = [name for name in files if name.lower().endswith(".rpa")]
        if rpa_files:
            match = self._match_readme_or_name(readme_candidates, folder_name)
            if match.app_id or match.candidates:
                actions = [
                    {"type": "copy_file", "source": rpa, "destination": "{game_dir}/game/"}
                    for rpa in rpa_files
                ]
                return [self._auto(folder_name, match, actions, source_dir)], True

        payload_files = [name for name in files if name.lower().endswith(self._PAYLOAD_SUFFIXES)]
        if payload_files or "movie" in (name.lower() for name in subdir_names):
            match = self._match_payload(readme_candidates, folder_name, parent_name)
            if match.app_id or match.candidates:
                actions = [{"type": "copy_file", "source": ".", "destination": "{game_dir}/"}]
                return [self._auto(folder_name, match, actions, source_dir)], True

        found: List[FoundPatch] = []
        of_folder: Optional[FoundPatch] = None
        archives = first_volumes(files)
        programs = [name for name in files if name.lower().endswith(".exe")][:MAX_PROGRAMS]
        folder = self._match_readme_or_name(readme_candidates, folder_name) if archives or programs else NO_MATCH

        def add(name: str, match: Match, step: Dict[str, Any]) -> None:
            nonlocal of_folder
            if match is not folder:
                found.append(self._auto(folder_name, match, [step], source_dir, archive=name))
            elif of_folder is None:
                of_folder = self._auto(f"{folder_name}/{name}", match, [step], source_dir)
                found.append(of_folder)
            else:
                of_folder.unused.append(name)

        incomplete: Set[str] = set()
        for arc, title in archives.items():
            match = self._match_archive(title, folder, folder_name)
            whole, volume = later_volume(arc)
            if volume and not any(self._title_index().owns(app_id) for app_id, _name in match.candidates):
                # For no part the user has, so more likely a piece of an archive.
                known = (match, folder, self._match(whole))
                if whole.lower() not in incomplete and any(m.app_id or m.candidates for m in known):
                    incomplete.add(whole.lower())
                    self._warn(
                        f"{arc} in {source_dir} is not used: it looks like a piece of a split archive "
                        "whose first piece (.part1.rar) is missing."
                    )
                continue
            if match.app_id or match.candidates:
                add(arc, match, {
                    "type": "extract_archive", "source": arc, "destination": "{game_dir}/", "recognized": True,
                })
        for program in programs:
            title = program[:-len(".exe")]
            match = self._match_archive(_INSTALLER_WORD.sub("", title) or title, folder, folder_name)
            if match.app_id or match.candidates:  # else it is not worth reading
                made_with = installer_format(program)
                if made_with is not None:
                    add(program, match, self._installer_step(program, made_with, match is folder))
        for piece in files:
            if is_split_piece(piece) and piece.endswith(".001"):
                match = self._match(piece)
                if match.app_id or match.candidates:
                    self._warn(
                        f"{piece} in {source_dir} is an archive in pieces (.001, .002). Furokuya cannot unpack "
                        "those: join them, or unpack the archive yourself."
                    )
        return found, False

    def _walk_patches(self, source, root) -> None:
        """Look for patches in ``root`` and below, folder by folder in the order of their names."""
        waiting: List[Tuple[Any, int]] = [(root, 0)]
        too_deep: List[str] = []
        unread: List[str] = []
        listed = 0
        while waiting:
            path, depth = waiting.pop()
            if listed >= source.MAX_FOLDERS:
                self._skipped(
                    "limit",
                    f"Furokuya stopped looking after {listed} folders in {source.label(root)}. "
                    "Choose a folder that holds only patches.",
                )
                for other in (path, *(other for other, _depth in reversed(waiting))):
                    self._keep(source.label(other))
                break
            listed += 1
            try:
                files, subdirs = source.list_children(path)
            except OSError as exc:
                source.note_list_error(path, exc)
                if path == root:
                    reason, message = folder_problem(exc, source.label(path))
                    logger.warning("%s", message)
                    self._end_scan(FAILED, reason, message)
                    return
                unread.append(source.label(path))
                self._keep(source.label(path))
                continue
            # Directory order differs between file systems. Sort so that the
            # folder that wins a duplicate app id is always the same one.
            files = sorted(files, key=lambda n: (n.lower(), n))
            subdirs = sorted(subdirs, key=lambda item: (item[0].lower(), item[0]))
            found, prune = self._patches_in(source, path, path == root, files, [name for name, _sub in subdirs])
            for patch in found:
                self._found(patch)
            if prune and path != root:  # the patch folder itself holds the other patches too
                continue
            below = [
                subpath for name, subpath in subdirs if subpath is not None and name.lower() not in _SYSTEM_FOLDERS
            ]
            if depth >= MAX_SCAN_DEPTH:
                too_deep.extend(source.label(subpath) for subpath in below)
                for subpath in below:
                    self._keep(source.label(subpath))
            else:
                waiting.extend((subpath, depth + 1) for subpath in reversed(below))
        if too_deep:
            self._skipped("limit", f"Furokuya does not look more than {MAX_SCAN_DEPTH} folders deep: {too_deep[0]}")
        if unread:
            self._skipped("not_readable", f"Furokuya could not read {BackupManager.name_some(unread)}.")

    def _keep(self, folder: str) -> None:
        """Keep what is known about a folder the scan does not look into."""
        for patch in self._keepable:
            if patch.location == folder or patch.location.startswith((f"{folder}/", f"{folder}\\")):
                self._found(patch)

    def _skipped(self, reason: str, message: str) -> None:
        """The scan did not look everywhere."""
        self._warn(message)
        self._end_scan(PARTIAL, reason, message)

    def _patches_in(self, source, path, is_root: bool, files: list, subdir_names: list) -> tuple[List[FoundPatch], bool]:
        """The patches in one folder, and whether what is below belongs to them."""
        label = source.label(path)
        folder_name, parent_name = source.names(path)
        # Exactly "patch.json" comes first when there are several spellings.
        spellings = sorted((name for name in files if name.lower() == "patch.json"), key=lambda n: n != "patch.json")
        explicit = None
        if spellings:
            try:
                explicit = parse_manifest(source.read_file(path, spellings[0], MAX_MANIFEST_BYTES + 1))
            except (OSError, ManifestError) as exc:
                self._warn(f"Error reading {spellings[0]} in {label}: {exc}. It is not used.")
                if isinstance(exc, ManifestError) and not exc.guess:
                    return [], True  # it says which game it is for, so Furokuya does not make up other steps
        readme_candidates: List[str] = []
        if explicit is None:
            readme_candidates = self._extract_readme_candidates(
                files, lambda fname: source.read_file(path, fname, 65536)
            )
        return self._records_for_directory(
            folder_name=folder_name,
            # What is above the patch folder itself says nothing about a patch.
            parent_name="" if is_root else parent_name,
            files=files,
            subdir_names=subdir_names,
            readme_candidates=readme_candidates,
            explicit=explicit,
            source_dir=label,
            installer_format=lambda name: self._installer_format(source, path, name),
        )

    @staticmethod
    def _installer_format(source, path, name: str) -> Optional[inno_setup.Format]:
        try:
            return inno_setup.quick_format(lambda offset, size: source.read_file(path, name, size, offset))
        except OSError as exc:
            logger.debug(f"Could not look into {name}: {exc}")
            return None

    def _current_config(self):
        """The scan's own settings copy, or a fresh locked copy outside a scan."""
        return self._scan_config if self._scan_config is not None else config_snapshot(self.cm)

    def _scan_local(self):
        base_path = user_folder(self._current_config().get("local_path"))
        if base_path is None:
            if not self._blank_local_logged:
                logger.info("Local patch directory is not configured")
                self._blank_local_logged = True
            self._end_scan(NOT_CONFIGURED, "", "No patch folder is set. Choose one in Settings.")
            return
        if not os.path.lexists(base_path):
            logger.warning(f"Local patch directory not found: {base_path}")

        self._walk_patches(_LocalPatchSource(), base_path)

    def _scan_smb(self):
        if smbclient is None:
            logger.error("SMB mode requires 'smbprotocol' package. Install with: pip install smbprotocol")
            self.smb_offline = True
            self._end_scan(
                FAILED, "smb_support_missing", "Furokuya cannot use SMB shares: the Python package smbprotocol is missing."
            )
            return

        config = share_settings(self._current_config())
        if not config.get("smb_server") or not config.get("smb_share"):
            self._end_scan(NOT_CONFIGURED, "", "No SMB server and share are set. Enter them in Settings.")
            return

        login = (
            config.get("smb_server"),
            config.get("smb_share"),
            config.get("smb_username"),
            config.get("smb_password"),
            bool(config.get("smb_guest")),
        )
        offline = self._smb_offline_mark
        if (
            offline is not None
            and not self._manual_scan
            and offline[1] == login
            and time.monotonic() - offline[0] < SMB_OFFLINE_RETRY_SECONDS
        ):
            # The share was unreachable a moment ago: no new connect wait.
            logger.info("SMB share was unreachable recently; skipping the patch scan")
            self.smb_offline = True
            self._end_scan(FAILED, *self._smb_offline_problem)
            return

        connected = False
        try:
            with smb_session(config, connect_timeout=SMB_CONNECT_TIMEOUT, stall_limit=SMB_SCAN_STALL_TIMEOUT):
                connected = True
                self._smb_offline_mark = None
                source = _SmbPatchSource(config["smb_server"])
                self._walk_patches(source, smb_base_unc(config))
                if source.list_errors:
                    # A folder that could not be listed may mean a dead
                    # connection; the next scan starts with a fresh one.
                    mark_smb_session_failed(config.get("smb_server"))
        except Exception as exc:
            secret = config.get("smb_password")
            logger.error("SMB Connection Error: %s", redact_secret(exc, secret))
            reason, message = smb_problem(exc, str(config["smb_server"]), smb_base_unc(config), connected)
            self._end_scan(FAILED, reason, redact_secret(message, secret))
            if reason in _OFFLINE_REASONS:
                self._smb_offline_mark = (time.monotonic(), login)
                self._smb_offline_problem = (reason, self._outcome.message)
        self.smb_offline = self._outcome.failed


def decode_text(raw: bytes) -> str:
    """The text of a readme. UTF-16 only when it says so: most other text would pass for it too."""
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return raw.decode("utf-16", errors="replace")
    for encoding in ("utf-8-sig", "cp932"):
        try:
            # Not final: only the start of a long file is read, and may end inside a character.
            return codecs.getincrementaldecoder(encoding)().decode(raw)
        except UnicodeDecodeError:
            continue
    return raw.decode("cp1252", errors="replace")


def _parts(value: object) -> List[str]:
    """The names in a path, with either slash between them."""
    return [part for part in str(value or "").strip().replace("\\", "/").split("/") if part]


def share_settings(config) -> Dict[str, Any]:
    r"""A copy of ``config`` with the SMB fields as smbclient wants them.

    The server may be typed as ``nas``, ``\\nas`` or ``smb://nas``, also with the share
    and folder behind it when those fields are empty.
    """
    server = str(config.get("smb_server") or "").strip()
    host, *behind = _parts(re.sub(r"(?i)^smb:(?=[\\/])", "", server)) or [""]
    folders = _parts(config.get("smb_share")) + _parts(config.get("smb_path"))
    if not _parts(config.get("smb_share")):
        folders = behind + folders if behind else []
    return {
        **config,
        "smb_server": host.rpartition("@")[2],
        "smb_share": folders[0] if folders else "",
        "smb_path": "/".join(folders[1:]),
        "smb_username": str(config.get("smb_username") or "").strip(),
    }


def smb_base_unc(config) -> str:
    """UNC path of the configured SMB patch folder.

    An unset ``smb_path`` means the share root. Forward and back slashes both
    separate folders, so ``Patches/VN`` and ``Patches\\VN`` give the same path.
    """
    config = share_settings(config)
    return "\\".join([rf"\\{config['smb_server']}\{config['smb_share']}", *_parts(config["smb_path"])])


# smbclient keeps its connections in a process-wide pool. In the long-lived
# daemon (and a window left open on a Deck) a pooled connection can be dead
# after Wi-Fi drops or a suspend, and every later call fails on it. The pool is
# dropped before the next session when the last use failed or was long ago.
SMB_IDLE_RESET_SECONDS = 300.0
_smb_state_lock = threading.Lock()
_smb_last_used: Dict[str, float] = {}
_smb_failed: set = set()
_smb_in_use = 0
# The login of each server's pooled connection, as a hash with a key that only this run knows.
_smb_logins: Dict[str, bytes] = {}
_LOGIN_HASH_KEY = os.urandom(16)


def _login_hash(config) -> bytes:
    login = repr((bool(config.get("smb_guest")), config.get("smb_username"), config.get("smb_password")))
    return hashlib.blake2b(login.encode("utf-8", "surrogatepass"), key=_LOGIN_HASH_KEY).digest()


def _smb_clock() -> float:
    """Seconds on a clock that keeps counting while the machine sleeps."""
    try:
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    except (AttributeError, OSError):
        return time.time()


def mark_smb_session_failed(server) -> None:
    """Remember that a call to ``server`` failed, so the next session starts fresh."""
    if not server:
        return
    with _smb_state_lock:
        _smb_failed.add(str(server))


def _pooled_connection(server: str) -> Any:
    """The connection smbclient keeps for ``server``, or None."""
    try:
        from smbclient import _pool
        return _pool._SMB_CONNECTIONS.get(f"{server.lower()}:445")
    except (ImportError, AttributeError):  # another version of smbclient
        return None


def _cut_smb_connections(server=None) -> None:
    """Close the sockets to ``server`` (all when None). Calls that wait for an answer fail then.

    The usual reset first says goodbye to the server, and would wait for ever for
    the answer of one that fell asleep.
    """
    try:
        from smbclient import _pool
        pool = _pool._SMB_CONNECTIONS
    except (ImportError, AttributeError) as exc:  # another version of smbclient
        logger.warning("Could not cut the SMB connection: %s", exc)
        return

    def cut(connection) -> None:
        try:
            connection.disconnect(close=False)
        except Exception as exc:
            logger.warning("Could not cut the SMB connection: %s", exc)

    for key, connection in list(pool.items()):
        if server is None or key.rpartition(":")[0] == str(server).lower():
            pool.pop(key, None)
            thread = threading.Thread(target=cut, args=(connection,), name="FurokuyaSmbCut", daemon=True)
            thread.start()
            thread.join(5)


def call_smb(
    server,
    func: Callable[..., Any],
    *args,
    progress: Callable[[], object] = lambda: None,
    stall_limit: Optional[float] = None,
    may_cut: Callable[[], bool] = lambda: True,
    **kwargs,
) -> Any:
    """``func(...)``, given up after ``stall_limit`` seconds without a change of ``progress()``.

    smbclient has no time limit once it is connected, so the call runs in a
    thread of its own. When it is given up, the connection is cut, and the next
    session starts on a fresh one. ``may_cut`` says no while somebody with more
    patience uses the same connection. The limit is ``SMB_STALL_TIMEOUT`` by default.
    """
    limit = SMB_STALL_TIMEOUT if stall_limit is None else stall_limit
    done = threading.Event()
    outcome: Dict[str, Any] = {}

    def run() -> None:
        try:
            outcome["value"] = func(*args, **kwargs)
        except BaseException as exc:
            outcome["error"] = exc
        finally:
            done.set()

    threading.Thread(target=run, name="FurokuyaSmbCall", daemon=True).start()
    seen, since = progress(), time.monotonic()
    while not done.wait(min(0.5, limit / 10)):
        now = progress()
        if now != seen:
            seen, since = now, time.monotonic()
        elif time.monotonic() - since > limit:
            mark_smb_session_failed(server)
            if may_cut():
                _cut_smb_connections(server)
            raise PatchSourceError(
                f"The SMB share did not answer for {limit:g} seconds. "
                "Check that the server is awake and reachable, then try again.",
                "server_not_answering",
            )
    if "error" in outcome:
        raise outcome["error"]
    return outcome["value"]


def _reset_smb_connections(reason: str) -> bool:
    """Close smbclient's pooled connections. False while another call still uses them."""
    global _smb_in_use
    if smbclient is None:
        return False
    with _smb_state_lock:
        if _smb_in_use:
            logger.info("SMB connection reset skipped (%s): another transfer is running", reason)
            return False
        _smb_in_use += 1
    try:
        reset = getattr(smbclient, "reset_connection_cache", None)
        if reset is None:
            return False
        logger.info("Resetting SMB connections (%s)", reason)
        _cut_smb_connections()  # they may be dead, and then the reset would never end
        try:
            reset(fail_on_error=False)
        except TypeError:
            reset()
        return True
    except Exception as exc:
        logger.warning("Could not reset SMB connections: %s", exc)
        return False
    finally:
        with _smb_state_lock:
            _smb_in_use -= 1


def register_smb_session(
    config, connect_timeout: Optional[float] = None, stall_limit: Optional[float] = None
) -> None:
    """Open the SMB session from the config. The caller must handle errors.

    The connection pool is reset first when the last call to this server
    failed or was more than ``SMB_IDLE_RESET_SECONDS`` ago (suspend included),
    and when the login is another one: smbclient would go on with the old one.
    ``connect_timeout`` (seconds) replaces smbprotocol's long default wait, and
    ``stall_limit`` is the one of ``call_smb``.
    """
    if smbclient is None:
        raise RuntimeError("SMB mode requires the 'smbprotocol' package")
    config = share_settings(config)
    server = config["smb_server"]
    now = _smb_clock()
    login = _login_hash(config)
    with _smb_state_lock:
        last = _smb_last_used.get(server)
        failed = server in _smb_failed
        other_login = last is not None and _smb_logins.get(server, login) != login
    reason = ""
    if other_login:
        reason = "the login has changed"
    elif failed:
        reason = "the last SMB call failed"
    elif last is not None and now - last > SMB_IDLE_RESET_SECONDS:
        reason = f"unused for {int(now - last)} seconds"
    if reason and _reset_smb_connections(reason):
        with _smb_state_lock:
            _smb_failed.discard(server)
    elif other_login:  # a pool in use is not reset
        raise PatchSourceError(
            "The SMB login has changed, but Furokuya still reads from the share with the old one. "
            "Try again in a moment.",
            "login_busy",
        )
    extra: Dict[str, Any] = {} if connect_timeout is None else {"connection_timeout": connect_timeout}
    open_session: Callable[..., Any]
    if config.get("smb_guest"):
        open_session = functools.partial(_open_guest_session, server, config["smb_share"])
    else:
        open_session = functools.partial(
            smbclient.register_session,
            server,
            username=config["smb_username"] or None,
            password=config.get("smb_password"),
        )
    try:
        call_smb(
            server,
            open_session,
            stall_limit=stall_limit,
            may_cut=lambda: _smb_in_use == 0,
            **extra,
        )
    except Exception:
        mark_smb_session_failed(server)
        raise
    with _smb_state_lock:
        _smb_last_used[server] = _smb_clock()
        _smb_logins[server] = login


def _open_guest_session(server: str, share: str, **options) -> None:
    """Log in without an account, and connect to the share.

    A guest has no key, so nothing can be signed, and the check that nobody changed
    the start of the connection cannot be done. Both are left out for this
    connection and this share only.
    """
    from smbprotocol.tree import TreeConnect

    assert smbclient is not None  # its caller has looked
    session = smbclient.register_session(server, username="Guest", password="", require_signing=False, **options)
    name = rf"\\{server}\{share}"
    if not any(tree.share_name == name for tree in session.tree_connect_table.values()):
        TreeConnect(session, name).connect(require_secure_negotiate=False)


@contextlib.contextmanager
def smb_session(
    config, connect_timeout: Optional[float] = None, stall_limit: Optional[float] = None
) -> Iterator[None]:
    """Open the session, keep the pool from being reset while in use, and
    record a failure (or the time of the last use) when the block ends."""
    global _smb_in_use
    share = share_settings(config)
    server = share["smb_server"]
    if not share["smb_username"] and not share.get("smb_guest"):
        raise PatchSourceError(
            f"The SMB server {server} needs a username. Enter it in Settings, or turn on Guest login there.",
            "username_missing",
        )
    register_smb_session(config, connect_timeout=connect_timeout, stall_limit=stall_limit)
    with _smb_state_lock:
        _smb_in_use += 1
    ok = False
    try:
        yield
        ok = True
    finally:
        with _smb_state_lock:
            _smb_in_use -= 1
            if ok:
                _smb_last_used[server] = _smb_clock()
            else:
                _smb_failed.add(server)


def list_share_folder(config) -> Tuple[List[str], List[Tuple[str, int]]]:
    """The folders, and the files with their sizes, in the folder ``smb_path`` of a share.

    Raises PatchSourceError with a sentence for the user.
    """
    if smbclient is None:
        raise PatchSourceError(
            "Furokuya cannot use SMB shares: the Python package smbprotocol is missing.", "smb_support_missing"
        )
    share = share_settings(config)
    server, folder = share["smb_server"], smb_base_unc(share)
    connected = False
    try:
        with smb_session(share, connect_timeout=SMB_CONNECT_TIMEOUT, stall_limit=SMB_SCAN_STALL_TIMEOUT):
            connected = True
            entries = _SmbPatchSource(server).list_entries(folder)
    except Exception as exc:
        reason, message = smb_problem(exc, str(server), folder, connected)
        if connected and isinstance(exc, OSError) and isinstance(exc, SMBOSError):
            reason, message = folder_problem(exc, folder)
        raise PatchSourceError(redact_secret(message, share.get("smb_password")), reason) from None
    folders = [entry.name for entry in entries if entry.smb_info.file_attributes & _DIRECTORY]
    files = [
        (entry.name, int(entry.smb_info.end_of_file))
        for entry in entries
        if not entry.smb_info.file_attributes & _DIRECTORY
    ]
    return folders, files


class _LocalPatchSource:
    """Directory reads for a local patch folder. Symlink directories are not walked."""

    MAX_FOLDERS = 20_000

    def names(self, path: Path) -> tuple[str, str]:
        return path.name, path.parent.name

    def label(self, path: Path) -> str:
        return str(path)

    def note_list_error(self, path: Path, exc: OSError) -> None:
        logger.debug(f"Error listing local directory {path}: {exc}")

    def list_children(self, path: Path):
        files: list[str] = []
        subdirs: list[tuple[str, Optional[Path]]] = []
        with os.scandir(path) as entries:
            for entry in entries:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        subdirs.append((entry.name, Path(entry.path)))
                    elif entry.is_symlink() and entry.is_dir(follow_symlinks=True):
                        subdirs.append((entry.name, None))
                    elif entry.is_file():
                        files.append(entry.name)
                except OSError:
                    continue
        return files, subdirs

    def read_file(self, path: Path, name: str, limit: int, offset: int = 0) -> bytes:
        """``limit`` bytes of a file, from its start or from ``offset``. Raises ``OSError``."""
        # Not blocking: opening a named pipe would wait for a writer for ever.
        with open(path / name, "rb", opener=lambda file, flags: os.open(file, flags | os.O_NONBLOCK)) as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise OSError("not a regular file")
            handle.seek(offset)
            return handle.read(limit)


class _SmbPatchSource:
    """Directory reads for an SMB share. Paths stay in UNC form."""

    MAX_FOLDERS = 5_000

    def names(self, path: str) -> tuple[str, str]:
        parts = [part for part in str(path).split("\\") if part]
        folder = parts[-1] if parts else ""
        parent = parts[-2] if len(parts) >= 2 else folder
        return folder, parent

    def label(self, path: str) -> str:
        return str(path)

    def __init__(self, server: str) -> None:
        self.list_errors = 0
        self._server = server
        self._connection = _pooled_connection(server)
        self._seen = 0  # entries listed so far, the progress of a scan

    def _call(self, func: Callable[..., Any], *args) -> Any:
        """``func(...)`` on the connection the scan began with.

        smbclient replaces a lost connection by itself: without the login, and
        waiting a minute each time. The scan ends instead.
        """
        connection = self._connection
        if connection is not None and (
            _pooled_connection(self._server) is not connection or not connection.transport.connected
        ):
            raise PatchSourceError(f"The connection to the SMB server {self._server} was lost.", "connection_lost")
        return call_smb(
            self._server,
            func,
            *args,
            progress=lambda: self._seen,
            stall_limit=SMB_SCAN_STALL_TIMEOUT,
            may_cut=lambda: _smb_in_use <= 1,  # the scan itself is one
        )

    def note_list_error(self, path: str, exc: OSError) -> None:
        self.list_errors += 1
        logger.debug(f"Error listing SMB directory {path}: {exc}")

    def list_children(self, path: str):
        return self._call(self._list, path)

    def list_entries(self, path: str) -> List[Any]:
        """What smbclient knows about each entry of a folder."""
        return self._call(self._entries, path)

    def _entries(self, path: str) -> List[Any]:
        assert smbclient is not None  # smb_session has looked
        entries = []
        try:
            for entry in smbclient.scandir(path):
                self._seen += 1
                entries.append(entry)
        except SMBResponseException as exc:
            raise SMBOSError(exc.status, path) from exc  # an answer about this folder only
        return entries

    def _list(self, path: str):
        files: List[str] = []
        subdirs: List[Tuple[str, Optional[str]]] = []
        for entry in self._entries(path):
            info = entry.smb_info  # comes with the listing
            if not info.file_attributes & _DIRECTORY:
                files.append(entry.name)
            elif info.file_attributes & _REPARSE_POINT and info.ea_size & _LEADS_ELSEWHERE:
                subdirs.append((entry.name, None))  # a link; it may lead back up
            else:
                subdirs.append((entry.name, rf"{path}\{entry.name}"))
        return files, subdirs

    def read_file(self, path: str, name: str, limit: int, offset: int = 0) -> bytes:
        """``limit`` bytes of a file, from its start or from ``offset``. Raises ``OSError``."""
        return self._call(self._read, rf"{path}\{name}", limit, offset)

    @staticmethod
    def _read(path: str, limit: int, offset: int = 0) -> bytes:
        assert smbclient is not None  # smb_session has looked
        try:
            with smbclient.open_file(path, mode="rb") as handle:
                if offset:
                    handle.seek(offset)
                return handle.read(limit)
        except SMBResponseException as exc:
            raise SMBOSError(exc.status, path) from exc
