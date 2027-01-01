#!/bin/bash
# Runs Furokuya from this source folder, in a Python environment of its own (.venv).
#
# The environment is built from the pinned package list. It is built again when
# the Python it uses was replaced, when the list changed or when a package is
# missing: beside the old one, which stays in use until the new one works.
# Extra arguments go to Furokuya, for example: ./start.sh --list

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="$APP_DIR/.venv"
NEW_VENV="$APP_DIR/.venv.new"
OLD_VENV="$APP_DIR/.venv.old"
MAIN_SCRIPT="$APP_DIR/furokuya.py"
# The pinned lock is the same list the installed launcher uses.
LOCK_FILE="$APP_DIR/furokuya/requirements-lock.txt"
STAMP_NAME=".furokuya-stamp"
PY_DIR=".python-20261215"  # change it together with PY_URL, or the old runtime stays in use
LIST_NAME=".furokuya-packages"  # in the environment: the list it was built from

say() {
    echo "$*" >&2  # standard output belongs to Furokuya, for example for --list
}

fetch_runtime() {
    local PY_TAR="$APP_DIR/python_runtime.tar.gz" PY_TMP="$APP_DIR/.python_tmp"
    local PY_URL="https://github.com/astral-sh/python-build-standalone/releases/download/20261215/cpython-3.11.18+20261215-x86_64-unknown-linux-gnu-install_only.tar.gz"
    local PY_SHA256="ef9f5f57239a37e2b2cb0d8b46224e0d42726a6cf052eb66031674138bc35388"
    if ! curl -fL -o "$PY_TAR" "$PY_URL"; then
        rm -f "$PY_TAR"
        say "ERROR: Failed to download standalone Python runtime."
        return 1
    fi
    if ! echo "${PY_SHA256}  ${PY_TAR}" | sha256sum -c - >&2; then
        rm -f "$PY_TAR"
        say "ERROR: Standalone Python download failed the checksum check."
        return 1
    fi
    rm -rf "$PY_TMP"
    if ! mkdir -p "$PY_TMP" || ! tar -xzf "$PY_TAR" -C "$PY_TMP" || [ ! -x "$PY_TMP/python/bin/python3" ] \
        || ! rm -rf "${APP_DIR:?}/$PY_DIR" || ! mv "$PY_TMP/python" "$APP_DIR/$PY_DIR"; then
        rm -rf "$PY_TMP" "$PY_TAR"
        say "ERROR: The standalone Python runtime could not be unpacked."
        return 1
    fi
    rm -rf "$PY_TMP" "$PY_TAR"
    say "✓ Provisioned standalone Python runtime"
}

# A Python with Tkinter: the runtime of this folder, the system's, or a download.
pick_base_python() {
    BASE_PY="$APP_DIR/$PY_DIR/bin/python3"
    [ -x "$BASE_PY" ] && "$BASE_PY" -I -c "import tkinter" &>/dev/null && return 0
    BASE_PY="python3"
    command -v python3 >/dev/null 2>&1 && python3 -I -c "import tkinter" &>/dev/null && return 0
    say "ℹ️  System Python lacks Tkinter (standard on SteamOS). Downloading user-space Python runtime..."
    BASE_PY="$APP_DIR/$PY_DIR/bin/python3"
    fetch_runtime
}

works() {
    [ -x "$1/bin/python" ] && "$1/bin/python" -I -c "import tkinter, customtkinter, vdf, smbprotocol, PIL, requests, PySide6" &>/dev/null
}

# The real Python behind an environment, and the package list it was built from.
stamp_text() {
    local base sum
    base="$(readlink -f "$1/bin/python")" && [ -x "$base" ] || return 1
    sum="$(sha256sum "$LOCK_FILE")" || return 1
    printf 'base=%s\nlock=%s\n' "$base" "${sum%% *}"
}

# True when the environment uses a runtime that an older start.sh downloaded. The Tk
# of the first one draws text in a bitmap font.
on_old_runtime() {
    local base root
    base="$(readlink -f "$1/bin/python")" && root="$(readlink -f "$APP_DIR")" || return 1
    case "$base" in
        "$root/$PY_DIR/"*) return 1 ;;
        "$root/.python/"*|"$root/.python-"*) return 0 ;;
    esac
    return 1
}

remove_old_runtimes() {
    local dir
    for dir in "$APP_DIR"/.python "$APP_DIR"/.python-*; do
        [ "${dir##*/}" = "$PY_DIR" ] || rm -rf "$dir"
    done
}

is_current() {
    ! on_old_runtime "$1" && [ -f "$1/$STAMP_NAME" ] && [ "$(cat "$1/$STAMP_NAME")" = "$(stamp_text "$1")" ]
}

# True when every package of the list is there in its version. Needs no internet.
has_all_packages() {
    "$1/bin/python" -m pip install --disable-pip-version-check --no-index --no-deps --dry-run -r "$LOCK_FILE" &>/dev/null
}

# Packages somebody added, such as pytest or Furokuya itself with "pip install -e .".
extra_packages() {
    "$1/bin/python" -m pip list --disable-pip-version-check --format=freeze 2>/dev/null | sed 's/[ =@].*//; s/_/-/g' \
        | grep -vixF -e pip -e setuptools -e wheel \
            -f <(cat "$LOCK_FILE" "$1/$LIST_NAME" 2>/dev/null | sed -n 's/^\([A-Za-z0-9._-]*\)==.*/\1/p') | tr '\n' ' '
}

make_environment() {
    rm -rf "$NEW_VENV"
    pick_base_python || return 1
    say "Creating Python virtual environment..."
    if ! "$BASE_PY" -m venv "$NEW_VENV" >&2 || ! "$NEW_VENV/bin/python" -m pip --version &>/dev/null; then
        say "ERROR: Failed to create a virtual environment with pip (some systems have it in a package such as python3-venv)."
        return 1
    fi
    say "Installing/updating required dependencies (only when they changed)..."
    if ! "$NEW_VENV/bin/python" -m pip --disable-pip-version-check install -r "$LOCK_FILE" >&2; then
        say "ERROR: Failed to install dependencies. Please check your internet connection."
        return 1
    fi
    if ! works "$NEW_VENV"; then
        say "ERROR: The new virtual environment does not work."
        return 1
    fi
    # The commands in bin/ name the folder they were made in.
    "$BASE_PY" -I - "$NEW_VENV" "$VENV_DIR" << 'MOVE' || return 1
import sys
from pathlib import Path
new, final = (Path(name) for name in sys.argv[1:])
for path in [new / "pyvenv.cfg", *(new / "bin").iterdir()]:
    if path.is_file() and not path.is_symlink():
        data = path.read_bytes()
        if bytes(new) in data and b"\0" not in data:
            path.write_bytes(data.replace(bytes(new), bytes(final)))
MOVE
    cat "$LOCK_FILE" > "$NEW_VENV/$LIST_NAME" && stamp_text "$NEW_VENV" > "$NEW_VENV/$STAMP_NAME"
}

use_new_environment() {
    rm -rf "$OLD_VENV"
    if [ -e "$VENV_DIR" ] || [ -L "$VENV_DIR" ]; then
        mv -T "$VENV_DIR" "$OLD_VENV" || return 1
    fi
    if ! mv -T "$NEW_VENV" "$VENV_DIR"; then
        [ -e "$OLD_VENV" ] && mv -T "$OLD_VENV" "$VENV_DIR"
        return 1
    fi
}

ready_environment() {
    local extra=""
    # A start that was interrupted between the two renames.
    if [ ! -e "$VENV_DIR" ]; then
        if is_current "$NEW_VENV"; then
            mv -T "$NEW_VENV" "$VENV_DIR"
        elif [ -e "$OLD_VENV" ]; then
            mv -T "$OLD_VENV" "$VENV_DIR"
        fi
    fi
    if works "$VENV_DIR"; then
        is_current "$VENV_DIR" && return 0
        if ! on_old_runtime "$VENV_DIR" && has_all_packages "$VENV_DIR"; then
            stamp_text "$VENV_DIR" > "$VENV_DIR/$STAMP_NAME"  # nothing to change
            return 0
        fi
        extra="$(extra_packages "$VENV_DIR")"
    fi
    if make_environment && use_new_environment; then
        if [ -n "${extra// /}" ]; then
            say "ℹ️  The old .venv had more packages than Furokuya needs, and the new one does not: ${extra}"
            say "   Install them again if you need them. The old one is kept in $OLD_VENV until the next change."
        else
            rm -rf "$OLD_VENV"
            remove_old_runtimes
        fi
        return 0
    fi
    rm -rf "$NEW_VENV"
    if works "$VENV_DIR"; then
        say "⚠️  The environment could not be updated. Starting with the one that is there."
        return 0
    fi
    return 1
}

if [ ! -f "$MAIN_SCRIPT" ] || [ ! -f "$LOCK_FILE" ]; then
    say "ERROR: '$MAIN_SCRIPT' or '$LOCK_FILE' is missing."
    exit 1
fi
ready_environment || exit 1

# In place of this script, so that stopping it stops Furokuya.
exec "$VENV_DIR/bin/python" "$MAIN_SCRIPT" "$@"
