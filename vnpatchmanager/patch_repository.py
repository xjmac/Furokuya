import contextlib
import os
import json
import re
import logging
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, Optional, cast

from .config_manager import config_snapshot
from .exceptions import NetworkError
from .types import PatchData
from .utils import extract_part_numbers, find_database_file as _find_db

logger = logging.getLogger(__name__)

# A scan waits only this long (seconds) to reach the NAS, instead of
# smbprotocol's own default of about a minute.
SMB_CONNECT_TIMEOUT = 4
# A copy or other call for a patch may go this long (seconds) without any
# progress. A NAS that wakes its disks up needs a while; one that fell asleep or
# left the network never answers, and smbprotocol would wait for ever.
SMB_STALL_TIMEOUT = 60.0
# After a failed connect the next scans skip the NAS for this long.
SMB_OFFLINE_RETRY_SECONDS = 120.0

try:
    import smbclient
except ImportError:
    smbclient = None


class PatchRepository:
    """Handles communicating with the NAS either via standard OS mounts or raw SMB."""

    BUNDLED_DB_PATH = Path(__file__).parent.parent / "vndb_steam_database.json"

    @classmethod
    def find_database_file(cls, explicit_path: Optional[Path] = None) -> Path:
        return _find_db(explicit_path)

    def __init__(self, config_manager, bundled_db_path: Optional[Path] = None):
        self.cm = config_manager
        self.bundled_db_path = bundled_db_path or self.find_database_file()
        self.available_patches: Dict[str, PatchData] = {}
        self._building_patches: Optional[Dict[str, PatchData]] = None
        self._refresh_lock = threading.Lock()
        # Completed scans; a joining caller compares it before and after it waits.
        self._scan_generation = 0
        self._manual_scan = False
        self._title_map: Optional[Dict[str, tuple[str, str]]] = None
        self._blank_local_logged = False
        self._scan_config: Optional[Dict[str, object]] = None
        # True when the last scan could not reach the SMB share; the previous
        # patch map was kept. ``_smb_offline_mark`` remembers (time, login) so
        # scans in the next SMB_OFFLINE_RETRY_SECONDS skip the connect wait.
        self.smb_offline = False
        self._smb_offline_mark: Optional[tuple] = None

    ROMAN_NUMERAL_MAP = {
        "x": "10", "ix": "9", "viii": "8", "vii": "7", "vi": "6",
        "v": "5", "iv": "4", "iii": "3", "ii": "2", "i": "1"
    }
    _PAYLOAD_SUFFIXES = (
        ".pfs.010", ".pfs.040", ".pfs.011", ".pfs.041", ".pfs.020", ".pfs.050", ".xp3", ".arc",
    )
    _PARENT_NAME_PREFIXES = ("patch", "r18", "amanatsu_patch", "amanatsu_plus", "senrenbanka")
    _ARCHIVE_SUFFIXES = (".zip", ".7z", ".rar")

    def _get_number_variants(self, text: str) -> list[str]:
        """Generates variants swapping between Roman numerals and Arabic digits (e.g. 'part i' <-> 'part 1')."""
        variants = {text}
        for r, d in self.ROMAN_NUMERAL_MAP.items():
            pattern_r = rf"\b{r}\b"
            if re.search(pattern_r, text):
                variants.add(re.sub(pattern_r, d, text))
            pattern_d = rf"\b{d}\b"
            if re.search(pattern_d, text):
                variants.add(re.sub(pattern_d, r, text))
        return list(variants)

    def _normalize_title(self, text: str) -> str:
        t = text.lower()
        t = t.replace("+", " plus ")
        t = t.replace("&", " and ")
        t = re.sub(r"[\*\:\~\-\_\.\,\!\?\'\"\(/\)]", " ", t)
        t = re.sub(r"\s+", " ", t).strip()
        return t

    def _get_title_map(self) -> Dict[str, tuple[str, str]]:
        if self._title_map is not None:
            return self._title_map

        title_map: Dict[str, tuple[str, str]] = {}

        def _add_title(t_str: str, aid_val: str, v_name: str, overwrite: bool = False):
            if not t_str:
                return
            t_norm = self._normalize_title(t_str)
            for var in self._get_number_variants(t_norm):
                if overwrite or var not in title_map:
                    title_map[var] = (str(aid_val), v_name)
                # Also index clean version without edition/patch keywords
                c_var = re.sub(
                    r"(?i)\b(?:perfect edition|edition|r-?18|patch|steam|dlc|uncensored|restoration)\b|(?<!\w)18\+|\b18\s+plus\b",
                    "",
                    var,
                )
                c_var = re.sub(r"\s+", " ", c_var).strip()
                if c_var and (overwrite or c_var not in title_map):
                    title_map[c_var] = (str(aid_val), v_name)

        # 1. Index locally installed and owned Steam games (highest priority)
        try:
            from .steam_scanner import SteamScanner
            installed = SteamScanner.get_installed_games()
            for aid, ginfo in installed.items():
                gname = ginfo.get("name")
                if gname:
                    _add_title(gname, aid, gname, overwrite=True)

            owned = SteamScanner.get_owned_games()
            for aid, ginfo in owned.items():
                gname = ginfo.get("name")
                if gname and not gname.startswith("Steam App #"):
                    _add_title(gname, aid, gname, overwrite=False)
        except Exception as e:
            logger.debug(f"Could not index Steam games for patch title map: {e}")

        # 2. Index VNDB / offline database
        db_path = self.find_database_file(self.bundled_db_path)
        if db_path and db_path.exists():
            try:
                with open(db_path, "r", encoding="utf-8") as f:
                    db = json.load(f)
                for aid, data in db.items():
                    if str(aid).startswith("_") or not isinstance(data, dict):
                        continue

                    steam_title = data.get("steam_title") or data.get("title")
                    if steam_title:
                        _add_title(steam_title, aid, steam_title, overwrite=False)

                    vn_title = data.get("vn_title", "")
                    if vn_title:
                        _add_title(vn_title, aid, vn_title, overwrite=False)

                    display_title = steam_title or vn_title
                    title_parts = extract_part_numbers(display_title)
                    for p in data.get("patch_releases", []):
                        p_title = p.get("title", "")
                        if p_title:
                            patch_parts = extract_part_numbers(p_title)
                            if title_parts and patch_parts and not (title_parts & patch_parts):
                                continue
                            _add_title(p_title, aid, display_title, overwrite=False)
            except (OSError, json.JSONDecodeError) as e:
                logger.warning(f"Error loading title map for patch repository: {e}")

        self._title_map = title_map
        # Equal token sets after dropping the/a/an/edition. Partial titles are not matches.
        self._title_tokens = [
            (aid, v_title, set(re.sub(r"\b(edition|the|a|an)\b", "", t_norm).strip().split()))
            for t_norm, (aid, v_title) in title_map.items()
        ]
        return self._title_map

    def match_title_to_app_id(self, query: str) -> tuple[Optional[str], Optional[str]]:
        """Matches a folder or archive name to a Steam AppID and title."""
        title_map = self._get_title_map()
        if not title_map or not query:
            return None, None

        q_norm = self._normalize_title(query)
        q_clean = re.sub(
            r"(?i)\b(?:perfect edition|edition|r-?18|patch|steam|dlc|rar|zip|7z)\b|(?<!\w)18\+|\b18\s+plus\b",
            "",
            q_norm,
        ).strip()
        q_clean = re.sub(r"\s+", " ", q_clean).strip()

        # 1. Exact and normalized matching (checking number variants)
        for var in self._get_number_variants(q_norm):
            if var in title_map:
                return title_map[var]

        for var in self._get_number_variants(q_clean):
            if var in title_map:
                return title_map[var]

        # Equal token sets only. A partial title is not a match.
        for q_check in (q_clean, q_norm):
            for var in self._get_number_variants(q_check):
                q_words = set(var.split())
                if not q_words:
                    continue
                for aid, v_title, t_words in getattr(self, "_title_tokens", []):
                    if q_words == t_words:
                        return aid, v_title

        return None, None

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
            self._title_map = None
            self.smb_offline = False
            building: Dict[str, PatchData] = {}
            self._building_patches = building
            # One locked copy for the whole scan, so a Settings save on the main
            # thread cannot change the mode, path or SMB login halfway through.
            self._scan_config = config_snapshot(self.cm)
            mode = self._scan_config.get("mode")

            try:
                if mode == "local":
                    self._scan_local()
                elif mode == "smb":
                    self._scan_smb()
            finally:
                self._building_patches = None
                self._scan_config = None
                self._manual_scan = False
            self._follow_shortcut_ids(building)
            if not self.smb_offline:
                # An unreachable share keeps the last known patch map.
                self.available_patches = building
            self._scan_generation += 1

    def _follow_shortcut_ids(self, patches: Dict[str, PatchData]) -> None:
        """Offer a patch whose patch.json names a shortcut's old, computed id under its real id too."""
        if not any(key.isdigit() and int(key) > 0x7FFFFFFF for key in patches):
            return  # no patch names a shortcut
        from .steam_scanner import SteamScanner

        for app_id, game in SteamScanner.get_installed_games().items():
            record = patches.get(str(game.get("old_app_id") or ""))
            if record is not None and app_id not in patches:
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
                content = None
                for enc in ["utf-16", "utf-8", "cp1252", "latin-1"]:
                    try:
                        content = raw_bytes.decode(enc)
                        break
                    except (UnicodeDecodeError, LookupError):
                        continue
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

    def _store_first(self, app_id, record: dict) -> None:
        """Keep the first record for an app id. A later folder does not replace it."""
        key = str(app_id)
        target = self._building_patches if self._building_patches is not None else self.available_patches
        if key in target:
            return
        target[key] = cast(PatchData, record)

    def _match_readme_or_name(self, readme_candidates, fallback: str):
        for cand in readme_candidates:
            aid, title = self.match_title_to_app_id(cand)
            if aid:
                return aid, title
        return self.match_title_to_app_id(fallback)

    def _payload_folder_name(self, folder_name: str, parent_name: str) -> str:
        if folder_name.lower().startswith(self._PARENT_NAME_PREFIXES):
            return parent_name
        return folder_name

    def _auto_record(self, aid: str, title, fallback_name: str, actions: list, source_dir: str):
        return aid, {
            "steam_app_id": aid,
            "game_name": title or fallback_name,
            "actions": actions,
            "patch_source_dir": source_dir,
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
    ) -> tuple[list, bool]:
        """Return patch records for one directory and whether descent should stop.

        An explicit patch.json, a matched RPA folder, and a matched engine payload
        stop descent even when that app id was already stored.
        """
        if explicit is not None and explicit.get("steam_app_id") is not None:
            data = dict(explicit)
            data["patch_source_dir"] = source_dir
            return [(str(explicit.get("steam_app_id")), data)], True

        rpa_files = [name for name in files if name.endswith(".rpa")]
        if rpa_files:
            aid, title = self._match_readme_or_name(readme_candidates, folder_name)
            if aid:
                actions = [
                    {"type": "copy_file", "source": rpa, "destination": "{game_dir}/game/"}
                    for rpa in rpa_files
                ]
                return [self._auto_record(aid, title, folder_name, actions, source_dir)], True

        payload_files = [
            name for name in files if any(name.endswith(ext) for ext in self._PAYLOAD_SUFFIXES)
        ]
        if payload_files or "movie" in subdir_names:
            name_candidate = self._payload_folder_name(folder_name, parent_name)
            aid, title = self._match_readme_or_name(readme_candidates, name_candidate)
            if aid:
                actions = [{"type": "copy_file", "source": ".", "destination": "{game_dir}/"}]
                return [self._auto_record(aid, title, name_candidate, actions, source_dir)], True

        records = []
        archives = [
            name for name in files if any(name.lower().endswith(ext) for ext in self._ARCHIVE_SUFFIXES)
        ]
        for arc in archives:
            aid, title = self.match_title_to_app_id(arc)
            if not aid:
                aid, title = self._match_readme_or_name(readme_candidates, folder_name)
            if not aid:
                continue
            actions = [{"type": "extract_archive", "source": arc, "destination": "{game_dir}/"}]
            records.append(self._auto_record(aid, title, folder_name, actions, source_dir))
        return records, False

    def _walk_patches(self, source, root) -> None:
        seen = set()

        def visit(path) -> None:
            label = source.label(path)
            if label in seen:
                return
            seen.add(label)
            folder_name, parent_name = source.names(path)
            try:
                files, subdirs = source.list_children(path)
            except OSError as exc:
                source.note_list_error(path, exc)
                return
            # Directory order differs between file systems. Sort so that the
            # folder that wins a duplicate app id is always the same one.
            files = sorted(files, key=lambda n: (n.lower(), n))
            subdirs = sorted(subdirs, key=lambda item: (item[0].lower(), item[0]))
            explicit = source.read_explicit(path)
            if explicit is None:
                readme_candidates = self._extract_readme_candidates(
                    files,
                    lambda fname, current=path: source.read_prefix(current, fname),
                )
            else:
                readme_candidates = []
            records, prune = self._records_for_directory(
                folder_name=folder_name,
                parent_name=parent_name,
                files=files,
                subdir_names=[name for name, _sub in subdirs],
                readme_candidates=readme_candidates,
                explicit=explicit,
                source_dir=label,
            )
            for app_id, record in records:
                self._store_first(app_id, record)
            if prune:
                return
            for _name, subpath in subdirs:
                if subpath is None:
                    continue
                visit(subpath)

        visit(root)

    def _current_config(self):
        """The scan's own settings copy, or a fresh locked copy outside a scan."""
        return self._scan_config if self._scan_config is not None else config_snapshot(self.cm)

    def _scan_local(self):
        raw = self._current_config().get("local_path")
        if raw is None or not str(raw).strip():
            if not self._blank_local_logged:
                logger.info("Local patch directory is not configured")
                self._blank_local_logged = True
            return
        base_path = Path(str(raw).strip())
        if not base_path.exists():
            logger.warning(f"Local patch directory not found: {base_path}")
            return

        self._walk_patches(_LocalPatchSource(), base_path)

    def _scan_smb(self):
        if smbclient is None:
            logger.error("SMB mode requires 'smbprotocol' package. Install with: pip install smbprotocol")
            return

        config = self._current_config()
        if not config.get("smb_server") or not config.get("smb_share"):
            return

        login = (
            config.get("smb_server"),
            config.get("smb_share"),
            config.get("smb_username"),
            config.get("smb_password"),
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
            return

        source = _SmbPatchSource()
        connected = False
        try:
            with smb_session(config, connect_timeout=SMB_CONNECT_TIMEOUT):
                connected = True
                self._smb_offline_mark = None
                base_unc = smb_base_unc(config)
                self._walk_patches(source, base_unc)
                if source.list_errors:
                    # A folder that could not be listed may mean a dead
                    # connection; the next scan starts with a fresh one.
                    mark_smb_session_failed(config.get("smb_server"))
        except Exception as exc:
            logger.error("SMB Connection Error: %s", redact_secret(exc, config.get("smb_password")))
            if not connected:
                self._smb_offline_mark = (time.monotonic(), login)
                self.smb_offline = True


def redact_secret(value, secret) -> str:
    """Text of ``value`` with the secret removed, for log lines and messages."""
    text = str(value)
    if isinstance(secret, str) and secret:
        text = text.replace(secret, "***")
    return text


def smb_base_unc(config) -> str:
    """UNC path of the configured SMB patch folder.

    An unset ``smb_path`` means the share root. Forward and back slashes both
    separate folders, so ``Patches/VN`` and ``Patches\\VN`` give the same path.
    """
    server = config.get("smb_server")
    share = config.get("smb_share")
    subpath = config.get("smb_path")
    parts = [part for part in str(subpath or "").replace("\\", "/").split("/") if part]
    return "\\".join([rf"\\{server}\{share}", *parts])


# smbclient keeps its connections in a process-wide pool. In the long-lived
# daemon (and a window left open on a Deck) a pooled connection can be dead
# after Wi-Fi drops or a suspend, and every later call fails on it. The pool is
# dropped before the next session when the last use failed or was long ago.
SMB_IDLE_RESET_SECONDS = 300.0
_smb_state_lock = threading.Lock()
_smb_last_used: Dict[str, float] = {}
_smb_failed: set = set()
_smb_in_use = 0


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
            thread = threading.Thread(target=cut, args=(connection,), name="VNPMSmbCut", daemon=True)
            thread.start()
            thread.join(5)


def call_smb(server, func: Callable[..., Any], *args, progress: Callable[[], object] = lambda: None, **kwargs) -> Any:
    """``func(...)``, given up after ``SMB_STALL_TIMEOUT`` seconds without a change of ``progress()``.

    smbclient has no time limit once it is connected, so the call runs in a
    thread of its own. When it is given up, the connection is cut, and the next
    session starts on a fresh one.
    """
    done = threading.Event()
    outcome: Dict[str, Any] = {}

    def run() -> None:
        try:
            outcome["value"] = func(*args, **kwargs)
        except BaseException as exc:
            outcome["error"] = exc
        finally:
            done.set()

    threading.Thread(target=run, name="VNPMSmbCall", daemon=True).start()
    seen, since = progress(), time.monotonic()
    while not done.wait(min(0.5, SMB_STALL_TIMEOUT / 10)):
        now = progress()
        if now != seen:
            seen, since = now, time.monotonic()
        elif time.monotonic() - since > SMB_STALL_TIMEOUT:
            mark_smb_session_failed(server)
            _cut_smb_connections(server)
            raise NetworkError(
                f"The SMB share did not answer for {SMB_STALL_TIMEOUT:g} seconds. "
                "Check that the server is awake and reachable, then try again."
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


def register_smb_session(config, connect_timeout: Optional[float] = None) -> None:
    """Open the SMB session from the config. The caller must handle errors.

    The connection pool is reset first when the last call to this server
    failed or was more than ``SMB_IDLE_RESET_SECONDS`` ago (suspend included).
    ``connect_timeout`` (seconds) replaces smbprotocol's long default wait.
    """
    if smbclient is None:
        raise RuntimeError("SMB mode requires the 'smbprotocol' package")
    server = str(config.get("smb_server") or "")
    now = _smb_clock()
    with _smb_state_lock:
        last = _smb_last_used.get(server)
        failed = server in _smb_failed
    reason = ""
    if failed:
        reason = "the last SMB call failed"
    elif last is not None and now - last > SMB_IDLE_RESET_SECONDS:
        reason = f"unused for {int(now - last)} seconds"
    if reason and _reset_smb_connections(reason):
        with _smb_state_lock:
            _smb_failed.discard(server)
    extra: Dict[str, Any] = {} if connect_timeout is None else {"connection_timeout": connect_timeout}
    try:
        call_smb(
            server,
            smbclient.register_session,
            config.get("smb_server"),
            username=config.get("smb_username"),
            password=config.get("smb_password"),
            **extra,
        )
    except Exception:
        mark_smb_session_failed(server)
        raise
    with _smb_state_lock:
        _smb_last_used[server] = _smb_clock()


@contextlib.contextmanager
def smb_session(config, connect_timeout: Optional[float] = None) -> Iterator[None]:
    """Open the session, keep the pool from being reset while in use, and
    record a failure (or the time of the last use) when the block ends."""
    global _smb_in_use
    server = str(config.get("smb_server") or "")
    register_smb_session(config, connect_timeout=connect_timeout)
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


class _LocalPatchSource:
    """Directory reads for a local patch folder. Symlink directories are not walked."""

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
                    else:
                        files.append(entry.name)
                except OSError:
                    continue
        return files, subdirs

    def read_explicit(self, path: Path) -> Optional[dict]:
        patch_json = path / "patch.json"
        if not patch_json.exists():
            return None
        try:
            with open(patch_json, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            app_id = data.get("steam_app_id")
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning(f"Error reading {patch_json}: {exc}")
            return None
        if app_id is None:
            return None
        return data

    def read_prefix(self, path: Path, fname: str) -> bytes:
        target = path / fname
        try:
            if target.is_file() and target.stat().st_size < 65536:
                return target.read_bytes()
        except OSError:
            pass
        return b""


class _SmbPatchSource:
    """Directory reads for an SMB share. Paths stay in UNC form."""

    def names(self, path: str) -> tuple[str, str]:
        parts = [part for part in str(path).split("\\") if part]
        folder = parts[-1] if parts else ""
        parent = parts[-2] if len(parts) >= 2 else folder
        return folder, parent

    def label(self, path: str) -> str:
        return str(path)

    def __init__(self) -> None:
        self.list_errors = 0

    def note_list_error(self, path: str, exc: OSError) -> None:
        self.list_errors += 1
        logger.debug(f"Error listing SMB directory {path}: {exc}")

    def list_children(self, path: str):
        entries = smbclient.listdir(path)
        files = []
        subdirs = []
        for entry in entries:
            entry_unc = rf"{path}\{entry}"
            try:
                stat = smbclient.stat(entry_unc)
            except OSError as exc:
                logger.debug(f"Error statting SMB entry {entry_unc}: {exc}")
                continue
            if stat.st_mode & 0o040000:
                subdirs.append((entry, entry_unc))
            else:
                files.append(entry)
        return files, subdirs

    def read_explicit(self, path: str) -> Optional[dict]:
        patch_json_unc = rf"{path}\patch.json"
        try:
            with smbclient.open_file(patch_json_unc, mode="r") as handle:
                data = json.load(handle)
            app_id = data.get("steam_app_id")
        except (OSError, json.JSONDecodeError) as exc:
            logger.debug(f"Error reading patch.json at {patch_json_unc}: {exc}")
            return None
        if app_id is None:
            return None
        return data

    def read_prefix(self, path: str, fname: str) -> bytes:
        try:
            with smbclient.open_file(rf"{path}\{fname}", mode="rb") as handle:
                return handle.read(65536)
        except Exception:
            return b""
