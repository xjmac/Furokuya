"""Optional LunaTranslator download, wrapper, and launch helpers.

LunaTranslator is not a Furokuya dependency and is not bundled. Nothing here
touches the network until the user asks to install or update it.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import subprocess
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

import requests

from . import running_game, steam_guard
from .exceptions import LunaError, PatchSecurityError
from .patch_execution import PatchExecutionEngine
from .safe_write import atomic_write_text
from .steam_paths import library_folders
from .steam_scanner import SteamScanner
from .version import get_version

logger = logging.getLogger(__name__)

GITHUB_RELEASES_URL = "https://api.github.com/repos/HIllya51/LunaTranslator/releases/latest"
LUNA_PROJECT_URL = "https://github.com/HIllya51/LunaTranslator"
LUNA_ASSET_NAME = "LunaTranslator_x64.zip"
LUNA_APP_NAME = "LunaTranslator_x64"
LUNA_EXE_RELATIVE = Path(LUNA_APP_NAME) / "LunaTranslator.exe"
LUNA_USERCONFIG_RELATIVE = Path(LUNA_APP_NAME) / "userconfig"
# What LunaTranslator writes itself: its settings, and the translation history,
# models, dictionaries and logins. uninstall.sh keeps the same two folders.
LUNA_KEPT_PARTS = ("userconfig", "cache")
LUNA_HTTP_TIMEOUT = 30
LUNA_DOWNLOAD_TIMEOUT = 120
LUNA_MAX_DOWNLOAD_BYTES = 2 * 1024**3  # several times a real release

WRAPPER_NAME = "luna-launch"

# Steam launch-option wrapper. Default LUNA_EXE is the Furokuya-managed install.
WRAPPER_SCRIPT = r"""#!/usr/bin/env bash
# luna-launch: Steam launch-option wrapper that starts LunaTranslator in the
# game's own Proton prefix. Written by Furokuya; LunaTranslator is optional (GPLv3).
#
# Steam launch options:   "/path/to/luna-launch" %command%
#
# Optional environment:
#   LUNA_DELAY=8      seconds to wait after the game starts (default 8)
#   LUNA_WAIT=1200    --steam-appid: seconds to wait for the game to appear
#   LUNA_EXE=/path    LunaTranslator.exe to use
#   LUNA_OFF=1        just run the game, no LunaTranslator
#   LUNA_DRY_RUN=1    print what would run, start nothing
#   LUNA_PROTONTRICKS=/path  protontricks-launch to use
#   FUROKUYA_SHARE_DIR    Furokuya data dir (default: the one this file is in)
set -u

# This file is <data dir>/bin/luna-launch. Steam can have another HOME or
# XDG_DATA_HOME than the Furokuya that put it there.
_self="$(readlink -f "${BASH_SOURCE[0]}" 2>/dev/null)"
_FUROKUYA_SHARE="${_self%/bin/*}"
[[ "$_self" == */bin/* ]] || _FUROKUYA_SHARE="$HOME/.local/share/furokuya"
_FUROKUYA_SHARE="${FUROKUYA_SHARE_DIR:-$_FUROKUYA_SHARE}"
# The protontricks-launch command the Furokuya window found (one argument per
# line). Steam starts this wrapper with its own PATH, which can lack a folder
# only the window's session has.
PT_STORED="$_FUROKUYA_SHARE/protontricks-launch.cmd"
LUNA_EXE="${LUNA_EXE:-$_FUROKUYA_SHARE/lunatranslator/LunaTranslator_x64/LunaTranslator.exe}"
LUNA_DELAY="${LUNA_DELAY:-8}"
LUNA_WAIT="${LUNA_WAIT:-1200}"
[[ "$LUNA_WAIT" =~ ^[0-9]+$ ]] || LUNA_WAIT=1200
LUNA_STEAM_WAIT="${LUNA_STEAM_WAIT:-90}"  # without any sign of Steam
[[ "$LUNA_STEAM_WAIT" =~ ^[0-9]+$ ]] || LUNA_STEAM_WAIT=90
LOG="${XDG_CACHE_HOME:-$HOME/.cache}/luna-launch.log"
mkdir -p "$(dirname "$LOG")"
log() { printf '%s %s\n' "$(date '+%F %T')" "$*" >>"$LOG"; }

usage() {
    echo "Usage: luna-launch %command%  (as a Steam launch option)" >&2
    echo "       luna-launch --steam-appid <id>  (start a Steam game, then LunaTranslator)" >&2
    exit 2
}

# protontricks-launch: the command Furokuya stored while its stored program still
# exists, then PATH, then ~/.local/bin (pip/pipx; Steam's Game Mode PATH lacks
# it), then the Flatpak from Discover (the usual SteamOS install).
PT_CMD=()
read_stored_protontricks() {
    local line
    PT_CMD=()
    [[ -r "$PT_STORED" ]] || return 1
    while IFS= read -r line || [[ -n "$line" ]]; do
        [[ -n "$line" ]] && PT_CMD+=("$line")
    done <"$PT_STORED"
    if [[ ${#PT_CMD[@]} -gt 0 && "${PT_CMD[0]}" == /* && -f "${PT_CMD[0]}" && -x "${PT_CMD[0]}" ]]; then
        return 0
    fi
    PT_CMD=()
    return 1
}

find_protontricks() {
    local found
    if [[ -n "${LUNA_PROTONTRICKS:-}" && -x "${LUNA_PROTONTRICKS}" ]]; then
        PT_CMD=("$LUNA_PROTONTRICKS")
    elif read_stored_protontricks; then
        :
    elif found="$(command -v protontricks-launch)"; then
        PT_CMD=("$found")
    elif [[ -x "$HOME/.local/bin/protontricks-launch" ]]; then
        PT_CMD=("$HOME/.local/bin/protontricks-launch")
    elif command -v flatpak >/dev/null && flatpak info com.github.Matoking.protontricks >/dev/null 2>&1; then
        PT_CMD=(flatpak run --command=protontricks-launch com.github.Matoking.protontricks)
    else
        PT_CMD=()
        return 1
    fi
    return 0
}

print_plan() {
    local pt="protontricks-launch (not found)"
    if find_protontricks; then
        pt="${PT_CMD[*]}"
    fi
    echo "game:  $1"
    echo "appid: ${2:-<none>}"
    echo "luna:  $pt --appid ${2:-?} $LUNA_EXE (after ${LUNA_DELAY}s)"
}

appid_from_prefix() {
    if [[ -n "${STEAM_COMPAT_DATA_PATH:-}" ]]; then
        basename "$STEAM_COMPAT_DATA_PATH"
    fi
}

# Marks the LunaTranslator processes this wrapper starts, so closing them never
# touches a LunaTranslator that belongs to another game.
LUNA_TAG="furokuya-luna-$$-${RANDOM}${RANDOM}"

# True when /proc/<pid>/environ holds one of the given NAME=value entries.
# A process can end while its file is read. "read" then fails and leaves its
# variable as it was, so the loop empties it each time, or it would never end.
proc_env_has() {
    local pid="$1" entry="" want
    shift
    while IFS= read -r -d '' entry || [[ -n "$entry" ]]; do
        for want in "$@"; do
            [[ "$entry" == "$want" ]] && return 0
        done
        entry=""
    done 2>/dev/null <"/proc/$pid/environ"
    return 1
}

# True when an argument of the process contains the given text.
proc_cmdline_has() {
    local pid="$1" text="$2" arg=""
    while IFS= read -r -d '' arg || [[ -n "$arg" ]]; do
        [[ "$arg" == *"$text"* ]] && return 0
        arg=""
    done 2>/dev/null <"/proc/$pid/cmdline"
    return 1
}

# True when the process runs in the given Proton prefix (compatdata/<appid>).
# Proton passes the prefix in the environment, not on the command line.
in_prefix() {
    local pid="$1" p="${2%/}"
    [[ -n "$p" ]] || return 1
    proc_env_has "$pid" \
        "STEAM_COMPAT_DATA_PATH=$p" "STEAM_COMPAT_DATA_PATH=$p/" \
        "WINEPREFIX=$p/pfx" "WINEPREFIX=$p/pfx/"
}

# Print the pid of the wineserver that serves the given prefix.
find_prefix_wineserver() {
    local p="${1%/}" pid
    [[ -n "$p" ]] || return 1
    for pid in $(pgrep wineserver 2>/dev/null); do
        if in_prefix "$pid" "$p"; then
            echo "$pid"
            return 0
        fi
    done
    return 1
}

# Print the pids of the LunaTranslator processes that belong to this wrapper:
# the ones carrying its tag, and any LunaTranslator in the game's own prefix.
luna_pids() {
    local p="${1:-}" dir pid
    for dir in /proc/[0-9]*; do
        pid="${dir#/proc/}"
        [[ "$pid" == "$$" || "$pid" == "$BASHPID" ]] && continue
        if proc_env_has "$pid" "FUROKUYA_LUNA_TAG=$LUNA_TAG"; then
            echo "$pid"
        elif [[ -n "$p" ]] && proc_cmdline_has "$pid" "LunaTranslator" && in_prefix "$pid" "$p"; then
            echo "$pid"
        fi
    done
}

start_luna_later() {
    local game_pid="$1"
    local appid="$2"
    (
        sleep "$LUNA_DELAY"
        kill -0 "$game_pid" 2>/dev/null || exit 0
        exec env -u LD_PRELOAD FUROKUYA_LUNA_TAG="$LUNA_TAG" "${PT_CMD[@]}" --appid "$appid" "$LUNA_EXE"
    ) >>"$LOG" 2>&1 &
    echo $!
}

# When the process started, in clock ticks since the system did.
start_time() {
    local stat
    stat="$(cat "/proc/$1/stat" 2>/dev/null)" || return 1
    read -r -a stat <<<"${stat##*) }"
    echo "${stat[19]}"
}

# True when another luna-launch already starts LunaTranslator for the game in
# this prefix: the one in its Steam launch option, or an earlier press of the button.
served_by_another() {
    local p="$1" dir pid arg mode mine start
    mine="$(start_time "$$")"
    for dir in /proc/[0-9]*; do
        pid="${dir#/proc/}"
        [[ "$pid" == "$$" ]] && continue
        mode=""
        while IFS= read -r -d '' arg; do
            if [[ "$mode" == next ]]; then
                mode="$arg"
                break
            fi
            [[ "${arg##*/}" == luna-launch ]] && mode=next
        done 2>/dev/null <"$dir/cmdline"
        [[ -n "$mode" ]] && in_prefix "$pid" "$p" || continue
        [[ "$mode" == --steam-appid ]] || return 0
        start="$(start_time "$pid")" || continue
        if ((start < mine || (start == mine && pid < $$))); then
            return 0
        fi
    done
    return 1
}

# Close only the LunaTranslator this wrapper started for this game.
close_luna() {
    local luna_pid="$1" prefix="${2:-}" pid
    if [[ -n "$luna_pid" ]]; then
        pkill -P "$luna_pid" 2>/dev/null || true
        kill "$luna_pid" 2>/dev/null || true
        for pid in $(luna_pids "$prefix"); do
            kill "$pid" 2>/dev/null || true
        done
        log "LunaTranslator closed"
    fi
}

# A start that still waits for its delay is given up. A LunaTranslator that runs stays.
cancel_luna() {
    if [[ -n "$luna_pid" ]] && ! proc_env_has "$luna_pid" "FUROKUYA_LUNA_TAG=$LUNA_TAG"; then
        kill "$luna_pid" 2>/dev/null || true
    fi
}

# Steam's Stop, a logout or Ctrl-C reaches this script, not always the game.
# The game always gets TERM: what a script starts in the background ignores INT.
stopped=""
game_pid=""
luna_pid=""
stop_game() {
    stopped=1
    if [[ -n "$game_pid" ]]; then
        kill -TERM "$game_pid" 2>/dev/null || true
    fi
    cancel_luna
}

if [[ $# -eq 0 ]]; then
    usage
fi

if [[ "${1:-}" == "--steam-appid" ]]; then
    if [[ $# -lt 2 ]]; then
        usage
    fi
    appid="$2"
    # protontricks and the prefix use the app id. Steam starts a non-Steam
    # shortcut, whose app id always has the highest bit set, by its 64-bit game id.
    game_id="$appid"
    if [[ "$appid" =~ ^[0-9]{10}$ ]] && ((appid >= 0x80000000 && appid <= 0xFFFFFFFF)); then
        printf -v game_id '%u' "$(((appid << 32) | 0x02000000))"
    fi
    steam_uri="steam steam://rungameid/${game_id}"
    if [[ "${LUNA_DRY_RUN:-0}" == 1 ]]; then
        print_plan "$steam_uri" "$appid"
        exit 0
    fi
    if [[ "${LUNA_OFF:-0}" == 1 ]]; then
        if command -v steam >/dev/null; then
            exec steam "steam://rungameid/${game_id}"
        fi
        exec xdg-open "steam://rungameid/${game_id}"
    fi
    if command -v steam >/dev/null; then
        steam "steam://rungameid/${game_id}" &
    else
        xdg-open "steam://rungameid/${game_id}" &
    fi
    helper_pid=$!
    log "steam uri started (pid $helper_pid, appid $appid, game id $game_id)"
    prefix="${STEAM_COMPAT_DATA_PATH:-}"
    # The game and perhaps the Steam client (when it was not running, the command
    # above becomes it) are Steam's. Only LunaTranslator is closed.
    trap 'log "stopped"; close_luna "$luna_pid" "$prefix"; exit 143' TERM INT HUP
    # Ends with these when it goes without LunaTranslator; the Furokuya window tells
    # the user why (LAUNCH_SKIPPED in luna.py). The game was started all the same.
    if [[ ! "$appid" =~ ^[0-9]+$ || -z "$prefix" ]]; then
        log "no Proton prefix, skipping LunaTranslator"
        exit 21
    elif [[ ! -f "$LUNA_EXE" ]]; then
        log "LunaTranslator not found at $LUNA_EXE"
        exit 22
    elif ! find_protontricks; then
        log "protontricks-launch not installed (PATH, ~/.local/bin, Flatpak)"
        exit 23
    fi
    # Steam may have to start, update the game and build its shaders first.
    begin=$SECONDS
    steam_seen=$SECONDS
    while ! game_pid="$(find_prefix_wineserver "$prefix")"; do
        if ((SECONDS - begin >= LUNA_WAIT)); then
            log "game process not found within $LUNA_WAIT seconds, skipping LunaTranslator"
            exit 24
        fi
        if pgrep -x 'steam|steam\.sh|steamwebhelper' >/dev/null; then
            steam_seen=$SECONDS
        elif ((SECONDS - steam_seen >= LUNA_STEAM_WAIT)); then
            log "Steam does not run, skipping LunaTranslator"
            exit 25
        fi
        sleep 1
    done
    log "game found (wineserver pid $game_pid)"
    if served_by_another "$prefix"; then
        log "another luna-launch already starts LunaTranslator for this game"
        exit 0
    fi
    luna_pid="$(start_luna_later "$game_pid" "$appid")"
    log "LunaTranslator scheduled (pid $luna_pid)"
    while [[ -n "$(find_prefix_wineserver "$prefix")" ]]; do
        sleep 2
    done
    log "game exited"
    close_luna "$luna_pid" "$prefix"
    exit 0
fi

if [[ "${LUNA_OFF:-0}" == 1 ]]; then
    exec "$@"
fi

appid="$(appid_from_prefix)"

if [[ "${LUNA_DRY_RUN:-0}" == 1 ]]; then
    print_plan "$*" "$appid"
    exit 0
fi

trap stop_game TERM INT HUP
"$@" &
game_pid=$!
log "game started (pid $game_pid, appid ${appid:-none})"
[[ -n "$stopped" ]] && kill -TERM "$game_pid" 2>/dev/null  # it came before there was a game

if [[ ! "$appid" =~ ^[0-9]+$ ]]; then
    log "no Proton prefix (STEAM_COMPAT_DATA_PATH unset), skipping LunaTranslator"
elif [[ ! -f "$LUNA_EXE" ]]; then
    log "LunaTranslator not found at $LUNA_EXE"
elif ! find_protontricks; then
    log "protontricks-launch not installed (PATH, ~/.local/bin, Flatpak)"
else
    luna_pid="$(start_luna_later "$game_pid" "$appid")"
    log "LunaTranslator scheduled (pid $luna_pid)"
fi

[[ -n "$stopped" ]] && cancel_luna
# A signal ends "wait" while the game may still be saving, so wait again.
while :; do
    stopped=""
    wait "$game_pid"
    status=$?
    # "wait" can also end for a signal whose trap ran just before "stopped" was cleared.
    [[ -n "$stopped" ]] || { ((status > 128)) && kill -0 "$game_pid" 2>/dev/null; } || break
    [[ -z "$stopped" ]] || log "asked the game to stop"
done
log "game exited ($status)"
close_luna "$luna_pid" "${STEAM_COMPAT_DATA_PATH:-}"
exit "$status"
"""

# Left in place of the wrapper when LunaTranslator is removed. A Steam launch
# option that still names the wrapper keeps working: it just runs the game.
PASSTHROUGH_SCRIPT = """#!/bin/sh
# luna-launch: passthrough stub left by Furokuya after LunaTranslator was removed.
# Steam launch options that still name this file just run the game.
if [ "$#" -eq 0 ]; then
    exit 0
fi
exec "$@"
"""


def furokuya_share_dir(share_dir: Optional[Path] = None) -> Path:
    """Furokuya data directory. ``FUROKUYA_SHARE_DIR`` overrides the default for tests."""
    if share_dir is not None:
        return Path(share_dir)
    override = os.environ.get("FUROKUYA_SHARE_DIR")
    if override:
        return Path(override)
    return Path.home() / ".local" / "share" / "furokuya"


def luna_install_dir(share_dir: Optional[Path] = None) -> Path:
    return furokuya_share_dir(share_dir) / "lunatranslator"


def luna_exe_path(share_dir: Optional[Path] = None) -> Path:
    return luna_install_dir(share_dir) / LUNA_EXE_RELATIVE


def luna_userconfig_path(share_dir: Optional[Path] = None) -> Path:
    return luna_install_dir(share_dir) / LUNA_USERCONFIG_RELATIVE


def luna_wrapper_path(share_dir: Optional[Path] = None) -> Path:
    return furokuya_share_dir(share_dir) / "bin" / WRAPPER_NAME


def luna_is_installed(share_dir: Optional[Path] = None) -> bool:
    return luna_exe_path(share_dir).is_file()


PROTONTRICKS_FLATPAK_ID = "com.github.Matoking.protontricks"
# System-wide Flatpak installs; the per-user one is under ~/.local/share/flatpak.
FLATPAK_SYSTEM_DIRS = (Path("/var/lib/flatpak"),)


def _flatpak_protontricks_installed() -> bool:
    roots = [Path.home() / ".local" / "share" / "flatpak", *FLATPAK_SYSTEM_DIRS]
    return any((root / "app" / PROTONTRICKS_FLATPAK_ID).is_dir() for root in roots)


def protontricks_launch_command() -> Optional[Tuple[str, List[str]]]:
    """How to run protontricks-launch here, as ``(kind, argv)``, or None.

    Checked in the same order as the luna-launch wrapper: PATH, then
    ~/.local/bin (pip/pipx; not on the PATH Steam gives Game Mode launch
    options), then the Flatpak from Discover (the usual SteamOS install).
    """
    found = shutil.which("protontricks-launch")
    if found:
        return ("PATH", [found])
    local_bin = Path.home() / ".local" / "bin" / "protontricks-launch"
    if local_bin.is_file() and os.access(local_bin, os.X_OK):
        return ("~/.local/bin", [str(local_bin)])
    flatpak = shutil.which("flatpak")
    if flatpak and _flatpak_protontricks_installed():
        return ("Flatpak", [flatpak, "run", "--command=protontricks-launch", PROTONTRICKS_FLATPAK_ID])
    stored = stored_protontricks_command()
    if stored:
        return ("saved path", stored)
    return None


PROTONTRICKS_STORE_NAME = "protontricks-launch.cmd"


def protontricks_store_path(share_dir: Optional[Path] = None) -> Path:
    """File the luna-launch wrapper reads the stored protontricks-launch command from."""
    return furokuya_share_dir(share_dir) / PROTONTRICKS_STORE_NAME


def stored_protontricks_command(share_dir: Optional[Path] = None) -> Optional[List[str]]:
    """The stored command, or None when nothing is stored or its program is gone."""
    path = protontricks_store_path(share_dir)
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    argv = [line for line in lines if line]
    if not argv:
        return None
    program = Path(argv[0])
    if not program.is_absolute() or not program.is_file() or not os.access(program, os.X_OK):
        return None
    return argv


def remember_protontricks_command(share_dir: Optional[Path] = None) -> Optional[Tuple[str, List[str]]]:
    """Find protontricks-launch the way the Furokuya window sees it and store the absolute command.

    The wrapper Steam starts uses the stored command first, so a folder that
    is only on the window's PATH still works there. Returns what was found.
    """
    found = protontricks_launch_command()
    if found is None:
        return None
    kind, argv = found
    argv = [os.path.abspath(argv[0]), *argv[1:]]
    if any("\n" in part or "\r" in part for part in argv):
        return found
    path = protontricks_store_path(share_dir)
    text = "\n".join(argv) + "\n"
    try:
        if path.is_file() and path.read_text(encoding="utf-8") == text:
            return (kind, argv)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, text)
    except (OSError, UnicodeDecodeError) as exc:
        logger.warning("Could not store the protontricks-launch command: %s", exc)
    return (kind, argv)


def protontricks_launch_path() -> Optional[str]:
    found = protontricks_launch_command()
    return " ".join(found[1]) if found else None


def protontricks_launch_kind() -> Optional[str]:
    """Which form of protontricks-launch was found (for Settings), or None."""
    found = protontricks_launch_command()
    return found[0] if found else None


def protontricks_available() -> bool:
    return protontricks_launch_command() is not None


def _steam_app_id(app_id: str, game_data: Optional[Mapping[str, Any]]) -> str:
    """The id Steam uses for the game. A shortcut that shares its id is listed under another one."""
    return str((game_data or {}).get("shortcut_app_id") or app_id)


def find_game_prefix(app_id: str) -> Optional[Path]:
    """The Proton prefix (``pfx``) Steam made for this game, or None.

    The one in the library that holds the game comes first: a game that was
    moved can leave an old prefix behind in another library.
    """
    steam_root = SteamScanner.get_steam_root()
    libraries = library_folders(steam_root) if steam_root else []
    manifest = Path("steamapps", f"appmanifest_{app_id}.acf")
    home = next((library for library in libraries if (library / manifest).is_file()), None)
    for library in ([home] if home is not None else []) + libraries:
        prefix = library / "steamapps" / "compatdata" / str(app_id) / "pfx"
        if prefix.exists() and (prefix / "user.reg").exists():
            return prefix
    return None


def find_compatdata_path(
    app_id: str,
    game_data: Optional[Mapping[str, Any]] = None,
) -> Optional[Path]:
    """Return the Proton prefix directory (``compatdata/<appid>``) when it exists."""
    app_id = _steam_app_id(app_id, game_data)
    if not app_id.isdigit():
        return None
    candidates = []
    if game_data:
        library = game_data.get("library_path")
        if library:
            candidates.append(Path(library) / "steamapps" / "compatdata" / str(app_id))
    try:
        pfx = find_game_prefix(str(app_id))
    except Exception as exc:
        logger.debug("Proton prefix lookup failed for %s: %s", app_id, exc)
        pfx = None
    if pfx is not None:
        candidates.append(Path(pfx).parent)
    seen = set()
    for path in candidates:
        resolved = path
        if resolved in seen:
            continue
        seen.add(resolved)
        if resolved.is_dir():
            return resolved
    return None


def can_launch_with_luna(
    app_id: str,
    game_data: Optional[Mapping[str, Any]] = None,
    *,
    share_dir: Optional[Path] = None,
) -> bool:
    """True when the game-detail Luna launch button should be enabled."""
    if not luna_is_installed(share_dir):
        return False
    if not protontricks_available():
        return False
    if not str(app_id).isdigit():
        return False
    if find_compatdata_path(str(app_id), game_data) is None:
        return False
    return True


def launch_disabled_reason(
    app_id: str,
    game_data: Optional[Mapping[str, Any]] = None,
    *,
    share_dir: Optional[Path] = None,
) -> str:
    if not luna_is_installed(share_dir):
        return "Install LunaTranslator in Settings first."
    if not protontricks_available():
        return "protontricks-launch was not found. Install protontricks to launch LunaTranslator."
    if not str(app_id).isdigit():
        return "This game has no Proton app id."
    if find_compatdata_path(str(app_id), game_data) is None:
        return "No Proton prefix yet. Launch the game once through Steam first."
    return ""


def installed_record(config: Optional[Mapping[str, Any]] = None, share_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Return the optional ``luna`` config dict, or a status derived from disk."""
    record: Dict[str, Any] = {}
    if config:
        stored = config.get("luna")
        if isinstance(stored, dict):
            record = dict(stored)
    record["installed"] = luna_is_installed(share_dir)
    record.setdefault("path", str(luna_install_dir(share_dir)))
    record.setdefault("exe", str(luna_exe_path(share_dir)))
    record.setdefault("wrapper", str(luna_wrapper_path(share_dir)))
    return record


def write_wrapper(share_dir: Optional[Path] = None) -> Path:
    """Install the bash wrapper under the Furokuya bin directory."""
    return _write_wrapper_text(luna_wrapper_path(share_dir), WRAPPER_SCRIPT)


def write_passthrough_wrapper(share_dir: Optional[Path] = None) -> Path:
    """Replace the wrapper with a stub that only runs ``"$@"``."""
    return _write_wrapper_text(luna_wrapper_path(share_dir), PASSTHROUGH_SCRIPT)


def wrapper_is_full(share_dir: Optional[Path] = None) -> bool:
    """True when the wrapper on disk is the full Luna wrapper, not the stub."""
    path = luna_wrapper_path(share_dir)
    try:
        return path.is_file() and path.read_text(encoding="utf-8") == WRAPPER_SCRIPT
    except OSError:
        return False


def refresh_wrapper(share_dir: Optional[Path] = None) -> bool:
    """Bring a wrapper an older Furokuya wrote up to date. True when it was replaced.

    Steam starts the file for every game with the launch option, so a fix has to
    reach the file itself. Only Furokuya's own full wrapper is replaced: never a stub,
    and nothing is made where there is no wrapper.
    """
    path = luna_wrapper_path(share_dir)
    try:
        if not luna_is_installed(share_dir) or path.is_symlink() or not path.is_file():
            return False
        text = path.read_text(encoding="utf-8", errors="replace")
        head = "\n".join(text.splitlines()[:5])
        if text == WRAPPER_SCRIPT or "# luna-launch: Steam launch-option wrapper" not in head \
                or "Written by Furokuya" not in head:
            return False
        write_wrapper(share_dir)
    except OSError as exc:
        logger.warning("The LunaTranslator wrapper could not be brought up to date: %s", exc)
        return False
    logger.info("Brought the LunaTranslator wrapper up to date")
    return True


def ensure_wrapper_for_option(wrapper_path: Path, share_dir: Optional[Path] = None) -> None:
    """Make sure ``wrapper_path`` starts LunaTranslator before a Steam option names it.

    Raises LunaError when LunaTranslator is not installed (it may have been
    removed since the change was queued) or the wrapper cannot be written, so
    no launch option ever names a missing file.
    """
    if not luna_is_installed(share_dir):
        raise LunaError("LunaTranslator is not installed, so its launch option was not added.")
    path = Path(wrapper_path)
    if path == luna_wrapper_path(share_dir):
        try:
            if not wrapper_is_full(share_dir) or not os.access(path, os.X_OK):
                write_wrapper(share_dir)
        except OSError as exc:
            raise LunaError(f"The LunaTranslator wrapper could not be written ({exc}), so nothing was changed.") from exc
    if not path.is_file() or not os.access(path, os.X_OK):
        raise LunaError(f"The LunaTranslator wrapper {path} is missing, so its launch option was not added.")


def _write_wrapper_text(dest: Path, text: str) -> Path:
    """Write the wrapper through a temp file and rename, so a running bash never sees a half-written script."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name(dest.name + ".furokuya-partial")
    try:
        partial.write_text(text, encoding="utf-8")
        partial.chmod(0o755)
        os.replace(partial, dest)  # replaces a symlink itself, never its target
    finally:
        if partial.exists():
            try:
                partial.unlink()
            except OSError:
                pass
    return dest


def _unix_path(argument: str, process_folder: Path) -> str:
    """A path from a command line of Wine, such as ``Z:\\home\\user\\x.exe``, as a Linux path in lower case."""
    path = argument.replace("\\", "/")
    drive = re.match(r"([a-z]:)/", path, re.IGNORECASE)
    if drive is None:
        return path.lower()
    root = "/"
    if drive[1].lower() != "z:":  # Z: is the whole system
        try:
            environ = os.fsdecode((process_folder / "environ").read_bytes()).split("\0")
            prefix = next(item.partition("=")[2] for item in environ if item.startswith("WINEPREFIX="))
            root = os.path.realpath(os.path.join(prefix, "dosdevices", drive[1].lower()))
        except (OSError, StopIteration):
            pass
    return os.path.join(root, path[3:]).lower()


def luna_is_running(share_dir: Optional[Path] = None) -> bool:
    """True when a program from the managed LunaTranslator folder is running.

    Wine shows such a program with the Linux path it was started with or with
    its Windows path, so both count. So does one that has program files from
    the folder open, whatever its command line says.
    """
    app = luna_install_dir(share_dir) / LUNA_APP_NAME
    folders = {f"{path}/".lower() for path in (app, os.path.realpath(app))}
    try:
        pids = [name for name in os.listdir(running_game.PROC_ROOT) if name.isdigit()]
    except OSError:
        return False
    for pid in pids:
        folder = running_game.PROC_ROOT / pid
        try:
            arguments = os.fsdecode((folder / "cmdline").read_bytes()).split("\0")
        except OSError:
            continue  # it has just ended
        for argument in arguments:
            if ".exe" not in argument.lower():
                continue
            path = _unix_path(argument, folder)
            if any(luna in path and ".exe" in path.partition(luna)[2] for luna in folders):
                return True
    return bool(running_game.programs_using(app, lambda name: not name.lower().endswith((".exe", ".dll"))))


def _github_headers() -> Dict[str, str]:
    return {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"Furokuya/{get_version()} (+https://github.com/xjmac/Furokuya)",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _http_get(url: str, *, stream: bool = False, timeout: int = LUNA_HTTP_TIMEOUT) -> Any:
    return requests.get(url, headers=_github_headers(), timeout=timeout, stream=stream)


def parse_asset_digest(digest: Any) -> str:
    """Return a lowercase sha256 hex digest from a GitHub asset ``digest`` field."""
    if not isinstance(digest, str) or not digest.strip():
        raise LunaError("Release asset is missing a checksum digest")
    algo, sep, hexdigest = digest.strip().partition(":")
    if sep != ":" or algo.lower() != "sha256":
        raise LunaError("Release asset digest is not a sha256 checksum")
    hexdigest = hexdigest.lower()
    if len(hexdigest) != 64:
        raise LunaError("Release asset digest is not a sha256 checksum")
    try:
        int(hexdigest, 16)
    except ValueError as exc:
        raise LunaError("Release asset digest is not a sha256 checksum") from exc
    return hexdigest


def fetch_release_asset() -> Dict[str, Any]:
    """Read the official x64 zip from the GitHub releases API. Does not download the zip."""
    try:
        response = _http_get(GITHUB_RELEASES_URL, timeout=LUNA_HTTP_TIMEOUT)
        response.raise_for_status()
        payload = response.json()
    except LunaError:
        raise
    except Exception as exc:
        raise LunaError(f"Failed to read LunaTranslator releases: {exc}") from exc
    if not isinstance(payload, dict):
        raise LunaError("LunaTranslator release metadata was not an object")
    assets = payload.get("assets") or []
    asset = None
    for item in assets:
        if isinstance(item, dict) and item.get("name") == LUNA_ASSET_NAME:
            asset = item
            break
    if asset is None:
        raise LunaError(f"Release has no {LUNA_ASSET_NAME} asset")
    size = asset.get("size")
    if not isinstance(size, int) or size <= 0:
        raise LunaError("Release asset size is missing")
    if size > LUNA_MAX_DOWNLOAD_BYTES:
        raise LunaError(f"Release asset size of {size} bytes is too large to be LunaTranslator")
    digest = parse_asset_digest(asset.get("digest"))
    url = asset.get("browser_download_url")
    if not isinstance(url, str) or not url.startswith("https://"):
        raise LunaError("Release asset download URL is missing")
    tag = str(payload.get("tag_name") or payload.get("name") or "").strip()
    return {
        "name": LUNA_ASSET_NAME,
        "size": size,
        "sha256": digest,
        "url": url,
        "tag": tag,
        "version": tag,
    }


def _download_verified_zip(url: str, dest: Path, *, size: int, sha256: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    hasher = hashlib.sha256()
    total = 0
    response: Any = None
    try:
        response = _http_get(url, stream=True, timeout=LUNA_DOWNLOAD_TIMEOUT)
        response.raise_for_status()
        with open(dest, "wb") as handle:
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                if not chunk:
                    continue
                total += len(chunk)
                if total > size:
                    raise LunaError("Downloaded LunaTranslator zip is larger than the size of the release asset")
                handle.write(chunk)
                hasher.update(chunk)
            handle.flush()
            os.fsync(handle.fileno())
    except LunaError:
        if dest.exists():
            dest.unlink()
        raise
    except Exception as exc:
        if dest.exists():
            dest.unlink()
        raise LunaError(f"Failed to download LunaTranslator: {exc}") from exc
    finally:
        if hasattr(response, "close"):
            response.close()
    if total != size:
        dest.unlink(missing_ok=True)
        raise LunaError("Downloaded LunaTranslator zip size does not match the release asset")
    if hasher.hexdigest() != sha256:
        dest.unlink(missing_ok=True)
        raise LunaError("Downloaded LunaTranslator zip checksum does not match the release asset")


def _extract_luna_zip(archive: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(archive, "r") as zf:
            PatchExecutionEngine._safe_extract_zip(zf, dest)
    except PatchSecurityError as exc:
        raise LunaError(f"LunaTranslator zip was refused: {exc}") from exc
    except LunaError:
        raise
    except Exception as exc:
        raise LunaError(f"Failed to extract LunaTranslator: {exc}") from exc
    exe = dest / LUNA_EXE_RELATIVE
    if not exe.is_file():
        raise LunaError("LunaTranslator zip did not contain LunaTranslator_x64/LunaTranslator.exe")


def _beside(install_dir: Path, suffix: str) -> Path:
    return install_dir.with_name(install_dir.name + suffix)


def _old_dir(install_dir: Path) -> Path:
    """Where an update puts the previous version while it swaps. Known to uninstall.sh."""
    return _beside(install_dir, ".furokuya-old")


def _partial_dir(install_dir: Path) -> Path:
    """Where an update unpacks the new version. Known to uninstall.sh."""
    return _beside(install_dir, ".furokuya-partial")


def _download(install_dir: Path) -> Path:
    return _beside(install_dir, ".furokuya-download.zip")


def _removal_copy(install_dir: Path) -> Path:
    """The copy of ``userconfig`` a removal by an older Furokuya can have left. Known to uninstall.sh."""
    return _beside(install_dir, "-userconfig.furokuya-keep")


def _found_dirs(install_dir: Path) -> List[Path]:
    """Settings that did not fit beside the ones in use. Known to uninstall.sh."""
    return sorted(install_dir.parent.glob(f"{install_dir.name}-settings.furokuya-found*"))


def has_kept_settings(share_dir: Optional[Path] = None) -> bool:
    """True when LunaTranslator is gone, but settings of it are left that ``remove_luna`` can still delete."""
    install_dir = luna_install_dir(share_dir)
    if luna_is_installed(share_dir):
        return False
    places = [install_dir / LUNA_APP_NAME / part for part in LUNA_KEPT_PARTS]
    places += [_old_dir(install_dir) / LUNA_APP_NAME / part for part in LUNA_KEPT_PARTS]
    return any(map(os.path.lexists, [*places, _removal_copy(install_dir), *_found_dirs(install_dir)]))


def _delete(path: Path) -> None:
    """Delete a file, a link or a folder. Nothing behind a link is touched."""
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    elif os.path.lexists(path):
        path.unlink()


def _delete_cache_leavings(app: Path) -> None:
    """Unfinished downloads and scratch files, which nobody needs back."""
    cache = app / "cache"
    if cache.is_dir() and not cache.is_symlink():
        for item in (cache / "temp", *cache.glob("update*")):
            _delete(item)


def _same_or_cut_off(source: Path, dest: Path, cut_off: bool) -> bool:
    """True when ``source`` holds all of ``dest``: the same bytes or, with ``cut_off``, more of them."""
    if source.is_symlink() or dest.is_symlink():
        return source.is_symlink() and dest.is_symlink() and os.readlink(source) == os.readlink(dest)
    if not (source.is_file() and dest.is_file()):
        return False
    size, more = dest.stat().st_size, source.stat().st_size
    if size != more and not (cut_off and size < more):
        return False
    with open(source, "rb") as left, open(dest, "rb") as right:
        while chunk := right.read(1024 * 1024):
            if left.read(len(chunk)) != chunk:
                return False
    return True


def _take_in(source: Path, dest: Path, cut_off: bool) -> bool:
    """Move into ``dest`` what only ``source`` has. True when nothing is left in ``source``.

    What ``dest`` has stays as it is, except a file that is a cut-off copy.
    """
    if not os.path.lexists(source):
        return True
    if not os.path.lexists(dest):
        dest.parent.mkdir(parents=True, exist_ok=True)
        source.rename(dest)
        return True
    if any(path.is_symlink() or not path.is_dir() for path in (source, dest)):
        if not _same_or_cut_off(source, dest, cut_off):
            return False
        source.replace(dest)
        return True
    complete = True
    present = set(os.listdir(dest))
    for name in sorted(os.listdir(source)):
        # The journal of a database only fits the database it was written for.
        database = re.sub(r"-(wal|shm|journal)$", "", name)
        if database != name and database in present and name not in present:
            complete = False
        elif not _take_in(source / name, dest / name, cut_off):
            complete = False
    if complete:
        source.rmdir()
    return complete


def _set_aside(source: Path, install_dir: Path, name: str) -> None:
    """Keep ``source`` as ``name`` in the first folder for such finds that does not have one yet."""
    number = 1
    while True:
        found = _beside(install_dir, "-settings.furokuya-found" + (f"-{number}" if number > 1 else ""))
        if not os.path.lexists(found / name):
            break
        number += 1
    found.mkdir(exist_ok=True)
    source.rename(found / name)


def _recover_leftovers(install_dir: Path) -> None:
    """Bring back what an interrupted update or removal left beside the install.

    Only renames, so it can be interrupted as well and done again. A leftover is
    deleted only after everything of the user's was moved out of it. When both
    it and the install have a file, the install keeps its own and the other one
    is kept in a folder of its own (``_found_dirs``).
    """
    old, partial = _old_dir(install_dir), _partial_dir(install_dir)
    if os.path.lexists(old) and not os.path.lexists(install_dir):
        # An update that stopped between its two renames: undo it.
        for part in LUNA_KEPT_PARTS:
            there = old / LUNA_APP_NAME / part
            moved = partial / LUNA_APP_NAME / part
            if os.path.lexists(moved) and not os.path.lexists(there):
                moved.rename(there)
        old.rename(install_dir)
        logger.info("Put LunaTranslator back after an interrupted update")
    app = install_dir / LUNA_APP_NAME
    # Without the program the rest is what an interrupted removal left. An older
    # Furokuya was copying the settings back then, so a file can be cut short.
    cut_off = not (install_dir / LUNA_EXE_RELATIVE).is_file()
    if old.is_symlink():
        _set_aside(old, install_dir, install_dir.name)  # an older Furokuya renamed a link of the user's
    _delete_cache_leavings(old / LUNA_APP_NAME)
    leftovers = [(_removal_copy(install_dir), "userconfig")]
    leftovers += [(old / LUNA_APP_NAME / part, part) for part in LUNA_KEPT_PARTS]
    for source, part in leftovers:
        if not _take_in(source, app / part, cut_off):
            _set_aside(source, install_dir, part)
    for rubbish in (old, partial, _download(install_dir)):
        _delete(rubbish)


def _refuse_links(install_dir: Path) -> None:
    for path in (install_dir, install_dir / LUNA_APP_NAME):
        if path.is_symlink():
            raise LunaError(f"{path} is a link. Furokuya does not change LunaTranslator behind a link; nothing was changed.")


def _prepare_change(install_dir: Path) -> List[str]:
    """Before an update or removal: recover leftovers. Returns notes for the user."""
    _refuse_links(install_dir)
    try:
        _recover_leftovers(install_dir)
    except OSError as exc:
        raise LunaError(f"What an interrupted LunaTranslator update or removal left could not be put back: {exc}") from exc
    _refuse_links(install_dir)
    return [
        f"{path} has LunaTranslator settings from before an interrupted update or removal. They differ from the "
        "ones in use, so Furokuya kept both. Delete that folder if you do not need it."
        for path in _found_dirs(install_dir) if any(path.iterdir())
    ]


def _swap_in(install_dir: Path, staging: Path) -> None:
    """Put the unpacked version in place of the installed one, with the user's own folders in it.

    Only renames: the folders can be many GB. Leaves everything as it was when
    it fails. See ``_recover_leftovers`` for when it is killed.
    """
    app, new_app, old = install_dir / LUNA_APP_NAME, staging / LUNA_APP_NAME, _old_dir(install_dir)
    try:
        kept = [part for part in LUNA_KEPT_PARTS if os.path.lexists(app / part)]
        for part in kept:
            _delete(new_app / part)
        if os.path.lexists(install_dir):
            install_dir.rename(old)
        for part in kept:
            (old / LUNA_APP_NAME / part).rename(new_app / part)
        staging.rename(install_dir)
    except BaseException as exc:
        if os.path.lexists(old):
            _recover_leftovers(install_dir)
        if isinstance(exc, OSError):
            raise LunaError(f"LunaTranslator could not be replaced: {exc}") from exc
        raise
    try:
        _delete_cache_leavings(install_dir / LUNA_APP_NAME)
        _delete(old)
    except OSError as exc:
        # The next update or removal deletes it.
        logger.warning("The previous LunaTranslator could not be deleted completely: %s", exc)


def install_luna(
    *,
    share_dir: Optional[Path] = None,
    config: Optional[Dict[str, Any]] = None,
    log_callback: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """Download, verify, and extract the official x64 zip into the Furokuya data dir.

    ``userconfig`` and ``cache`` of an installed or removed copy are kept.
    ``notes`` in the result is for the user.
    """
    def log(message: str) -> None:
        logger.info(message)
        if log_callback:
            log_callback(message)

    share = furokuya_share_dir(share_dir)
    install_dir = luna_install_dir(share)
    if luna_is_running(share):
        raise LunaError("LunaTranslator is running. Close it before installing it.")
    notes = _prepare_change(install_dir)
    staging = _partial_dir(install_dir)
    archive = _download(install_dir)
    log("Looking up the official LunaTranslator release")
    asset = fetch_release_asset()
    try:
        log(f"Downloading {asset['name']} ({asset['tag'] or 'latest'})")
        _download_verified_zip(asset["url"], archive, size=asset["size"], sha256=asset["sha256"])
        staging.mkdir(parents=True, exist_ok=True)
        log("Verifying and extracting LunaTranslator")
        _extract_luna_zip(archive, staging)
        if luna_is_running(share):  # started during the download
            raise LunaError("LunaTranslator was started in the meantime. Close it, then try again. Nothing was changed.")
        _swap_in(install_dir, staging)
        write_wrapper(share)
    finally:
        if archive.exists():
            archive.unlink()
        # With the install missing, the user's folders may be in here.
        if staging.exists() and not _old_dir(install_dir).exists():
            shutil.rmtree(staging, ignore_errors=True)

    info = {
        "installed": True,
        "version": asset.get("tag") or "",
        "tag": asset.get("tag") or "",
        "path": str(install_dir),
        "exe": str(luna_exe_path(share)),
        "wrapper": str(luna_wrapper_path(share)),
        "asset": LUNA_ASSET_NAME,
        "sha256": asset["sha256"],
        "size": asset["size"],
        "project_url": LUNA_PROJECT_URL,
        "license": "GPL-3.0",
    }
    if config is not None:
        config["luna"] = info
    log(f"LunaTranslator {info['version'] or 'release'} installed")
    return {**info, "notes": notes}


def update_luna(
    *,
    share_dir: Optional[Path] = None,
    config: Optional[Dict[str, Any]] = None,
    log_callback: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """Re-download the official zip and keep the settings and the history."""
    return install_luna(share_dir=share_dir, config=config, log_callback=log_callback)


def _strip_to_settings(install_dir: Path) -> None:
    """Delete LunaTranslator in place, around the folders to keep. The program goes first, so it is gone at once."""
    app = install_dir / LUNA_APP_NAME
    _delete(install_dir / LUNA_EXE_RELATIVE)
    for entry in [*install_dir.iterdir(), *(app.iterdir() if app.is_dir() else ())]:
        if entry != app and not (entry.parent == app and entry.name in LUNA_KEPT_PARTS):
            _delete(entry)
    _delete_cache_leavings(app)
    for folder in (app, install_dir):
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()


def remove_luna(
    *,
    share_dir: Optional[Path] = None,
    config: Optional[Dict[str, Any]] = None,
    wipe_userconfig: bool = False,
) -> Dict[str, Any]:
    """Delete the managed install. ``userconfig`` and ``cache`` are kept unless ``wipe_userconfig`` is true.

    The wrapper is replaced by a passthrough stub rather than deleted, so a
    Steam launch option that still names it keeps launching the game.
    ``notes`` in the result is for the user.
    """
    share = furokuya_share_dir(share_dir)
    install_dir = luna_install_dir(share)
    if luna_is_running(share):
        raise LunaError("LunaTranslator is running. Close it before removing it.")
    notes = _prepare_change(install_dir)
    if wipe_userconfig:
        _delete(luna_exe_path(share))
        for path in (install_dir, *_found_dirs(install_dir)):
            _delete(path)
        notes = []
    elif install_dir.exists():
        _strip_to_settings(install_dir)
    kept_userconfig = install_dir.exists()
    write_passthrough_wrapper(share)
    try:
        # A queued "on" would name the wrapper again after this removal.
        steam_guard.drop_pending_luna_enables(share)
    except OSError as exc:
        # It is refused anyway when it is applied without LunaTranslator installed.
        logger.warning("Could not drop queued LunaTranslator launch options: %s", exc)
    if config is not None:
        if wipe_userconfig or not kept_userconfig:
            config.pop("luna", None)
        else:
            config["luna"] = {
                "installed": False,
                "path": str(install_dir),
                "userconfig": str(luna_userconfig_path(share)),
            }
    return {"removed": True, "kept_userconfig": kept_userconfig, "notes": notes}


# Exit codes of the wrapper in --steam-appid mode when it went without LunaTranslator.
LAUNCH_SKIPPED = {
    21: "the game has no Proton prefix yet. Start it once through Steam first.",
    22: "LunaTranslator.exe is missing. Install LunaTranslator again in Settings.",
    23: "protontricks-launch was not found.",
    24: "the game did not start within 20 minutes. If it runs by now, press the button again.",
    25: "Steam does not run. Start Steam, then try again.",
}


def wait_for_skip_reason(launched: Any) -> str:
    """Wait until the wrapper ``launch_game_with_luna`` started ends, usually with the game.

    Returns why LunaTranslator was not started, or "". Blocks: not for the Tk thread.
    """
    if not isinstance(launched, subprocess.Popen):
        return ""
    return LAUNCH_SKIPPED.get(launched.wait(), "")


def launch_game_with_luna(
    app_id: str,
    game_data: Optional[Mapping[str, Any]] = None,
    *,
    share_dir: Optional[Path] = None,
    dry_run: bool = False,
) -> Any:
    """Start the game through the Furokuya wrapper and schedule LunaTranslator."""
    if not can_launch_with_luna(app_id, game_data, share_dir=share_dir) and not dry_run:
        raise LunaError(launch_disabled_reason(app_id, game_data, share_dir=share_dir) or "Cannot launch with LunaTranslator")
    if not luna_is_installed(share_dir):
        raise LunaError("LunaTranslator is not installed")
    prefix = find_compatdata_path(str(app_id), game_data)
    wrapper = luna_wrapper_path(share_dir)
    if not wrapper_is_full(share_dir):
        write_wrapper(share_dir)
    env = os.environ.copy()
    env["LUNA_EXE"] = str(luna_exe_path(share_dir))
    env["FUROKUYA_SHARE_DIR"] = str(furokuya_share_dir(share_dir))
    if prefix is not None:
        env["STEAM_COMPAT_DATA_PATH"] = str(prefix)
    if dry_run:
        env["LUNA_DRY_RUN"] = "1"
    command = [str(wrapper), "--steam-appid", _steam_app_id(app_id, game_data)]
    if dry_run:
        return subprocess.run(command, env=env, capture_output=True, text=True, check=False)
    if not protontricks_available():
        raise LunaError("protontricks-launch was not found")
    if prefix is None or not str(app_id).isdigit():
        raise LunaError("No Proton prefix / app id")
    # In a session of its own: it outlives this window, and so do the game and LunaTranslator.
    return subprocess.Popen(
        command, env=env, start_new_session=True, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def wrapper_launch_option(wrapper_path: Optional[Path] = None, share_dir: Optional[Path] = None) -> str:
    """Steam launch-option text that invokes the Furokuya wrapper around ``%command%``."""
    path = wrapper_path or luna_wrapper_path(share_dir)
    return f'"{path}" %command%'
