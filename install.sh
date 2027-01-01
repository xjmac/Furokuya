#!/usr/bin/env bash
set -e

# ==============================================================================
#  🎮 Furokuya - Steam Deck & Linux Installer
# ==============================================================================
#  Installs completely into user-space (~/.local/share/furokuya)
#  100% persistent across SteamOS system updates (No sudo or read-only bypass required)
#
#  Order: everything that can fail (downloads, copies, the Python environment)
#  happens beside the installed version. Then the daemon is stopped, and the new
#  version is put in place by renames, which the launcher finishes at the next start
#  when this is interrupted. Nothing is changed while a Furokuya window is open.
#
#  Functions called as "if ! f" run without "set -e", so each step in them checks
#  its own result.
# ==============================================================================

# Everything runs from one function called on the last line, so a download that
# is cut off part-way does nothing. The body is not indented: it holds files
# written word for word.
furokuya_install() {

INSTALL_DIR="${HOME}/.local/share/furokuya"
BIN_DIR="${HOME}/.local/bin"
APPS_DIR="${HOME}/.local/share/applications"
DESKTOP_DIR="${HOME}/Desktop"
LAUNCHER="${INSTALL_DIR}/bin/furokuya"
STAGE=""          # the new version, beside the installed one
COMMITTED=false   # the launcher puts STAGE in place from now on
TMP_DIR=""
SOURCE_COMMIT=""  # of a download
SOURCE_FOLDER=""  # in its archive
DAEMON_WAS=""     # "unit" or "hand" while the daemon is stopped for the swap
HAND_STARTED_DAEMON=false
PROBLEMS=()       # what failed after the new version was in place

# --- furokuya_update ---
# Furokuya's window updates itself with this script (furokuya/updater.py). It sets these three,
# reads the lines "@step TEXT" and "@ready", and answers "go". An older Furokuya runs the
# script of a newer release, so none of this may change.
RELEASE="${FUROKUYA_RELEASE:-}"              # its tag, such as v0.3.0
RELEASE_COMMIT="${FUROKUYA_COMMIT:-}"        # the commit of that tag
UPDATE_WINDOW="${FUROKUYA_UPDATE_WINDOW:-}"  # the process of the window that waits for this script
unset FUROKUYA_RELEASE FUROKUYA_COMMIT FUROKUYA_UPDATE_WINDOW

step() {
    [ -z "${UPDATE_WINDOW}" ] || printf '@step %s\n' "$1"
}

another_window_is_open() {
    local pid
    own_processes window "${INSTALL_DIR}"
    for pid in "${OWN_PIDS[@]}"; do
        [ "${pid}" = "${UPDATE_WINDOW}" ] || return 0
    done
    return 1
}

# Everything is prepared. The window closes itself after its "go"; without that it is gone or gave up.
let_the_window_close() {
    local answer="" tries=0
    printf '@ready\n'
    read -r answer || true
    [ "${answer}" = go ] || return 1
    while [ "${tries}" -lt 150 ]; do
        own_processes window "${INSTALL_DIR}"
        [ "${#OWN_PIDS[@]}" -gt 0 ] || return 0
        sleep 0.2
        tries=$((tries + 1))
    done
    echo "❌ Error: A Furokuya window is still open. Nothing was changed."
    return 1
}
# --- end furokuya_update ---

# 7-Zip 26.04 standalone console build. `l -ba -slt` lists members and
# `x -y -oDIR` extracts. The archive's 7zz is installed under the name 7z.
SEVEN_ZIP_VERSION="26.04"
SEVEN_ZIP_URL="https://github.com/ip7z/7zip/releases/download/${SEVEN_ZIP_VERSION}/7z2604-linux-x64.tar.xz"
SEVEN_ZIP_SHA256="fc0327ba27e89bd086cf426dff17d77de582953cdbbc10a6576540a06853ffcd"

# python-build-standalone release 20261215, install_only, from that release's SHA256SUMS.
# Releases before 20261208 have a Tk without Xft: it draws every text, and the round
# corners of CustomTkinter, in a bitmap font. A new release needs a new PY_DIR as well,
# or the runtime that is installed already stays in use.
PY_URL="https://github.com/astral-sh/python-build-standalone/releases/download/20261215/cpython-3.11.18+20261215-x86_64-unknown-linux-gnu-install_only.tar.gz"
PY_SHA256="ef9f5f57239a37e2b2cb0d8b46224e0d42726a6cf052eb66031674138bc35388"
PY_DIR="python-20261215"

# --- fetch_checked ---
fetch_checked() {
    local url="$1"
    local dest="$2"
    local sha256="$3"
    if ! curl -fL -o "${dest}" "${url}"; then
        rm -f "${dest}"
        echo "❌ Error: Failed to download ${url}."
        return 1
    fi
    if ! echo "${sha256}  ${dest}" | sha256sum -c -; then
        rm -f "${dest}"
        echo "❌ Error: Download failed the checksum check."
        return 1
    fi
}
# --- end fetch_checked ---

# --- fetch_source_tree ---
# Downloads the newest commit on main, or the release an update is for. The check below shows that the
# archive is of the commit GitHub named, so it finds a mixed-up or cut-off download.
# It is no proof of who wrote it: that rests on GitHub and HTTPS alone. The Python
# runtime and 7-Zip are compared with a SHA-256 that is part of this script.
fetch_source_tree() {
    local dest_dir="$1"
    local api="https://api.github.com/repos/xjmac/Furokuya/commits/main"
    local sha tar_file
    if [ -n "${RELEASE}" ]; then
        sha="${RELEASE_COMMIT}"
    elif ! sha=$(curl -fsSL \
        -H "Accept: application/vnd.github+json" \
        -H "User-Agent: furokuya-install" \
        "${api}" | "${BASE_PY}" -I -c 'import json,sys; print(json.load(sys.stdin)["sha"])'); then
        echo "❌ Error: Could not resolve the Furokuya source commit."
        return 1
    fi
    if ! [[ "${sha}" =~ ^[0-9a-f]{40}$ ]]; then
        echo "❌ Error: Could not resolve the Furokuya source commit."
        return 1
    fi
    tar_file="${dest_dir}/furokuya-source.tar.gz"
    if ! curl -fL -o "${tar_file}" "https://github.com/xjmac/Furokuya/archive/${sha}.tar.gz"; then
        rm -f "${tar_file}"
        echo "❌ Error: Failed to download Furokuya source."
        return 1
    fi
    # --- verify_source_archive ---
    if ! SOURCE_FOLDER="$("${BASE_PY}" -I - "${tar_file}" "${sha}" << 'VERIFY_SOURCE'
import re
import sys
import tarfile
path, sha = sys.argv[1], sys.argv[2]
with tarfile.open(path, "r:gz") as archive:
    next(iter(archive))
    comment = archive.pax_headers.get("comment", "")
    names = archive.getnames()
if comment != sha:
    raise SystemExit(1)
# One folder, called after the repository and the commit. The repository may be renamed.
prefix = names[0].split("/")[0] if names else ""
if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*-" + sha, prefix):
    raise SystemExit(1)
if not all(name == prefix or name.startswith(prefix + "/") for name in names):
    raise SystemExit(1)
print(prefix)
VERIFY_SOURCE
    )"; then
        rm -f "${tar_file}"
        echo "❌ Error: Furokuya source archive failed the commit check."
        return 1
    fi
    # --- end verify_source_archive ---
    if ! tar -xzf "${tar_file}" -C "${dest_dir}"; then
        echo "❌ Error: The Furokuya source could not be unpacked."
        return 1
    fi
    rm -f "${tar_file}"
    SOURCE_COMMIT="${sha}"
}
# --- end fetch_source_tree ---

# --- is_steamos ---
# SteamOS replaces /usr on every update, so a venv built on the system Python
# breaks after an update. On SteamOS Furokuya always uses its own runtime.
is_steamos() {
    local release="${FUROKUYA_OS_RELEASE:-/etc/os-release}"
    [ -r "${release}" ] || return 1
    grep -Eq '^ID="?steamos"?$|^VARIANT_ID="?steamdeck"?$' "${release}"
}
# --- end is_steamos ---

# Everything below writes to STAGE only.
copy_source() {
    local src="$1" item
    for item in furokuya assets scripts; do
        if [ ! -d "${src}/${item}" ]; then
            echo "❌ Error: ${item} is not included in this Furokuya source (${src})."
            return 1
        fi
        cp -r "${src}/${item}" "${STAGE}/" || return 1
    done
    for item in furokuya.py vndb_steam_database.json; do
        if [ -f "${src}/${item}" ]; then
            cp "${src}/${item}" "${STAGE}/" || return 1
        fi
    done
    # An installed copy has no git history to work its version out from.
    "${BASE_PY}" -I "${STAGE}/furokuya/version.py" "${src}" "${STAGE}/furokuya/build_info.json" "${SOURCE_COMMIT}" "${RELEASE#v}" || return 1
    find "${STAGE}" -type d -name __pycache__ -prune -exec rm -rf {} +
}

# --- install_7zip ---
seven_zip_works() {
    # Bash runs an empty file without an error.
    [ -s "$1" ] && "$1" i >/dev/null 2>&1
}

install_7zip() {
    local tmp="${STAGE}/7z.download" archive
    archive="${tmp}/7z.tar.xz"
    mkdir -p "${tmp}" || return 1
    if ! fetch_checked "${SEVEN_ZIP_URL}" "${archive}" "${SEVEN_ZIP_SHA256}"; then
        rm -rf "${tmp}"
        return 1
    fi
    if ! tar -xJf "${archive}" -C "${tmp}" || [ ! -f "${tmp}/7zz" ] || [ ! -f "${tmp}/License.txt" ]; then
        echo "❌ Error: 7-Zip archive did not contain 7zz and License.txt."
        rm -rf "${tmp}"
        return 1
    fi
    chmod 755 "${tmp}/7zz" || return 1
    if ! seven_zip_works "${tmp}/7zz"; then
        echo "❌ Error: The downloaded 7-Zip does not run on this computer."
        rm -rf "${tmp}"
        return 1
    fi
    mv "${tmp}/7zz" "${STAGE}/bin/7z" || return 1
    mv "${tmp}/License.txt" "${STAGE}/bin/7z.LICENSE" || return 1
    printf '%s\n' "${SEVEN_ZIP_VERSION}" > "${STAGE}/bin/7z.version" || return 1
    rm -rf "${tmp}"
}

# Downloads 7-Zip only when the installed one is another version or does not run.
provide_7zip() {
    local current="${INSTALL_DIR}/bin/7z" other
    if [ "$(cat "${current}.version" 2>/dev/null)" = "${SEVEN_ZIP_VERSION}" ] && seven_zip_works "${current}"; then
        echo "✓ 7-Zip ${SEVEN_ZIP_VERSION} is installed already"
        return 0
    fi
    echo "📦 Downloading 7-Zip ${SEVEN_ZIP_VERSION}..."
    install_7zip && return 0
    for other in "${current}" "$(command -v 7z)"; do
        if [ -n "${other}" ] && seven_zip_works "${other}"; then
            # Furokuya takes its own copy before any other, so one that does not run has to go.
            if [ "${other}" != "${current}" ] && [ -e "${current}" ]; then
                rm -f "${current}" || return 1
            fi
            echo "⚠️  7-Zip ${SEVEN_ZIP_VERSION} could not be downloaded. Furokuya goes on using ${other}."
            return 0
        fi
    done
    return 1
}
# --- end install_7zip ---

# --- own_processes ---
# Sets OWN_PIDS to this user's processes that run the Furokuya in the folder $2: its
# daemons when $1 is "daemon", and everything else (a window) when it is "window".
# The launcher becomes <folder>/venv/bin/python3 -m furokuya; before that it
# is bash with the launcher as its argument. Versions of Furokuya since the first one
# with this launcher look like that. FUROKUYA_PROC_DIR is a test hook for a fake /proc.
own_processes() {
    local kind="$1" install="$2" real dir arg is
    local -a args
    real="$(readlink -f "${install}")"
    OWN_PIDS=()
    for dir in "${FUROKUYA_PROC_DIR:-/proc}"/[0-9]*; do
        [ -r "${dir}/cmdline" ] && [ -O "${dir}" ] && [ "${dir##*/}" != "$$" ] || continue
        args=()
        { mapfile -d '' -t args < "${dir}/cmdline"; } 2>/dev/null || continue
        case "${args[0]:-}" in
            "${install}/venv/bin/python3"|"${real}/venv/bin/python3")
                [ "${args[1]:-} ${args[2]:-}" = "-m furokuya" ] || continue
                args=("${args[@]:3}")
                ;;
            bash|*/bash)
                [ -n "${args[1]:-}" ] && [ "${args[1]}" -ef "${install}/bin/furokuya" ] || continue
                args=("${args[@]:2}")
                ;;
            *) continue ;;
        esac
        is=window
        for arg in "${args[@]}"; do
            case "${arg}" in
                --da*|--se*) is=daemon ;;
            esac
        done
        [ "${is}" = "${kind}" ] && OWN_PIDS+=("${dir##*/}")
    done
    return 0
}

# Returns 1 while Furokuya is open and the user gives up, or there is nobody to ask.
wait_for_furokuya_to_close() {
    local install="$1" answer
    while :; do
        own_processes window "${install}"
        [ "${#OWN_PIDS[@]}" -gt 0 ] || return 0
        echo "⚠️  Furokuya is open (process ${OWN_PIDS[*]}). Close it first, also when it is open in Game Mode."
        echo "    A patch or restore that runs in it is finished before it closes."
        [ -t 0 ] || return 1
        echo ""
        answer=""
        read -r -p "Press Enter to check again, or type q to stop: " answer || return 1
        case "${answer}" in
            [qQ]*) return 1 ;;
        esac
    done
}

# Ends the daemons of this install that no user unit manages, and waits for them:
# a running patch job is finished first. Sets HAND_STARTED_DAEMON when there was one.
stop_own_daemons() {
    local install="$1" pid asked=" "
    while :; do
        own_processes daemon "${install}"
        [ "${#OWN_PIDS[@]}" -gt 0 ] || return 0
        for pid in "${OWN_PIDS[@]}"; do
            case "${asked}" in
                *" ${pid} "*) continue ;;
            esac
            HAND_STARTED_DAEMON=true
            asked="${asked}${pid} "
            echo "Stopping the Furokuya daemon that was started by hand (process ${pid}; waits for a running patch job to finish)..."
            kill -TERM "${pid}" 2>/dev/null || true
        done
        sleep 0.5
    done
}
# --- end own_processes ---

# --- furokuya_user_service ---
# The Quick Access plugin talks to `furokuya --daemon` over its socket. A systemd
# *user* unit starts it with the session as the desktop user (the daemon
# refuses to run as root) and restarts it after a crash. On stop or SIGTERM the
# daemon first lets the running job finish, so TimeoutStopSec must cover the
# longest job limit (4 hours for apply_patch, restore_backup and
# restore_via_steam) plus the 30 second stop grace; it is 4 h 1.5 min here.
# KillMode=mixed sends SIGTERM to the daemon only, never to a patch installer
# it is waiting for.
FUROKUYA_SERVICE_NAME="furokuya.service"
furokuya_service_unit_path() {
    printf '%s/systemd/user/%s\n' "${XDG_CONFIG_HOME:-${HOME}/.config}" "${FUROKUYA_SERVICE_NAME}"
}

# Stop a Furokuya daemon that was started by hand (not by the user unit) so that
# only the unit-managed daemon is left running. Only this user's own processes
# whose command line is the Furokuya launcher (or `-m furokuya`) with
# --daemon are signalled, and never one that lives in the furokuya.service cgroup.
# One with another HOME has a socket of its own and stays. SIGTERM only: the
# daemon lets a running job finish. FUROKUYA_PROC_DIR is a test hook for a fake /proc.
stop_hand_started_daemon() {
    local launcher="$1" proc="${FUROKUYA_PROC_DIR:-/proc}" dir pid i arg matched has_daemon home
    local -a args
    local -a stopped=()
    for dir in "${proc}"/[0-9]*; do
        [ -r "${dir}/cmdline" ] && [ -O "${dir}" ] || continue
        pid="${dir##*/}"
        [ "${pid}" = "$$" ] && continue
        args=()
        mapfile -d '' -t args < "${dir}/cmdline" 2>/dev/null || continue
        matched=0
        has_daemon=0
        for i in "${!args[@]}"; do
            arg="${args[$i]}"
            [ "${arg}" = "--daemon" ] && has_daemon=1
            if [ "${i}" -le 2 ] && { [ "${arg}" = "${launcher}" ] || [ "${arg##*/}" = "furokuya" ]; }; then
                matched=1
            fi
        done
        [ "${matched}" = 1 ] && [ "${has_daemon}" = 1 ] || continue
        if [ -r "${dir}/cgroup" ] && [[ "$(< "${dir}/cgroup")" == *"${FUROKUYA_SERVICE_NAME}"* ]]; then
            continue
        fi
        home=""  # of a program that is just starting another one, /proc says nothing: leave it alone
        # And one that has just ended has no entry any more, which may not stop the installation.
        { while IFS= read -r -d '' arg; do
            case "${arg}" in
                HOME=*) home="${arg#HOME=}" ;;
            esac
        done < "${dir}/environ"; } 2>/dev/null || true
        [ "${home}" = "${HOME}" ] || continue
        if kill -TERM "${pid}" 2>/dev/null; then
            stopped+=("${pid}")
        fi
    done
    [ "${#stopped[@]}" -gt 0 ] || return 0
    echo "• Stopped a Furokuya daemon that was started by hand (pid ${stopped[*]}); the user service takes over."
    for pid in "${stopped[@]}"; do
        for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
            kill -0 "${pid}" 2>/dev/null || break
            sleep 0.25
        done
        if kill -0 "${pid}" 2>/dev/null; then
            echo "  (pid ${pid} is still finishing a running job and will exit when it is done)"
        fi
    done
    return 0
}

# The program for ExecStart=, in double quotes: \ and " are special there, and %.
# systemd refuses a program whose path has quotes, \, or * ? [ in it. As an argument
# of env such a path is fine; a $ has to be doubled there.
unit_command() {
    local path="$1" env=""
    case "${path}" in
        *[\"\'\\*?[]*)
            env="/usr/bin/env "
            path="${path//\$/\$\$}"
            ;;
    esac
    path="${path//\\/\\\\}"
    path="${path//\"/\\\"}"
    printf '%s"%s"' "${env}" "${path//%/%%}"
}

install_furokuya_service() {
    local launcher="$1" unit
    unit="$(furokuya_service_unit_path)"
    if ! mkdir -p "$(dirname "${unit}")"; then
        echo "⚠️  Could not create $(dirname "${unit}"); start the daemon by hand with: ${launcher} --daemon"
        return 0
    fi
    if ! cat > "${unit}" << UNIT
[Unit]
Description=Furokuya daemon (backend of the Steam Deck Quick Access plugin)

[Service]
Type=simple
Environment=FUROKUYA_SERVICE=1
ExecStart=$(unit_command "${launcher}") --daemon
Restart=on-failure
RestartSec=10
KillMode=mixed
TimeoutStopSec=14490

[Install]
WantedBy=default.target
UNIT
    then
        echo "⚠️  Could not write ${unit}; start the daemon by hand with: ${launcher} --daemon"
        return 0
    fi
    if ! command -v systemctl >/dev/null 2>&1; then
        echo "⚠️  systemctl not found; start the daemon by hand with: ${launcher} --daemon"
        return 0
    fi
    stop_hand_started_daemon "${launcher}"
    # --no-block: a reinstall does not wait for a running job of the old daemon.
    if systemctl --user daemon-reload \
        && systemctl --user enable "${FUROKUYA_SERVICE_NAME}" \
        && systemctl --user --no-block restart "${FUROKUYA_SERVICE_NAME}"; then
        DAEMON_WAS=""  # running again
        echo "✓ Furokuya daemon installed as the user service ${FUROKUYA_SERVICE_NAME}"
    else
        echo "⚠️  The user service could not be enabled now. Enable it later with:"
        echo "    systemctl --user enable --now ${FUROKUYA_SERVICE_NAME}"
    fi
    return 0
}
# --- end furokuya_user_service ---

# --- daemon_pause ---
# The daemon would load new modules beside old ones. It lets a running job finish
# before it stops, which can take as long as the job.
pause_daemon() {
    if [ -f "$(furokuya_service_unit_path)" ] && command -v systemctl >/dev/null 2>&1; then
        case "$(systemctl --user is-active "${FUROKUYA_SERVICE_NAME}" 2>/dev/null)" in
            active|activating|reloading|deactivating)
                DAEMON_WAS=unit
                echo "Stopping the Furokuya daemon (waits for a running patch job to finish)..."
                ;;
        esac
        systemctl --user stop "${FUROKUYA_SERVICE_NAME}" >/dev/null 2>&1 || true
    fi
    stop_own_daemons "${INSTALL_DIR}"
    if [ "${HAND_STARTED_DAEMON}" = true ] && [ -z "${DAEMON_WAS}" ]; then
        DAEMON_WAS=hand
    fi
}

# After a failure, and after an installation without a working user unit.
resume_daemon() {
    local was="${DAEMON_WAS}"
    DAEMON_WAS=""
    [ -n "${was}" ] || return 0
    echo "Starting the Furokuya daemon again."
    if [ "${was}" = unit ]; then
        systemctl --user --no-block start "${FUROKUYA_SERVICE_NAME}" >/dev/null 2>&1 \
            || echo "⚠️  That did not work. Start it with: systemctl --user start ${FUROKUYA_SERVICE_NAME}"
    elif [ -x "${LAUNCHER}" ]; then
        setsid "${LAUNCHER}" --daemon < /dev/null > /dev/null 2>&1 8>&- &
    fi
}

finish_or_undo() {
    [ -z "${STAGE}" ] || [ "${COMMITTED}" = true ] || rm -rf "${STAGE}"
    [ -z "${TMP_DIR}" ] || rm -rf "${TMP_DIR}"
    resume_daemon
}
# --- end daemon_pause ---

echo ""
echo "========================================================"
echo "  🎮 Furokuya Installer"
echo "========================================================"
echo "  Target: ${INSTALL_DIR}"
echo ""

# 0. Nothing is changed while a window is open: it would go on with old and new
#    modules side by side.
if [ -n "${UPDATE_WINDOW}" ]; then
    if another_window_is_open; then
        echo "❌ Error: Furokuya is open a second time. Close the other window first. Nothing was changed."
        exit 1
    fi
elif ! wait_for_furokuya_to_close "${INSTALL_DIR}"; then
    echo ""
    echo "Nothing was changed."
    exit 1
fi

mkdir -p "${INSTALL_DIR}"
if command -v flock >/dev/null 2>&1; then
    exec 8>> "${INSTALL_DIR}/.furokuya-install.lock"
    if ! flock -n 8; then
        echo "❌ Another Furokuya installation is running. Nothing was changed."
        exit 1
    fi
fi
# --- furokuya_needs ---
# Looked at before anything is downloaded, because pip would only say that it found no package.
GLIBC_NEEDED="2.34"     # of PySide6
SPACE_NEEDED_MB=700     # with everything that is there only while it installs
check_needs() {
    local glibc free
    glibc="$(getconf GNU_LIBC_VERSION 2>/dev/null)" || glibc=""
    glibc="${glibc#glibc }"
    if [ -n "${glibc}" ] && [ "$(printf '%s\n' "${GLIBC_NEEDED}" "${glibc}" | sort -V | head -n 1)" != "${GLIBC_NEEDED}" ]; then
        echo "❌ Error: This Linux is too old for Furokuya's window. It has glibc ${glibc}, and Furokuya needs ${GLIBC_NEEDED} or newer. Nothing was changed."
        return 1
    fi
    compgen -G "${INSTALL_DIR}/venv/lib/python3*/site-packages/PySide6" >/dev/null && return 0
    free="$(df -Pm "${INSTALL_DIR}" 2>/dev/null | awk 'NR == 2 { print $4 }')"
    if [[ "${free}" =~ ^[0-9]+$ ]] && [ "${free}" -lt "${SPACE_NEEDED_MB}" ]; then
        echo "❌ Error: Furokuya needs ${SPACE_NEEDED_MB} MB of free space in your home folder to install, and only ${free} MB are free. Nothing was changed."
        return 1
    fi
}
# --- end furokuya_needs ---
check_needs || exit 1
trap finish_or_undo EXIT  # also when it is interrupted
step "Downloading Furokuya ${RELEASE#v}"

# 1. Check Python and Tkinter availability. On SteamOS the bundled runtime is
#    always used, even when the system python3 has Tkinter.
BASE_PY=""
if [ -x "${INSTALL_DIR}/${PY_DIR}/bin/python3" ] && "${INSTALL_DIR}/${PY_DIR}/bin/python3" -c "import tkinter" &>/dev/null; then
    BASE_PY="${INSTALL_DIR}/${PY_DIR}/bin/python3"
    echo "✓ Found existing standalone Python runtime"
elif ! is_steamos && command -v python3 >/dev/null 2>&1 && python3 -c "import tkinter" &>/dev/null; then
    BASE_PY="python3"
    PYTHON_VERSION=$(python3 -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
    echo "✓ Found System Python ${PYTHON_VERSION} with Tkinter"
else
    echo "ℹ️  Using a user-space Python runtime (always on SteamOS). Downloading it..."
    PY_TAR="${INSTALL_DIR}/python_runtime.tar.gz"
    if ! fetch_checked "${PY_URL}" "${PY_TAR}" "${PY_SHA256}"; then
        echo "❌ Error: Failed to download standalone Python runtime. Please check your internet connection."
        exit 1
    fi
    PY_TMP="${INSTALL_DIR}/.python_tmp"
    rm -rf "${PY_TMP}"
    mkdir -p "${PY_TMP}"
    if ! tar -xzf "${PY_TAR}" -C "${PY_TMP}" || [ ! -x "${PY_TMP}/python/bin/python3" ]; then
        rm -rf "${PY_TMP}" "${PY_TAR}"
        echo "❌ Error: Failed to unpack the standalone Python runtime."
        exit 1
    fi
    rm -rf "${INSTALL_DIR:?}/${PY_DIR}"
    mv "${PY_TMP}/python" "${INSTALL_DIR}/${PY_DIR}"
    rm -rf "${PY_TMP}"
    rm -f "${PY_TAR}"
    BASE_PY="${INSTALL_DIR}/${PY_DIR}/bin/python3"
    echo "✓ Provisioned standalone Python runtime"
fi

# 2. Create Directory Structure
#    What an interrupted installation left goes, except a new version the launcher
#    is still to finish: this installation replaces that one below.
UNFINISHED="$(cat "${INSTALL_DIR}/.furokuya-update" 2>/dev/null || true)"
for leftover in "${INSTALL_DIR}"/.furokuya-stage.*; do
    [ -d "${leftover}" ] && [ "${leftover##*/}" != "${UNFINISHED}" ] || continue
    rm -rf "${leftover}"
done
mkdir -p "${INSTALL_DIR}/bin" "${BIN_DIR}" "${APPS_DIR}"
STAGE="$(mktemp -d "${INSTALL_DIR}/.furokuya-stage.XXXXXX")"
mkdir "${STAGE}/bin"

# 3. Find the source: the folder of this script, or a download. Read from a pipe
#    ("curl ... | bash") it has no folder, and what lies in the current one is not Furokuya's.
SCRIPT_DIR=""
if [ -n "${FUROKUYA_INSTALLER}" ] && [ -f "${FUROKUYA_INSTALLER}" ]; then
    SCRIPT_DIR="$(cd "$(dirname "${FUROKUYA_INSTALLER}")" && pwd)"
fi
if [ -n "${SCRIPT_DIR}" ] && [ -d "${SCRIPT_DIR}/furokuya" ] && [ -d "${SCRIPT_DIR}/assets" ]; then
    echo "📂 Installing from local source..."
    SOURCE="${SCRIPT_DIR}"
else
    if [ -n "${RELEASE}" ]; then
        echo "🌐 Downloading Furokuya ${RELEASE#v} from GitHub..."
    else
        echo "🌐 Downloading the latest Furokuya source (the newest commit on main) from GitHub..."
    fi
    TMP_DIR="$(mktemp -d)"
    if ! fetch_source_tree "${TMP_DIR}"; then
        exit 1
    fi
    SOURCE="${TMP_DIR}/${SOURCE_FOLDER}"
fi

# 4. Make the new version complete, beside the installed one
if ! copy_source "${SOURCE}"; then
    echo "❌ Error: Furokuya's files could not be copied. Nothing was changed."
    exit 1
fi
if ! provide_7zip; then
    echo "❌ Error: Furokuya needs 7-Zip and could not get it. Nothing was changed."
    exit 1
fi

# 5. Create Executable Launch Wrapper
write_launcher() {
local LAUNCHER="$1"
cat > "${LAUNCHER}" << EOF || return 1
#!/usr/bin/env bash
PY_URL="${PY_URL}"
PY_SHA256="${PY_SHA256}"
PY_DIR="${PY_DIR}"
EOF
cat >> "${LAUNCHER}" << 'EOF'
# --- furokuya_launcher ---
# Resolve the ~/.local/bin/furokuya symlink so SCRIPT_DIR is the install folder.
SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd -P)"
export PYTHONPATH="${SCRIPT_DIR}${PYTHONPATH:+:${PYTHONPATH}}"
# "python -m" and "python -c" import from the current folder first, so a file
# there named like one of Furokuya's modules would be run. Python starts in the
# install folder, and Furokuya goes back to the user's folder before it does anything.
export FUROKUYA_START_DIR="${PWD}"
cd "${SCRIPT_DIR}" || exit 1

# `furokuya --furokuya-prepare` (used by install.sh) runs from the folder beside the
# installed files that holds the new version. It builds the environment for that
# one next to the current environment, which stays as it is.
LOCK_FILE="${SCRIPT_DIR}/furokuya/requirements-lock.txt"
PREPARE=0
if [ "${1:-}" = "--furokuya-prepare" ]; then
    PREPARE=1
    SCRIPT_DIR="${SCRIPT_DIR%/*}"
fi

LOG_FILE="${SCRIPT_DIR}/furokuya.log"
VENV_DIR="${SCRIPT_DIR}/venv"
RUNTIME_PY="${SCRIPT_DIR}/${PY_DIR}/bin/python3"
UPDATE_MARKER="${SCRIPT_DIR}/.furokuya-update"
NOTICE_SCRIPT="${SCRIPT_DIR}/furokuya/launch_notice.py"
STAMP_NAME=".furokuya-stamp"
REPAIR_ERROR=""
REPAIR_HINT="Connect to the internet and start Furokuya again."
BASE_PY=""

# `furokuya --furokuya-setup` (used by install.sh) puts a new version in place and
# prepares the environment, and does not start Furokuya.
SETUP_ONLY=0
if [ "${1:-}" = "--furokuya-setup" ] || [ "${PREPARE}" = 1 ]; then
    SETUP_ONLY=1
    shift
fi

# What this start is: the window, the daemon, or a command that prints
# something. Python takes shortened options too.
MODE=window
[ "${SETUP_ONLY}" = 1 ] && MODE=print
for arg in "$@"; do
    case "${arg}" in
        -d|--de*|--t*) ;;
        --da*|--se*) MODE=daemon ;;
        *) MODE=print; break ;;
    esac
done

is_steamos() {
    local release="${FUROKUYA_OS_RELEASE:-/etc/os-release}"
    [ -r "${release}" ] || return 1
    grep -Eq '^ID="?steamos"?$|^VARIANT_ID="?steamdeck"?$' "${release}"
}

log_line() {
    printf '%s [launcher] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >> "${LOG_FILE}"
}

lock_digest() {
    local sum
    sum="$(sha256sum "${LOCK_FILE}" 2>/dev/null)" || return 1
    printf '%s' "${sum%% *}"
}

# The stamp names the real base Python of a venv and the lock it was built
# from. Checking it costs no Python start; a SteamOS update that removes the
# old system Python, or a new lock file, makes it stale.
stamp_text() {
    local venv="$1" base digest
    base="$(readlink -f "${venv}/bin/python3" 2>/dev/null)" || return 1
    [ -n "${base}" ] && [ -x "${base}" ] || return 1
    digest="$(lock_digest)" || return 1
    printf 'base=%s\nlock=%s\n' "${base}" "${digest}"
}

venv_is_current() {
    local venv="$1" want root
    [ -x "${venv}/bin/python3" ] || return 1
    [ -f "${venv}/${STAMP_NAME}" ] || return 1
    want="$(stamp_text "${venv}")" || return 1
    [ "$(cat "${venv}/${STAMP_NAME}")" = "${want}" ] || return 1
    root="$(readlink -f "${SCRIPT_DIR}")" || return 1
    case "${want}" in
        "base=${root}/${PY_DIR}/"*) return 0 ;;
        "base=${root}/python/"*|"base=${root}/python-"*) return 1 ;;  # an older runtime of Furokuya
    esac
    ! is_steamos
}

venv_imports() {
    "$1/bin/python3" -c "import tkinter, customtkinter, vdf, smbprotocol, PIL, requests, PySide6" >/dev/null 2>&1
}

fetch_runtime() {
    local PY_TAR="${SCRIPT_DIR}/python_runtime.tar.gz"
    local PY_TMP="${SCRIPT_DIR}/.python_tmp"
    echo "Downloading the Python runtime..."
    if curl -fL -o "${PY_TAR}" "${PY_URL}" \
        && echo "${PY_SHA256}  ${PY_TAR}" | sha256sum -c -; then
        # Extract beside the final place and move it in, so an interrupted
        # extract never leaves a half-written runtime behind.
        rm -rf "${PY_TMP}"
        mkdir -p "${PY_TMP}"
        if tar -xzf "${PY_TAR}" -C "${PY_TMP}" && [ -x "${PY_TMP}/python/bin/python3" ]; then
            rm -rf "${SCRIPT_DIR:?}/${PY_DIR}"
            mv "${PY_TMP}/python" "${SCRIPT_DIR}/${PY_DIR}"
            rm -rf "${PY_TMP}"
            rm -f "${PY_TAR}"
            [ -x "${RUNTIME_PY}" ]
            return
        fi
        rm -rf "${PY_TMP}"
    fi
    rm -f "${PY_TAR}"
    return 1
}

pick_base_python() {
    if is_steamos; then
        if [ ! -x "${RUNTIME_PY}" ] && ! fetch_runtime; then
            return 1
        fi
        BASE_PY="${RUNTIME_PY}"
        return 0
    fi
    if [ -x "${RUNTIME_PY}" ]; then
        BASE_PY="${RUNTIME_PY}"
        return 0
    fi
    if command -v python3 >/dev/null 2>&1 && python3 -c "import tkinter" >/dev/null 2>&1; then
        BASE_PY="$(command -v python3)"
        return 0
    fi
    fetch_runtime || return 1
    BASE_PY="${RUNTIME_PY}"
}

# Two repairs at once would delete each other's half-built files. The lock is a
# file held open as descriptor 9: programs started meanwhile share it, so it has
# to be let go before the app or an error window, which can stay open for hours.
lock_setup() {
    command -v flock >/dev/null 2>&1 || return 0
    { : 9>> "${SCRIPT_DIR}/.furokuya-setup.lock"; } 2>/dev/null || return 0
    exec 9>> "${SCRIPT_DIR}/.furokuya-setup.lock"
    flock -n 9 && return 0
    echo "Another Furokuya is preparing the Python environment. Waiting for it to finish..." >&2
    log_line "Waiting for another Furokuya that prepares the Python environment"
    flock 9
}

unlock_setup() {
    exec 9>&-
}

# The runtimes of older versions, once no environment uses them any more.
remove_old_runtimes() {
    local dir
    for dir in "${SCRIPT_DIR}"/python "${SCRIPT_DIR}"/python-*; do
        [ "${dir##*/}" = "${PY_DIR}" ] || rm -rf "${dir}"
    done
}

# Build the new venv next to the old one and swap only once it works, so a
# failed repair (offline, full disk) never leaves Furokuya without a venv.
make_venv() {
    local new="${VENV_DIR}.new"
    # Made by install.sh right before it put a new version in place. The stamp is
    # written last, so an unfinished one has none.
    if venv_is_current "${new}" && venv_imports "${new}"; then
        return 0
    fi
    rm -rf "${new}"
    if [ ! -f "${LOCK_FILE}" ]; then
        REPAIR_ERROR="the package list ${LOCK_FILE} is missing. Reinstall Furokuya"
        return 1
    fi
    if ! pick_base_python; then
        REPAIR_ERROR="the Python runtime could not be downloaded (no internet connection?)"
        return 1
    fi
    echo "Building the Python environment with ${BASE_PY}"
    if ! "${BASE_PY}" -m venv "${new}"; then
        rm -rf "${new}"
        REPAIR_ERROR="a Python environment could not be created with ${BASE_PY}"
        return 1
    fi
    if ! "${new}/bin/python3" -m pip install --disable-pip-version-check --no-input -r "${LOCK_FILE}"; then
        rm -rf "${new}"
        REPAIR_ERROR="Furokuya's Python packages could not be downloaded (no internet connection?)"
        return 1
    fi
    if ! venv_imports "${new}" || ! stamp_text "${new}" > "${new}/${STAMP_NAME}"; then
        rm -rf "${new}"
        REPAIR_ERROR="the new Python environment does not work"
        return 1
    fi
}

build_venv() {
    local new="${VENV_DIR}.new" old="${VENV_DIR}.old"
    make_venv || return 1
    rm -rf "${old}"
    if [ -e "${VENV_DIR}" ] && ! mv "${VENV_DIR}" "${old}"; then
        rm -rf "${new}"
        REPAIR_ERROR="the old Python environment could not be replaced"
        return 1
    fi
    if ! mv "${new}" "${VENV_DIR}" || ! venv_imports "${VENV_DIR}"; then
        rm -rf "${VENV_DIR}"
        [ -e "${old}" ] && mv "${old}" "${VENV_DIR}"
        rm -rf "${new}"
        REPAIR_ERROR="the new Python environment could not be moved into place"
        return 1
    fi
    rm -rf "${old}"
    remove_old_runtimes
    return 0
}

# Move one new file or folder over the installed one.
put_in_place() {
    local new="$1" place="$2" old="$2.furokuya-old"
    if [ ! -d "${new}" ]; then
        mv -fT "${new}" "${place}"
        return
    fi
    if [ -e "${place}" ] || [ -L "${place}" ]; then
        rm -rf "${old}"
        mv -T "${place}" "${old}" || return 1
    fi
    if ! mv -T "${new}" "${place}"; then
        [ -e "${old}" ] && mv -T "${old}" "${place}"
        return 1
    fi
    rm -rf "${old}"
}

# install.sh leaves a complete new version in a folder beside the installed files
# and its name in the marker. From then on that version is moved in, item by item,
# by this function alone: at the end of the installation, or at the next start when
# that was interrupted. What was moved already is not in the folder any more.
finish_update() {
    local name stage item
    [ -f "${UPDATE_MARKER}" ] || return 0
    name="$(cat "${UPDATE_MARKER}")"
    stage="${SCRIPT_DIR}/${name}"
    case "${name}" in
        */*) name="" ;;
        .furokuya-stage.?*) [ -d "${stage}" ] || name="" ;;
        *) name="" ;;
    esac
    if [ -n "${name}" ]; then
        log_line "Putting the new version of Furokuya in place"
        mkdir -p "${SCRIPT_DIR}/bin" || return 1
        for item in "${stage}"/* "${stage}"/bin/*; do
            [ -e "${item}" ] && [ "${item}" != "${stage}/bin" ] || continue
            put_in_place "${item}" "${SCRIPT_DIR}/${item#"${stage}/"}" || return 1
        done
        for item in furokuya assets scripts; do
            rm -rf "${SCRIPT_DIR}/${item}.furokuya-old"
        done
    fi
    rm -f "${UPDATE_MARKER}" || return 1
    [ -z "${name}" ] || rm -rf "${stage}"
}

# Game Mode has no terminal: show the error in a window, not only the log.
show_launch_error() {
    local msg="$1" py
    log_line "ERROR: ${msg}"
    printf 'Furokuya: %s\n' "${msg}" >&2
    # A script that runs a command must never wait for a window to be closed.
    [ "${MODE}" = window ] || return 0
    for py in "${RUNTIME_PY}" "$(command -v python3 2>/dev/null)"; do
        [ -n "${py}" ] && [ -x "${py}" ] && [ -f "${NOTICE_SCRIPT}" ] || continue
        if "${py}" -I "${NOTICE_SCRIPT}" "${msg}" "${LOG_FILE}"; then
            return 0
        fi
    done
    if command -v zenity >/dev/null 2>&1 && zenity --error --title="Furokuya" --text="${msg}"; then
        return 0
    fi
    if command -v kdialog >/dev/null 2>&1 && kdialog --title "Furokuya" --error "${msg}"; then
        return 0
    fi
    if command -v notify-send >/dev/null 2>&1; then
        notify-send "Furokuya" "${msg}"
    fi
    return 0
}
# --- end furokuya_launcher ---

# --- rotate_furokuya_log ---
# Keep one previous log once it passes 1 MiB. A file another Furokuya still writes to
# is copied and emptied: renamed, it would take that one's lines along for good.
log_in_use() {
    local open_file
    for open_file in /proc/[0-9]*/fd/*; do
        [ "${open_file}" -ef "$1" ] && return 0
    done 2>/dev/null
    return 1
}

rotate_furokuya_log() {
    local log="$1" size
    [ -f "${log}" ] || return 0
    size="$(stat -c%s "${log}")"
    [ "${size:-0}" -gt 1048576 ] || return 0
    if ! log_in_use "${log}"; then
        mv -f "${log}" "${log}.1"
    elif cp "${log}" "${log}.1.furokuya-partial" && mv -f "${log}.1.furokuya-partial" "${log}.1"; then
        : > "${log}"
    else
        rm -f "${log}.1.furokuya-partial"
    fi
}
# --- end rotate_furokuya_log ---

# --- furokuya_launcher_main ---
# True when standard output is the journal of systemd. Programs started from the
# desktop inherit JOURNAL_STREAM as well, so the variable alone says nothing.
stdout_is_the_journal() {
    local stream
    [ -n "${JOURNAL_STREAM:-}" ] || return 1
    exec 3>&1
    stream="$(stat -L -c '%d:%i' /proc/self/fd/3 2>/dev/null)"
    exec 3>&-
    [ "${stream}" = "${JOURNAL_STREAM}" ]
}

# Without a terminal nobody sees what the window (desktop entry, Steam shortcut)
# or a daemon prints, so it goes to furokuya.log; the window's footer names that file.
# The user unit's daemon has the journal. A command such as --list prints to
# wherever its caller wants it.
rotate_furokuya_log "${LOG_FILE}"
if [ ! -t 1 ] && { [ "${MODE}" = window ] || { [ "${MODE}" = daemon ] && ! stdout_is_the_journal; }; }; then
    exec >> "${LOG_FILE}" 2>&1
fi

# Sets VENV_PYTHON to a Python that can run Furokuya. Returns 1 with REPAIR_ERROR.
VENV_PYTHON=""
find_environment() {
    if [ ! -d "${VENV_DIR}" ] && [ -x "${SCRIPT_DIR}/.venv/bin/python3" ]; then
        # Source checkout with a developer-managed .venv.
        VENV_PYTHON="${SCRIPT_DIR}/.venv/bin/python3"
    elif venv_is_current "${VENV_DIR}"; then
        VENV_PYTHON="${VENV_DIR}/bin/python3"
    else
        return 1
    fi
}

ready_environment() {
    if [ "${SETUP_ONLY}" = 0 ] && [ ! -f "${UPDATE_MARKER}" ] && find_environment; then
        return 0
    fi
    lock_setup
    if [ "${PREPARE}" = 1 ]; then
        if { venv_is_current "${VENV_DIR}" && venv_imports "${VENV_DIR}"; } || make_venv >> "${LOG_FILE}" 2>&1; then
            VENV_PYTHON=prepared
        fi
        unlock_setup
        [ -n "${VENV_PYTHON}" ]
        return
    fi
    if ! finish_update 2>> "${LOG_FILE}"; then
        REPAIR_ERROR="the new version could not be put in place completely (see ${LOG_FILE})"
        REPAIR_HINT="Run the Furokuya installer again."
        unlock_setup
        return 1
    fi
    # The one that had the lock may have done it. An installation that prepared a
    # new environment did so because the one in use is stale or damaged.
    if { [ "${SETUP_ONLY}" = 1 ] && venv_is_current "${VENV_DIR}.new"; } || ! find_environment; then
        echo "Preparing Furokuya's Python environment (details in ${LOG_FILE})..." >&2
        log_line "Python environment missing or out of date; rebuilding"
        if build_venv >> "${LOG_FILE}" 2>&1; then
            log_line "Python environment ready"
            VENV_PYTHON="${VENV_DIR}/bin/python3"
        elif [ "${SETUP_ONLY}" = 0 ] && [ -x "${VENV_DIR}/bin/python3" ] && venv_imports "${VENV_DIR}"; then
            log_line "Repair failed (${REPAIR_ERROR}); starting with the existing environment"
            VENV_PYTHON="${VENV_DIR}/bin/python3"
        fi
    fi
    unlock_setup
    [ -n "${VENV_PYTHON}" ]
}

# systemd starts the daemon again 10 seconds after a failure. That is right for a
# daemon that waits for an older one to finish its job (exit code 10), but a
# repair that fails offline would run all day. So under the user unit the launcher
# itself waits, longer each time, and goes on as soon as the environment is ready.
wait_for_environment() {
    local waited=0
    while [ "${waited}" -lt "$1" ]; do
        sleep "${RETRY_STEP}"
        waited=$((waited + RETRY_STEP))
        find_environment && return 0
    done
    return 1
}

RETRY_STEP="${FUROKUYA_RETRY_STEP:-10}"  # a test hook
retry_after="${RETRY_STEP}"
until ready_environment; do
    if [ "${SETUP_ONLY}" = 1 ]; then
        show_launch_error "${REPAIR_ERROR}"
    else
        show_launch_error "Furokuya could not start because ${REPAIR_ERROR}. ${REPAIR_HINT}"
    fi
    if [ "${MODE}" != daemon ] || [ "${FUROKUYA_SERVICE:-}" != 1 ]; then
        exit 1
    fi
    log_line "The daemon tries again in ${retry_after} seconds"
    wait_for_environment "${retry_after}" && break
    retry_after=$((retry_after * 2))
    [ "${retry_after}" -le $((RETRY_STEP * 60)) ] || retry_after=$((RETRY_STEP * 60))
    rotate_furokuya_log "${LOG_FILE}"
done

if [ "${SETUP_ONLY}" = 1 ]; then
    exit 0
fi
exec "${VENV_PYTHON}" -m furokuya "$@"
# --- end furokuya_launcher_main ---
EOF
chmod 755 "${LAUNCHER}" || return 1
}
if ! write_launcher "${STAGE}/bin/furokuya"; then
    echo "❌ Error: The launcher could not be written. Nothing was changed."
    exit 1
fi

# The virtual environment is built by the launcher from the pinned
# furokuya/requirements-lock.txt, so install and repair share one code path.
echo "📦 Setting up the isolated Python environment (pinned packages, about 100 MB the first time)..."
step "Preparing the new version"
if ! "${STAGE}/bin/furokuya" --furokuya-prepare; then
    echo "❌ Error: The Python environment could not be set up. Nothing was changed. See ${INSTALL_DIR}/furokuya.log"
    exit 1
fi

# 5b. Put the new version in place
# --- furokuya_commit ---
commit_update() {
    local marker="${INSTALL_DIR}/.furokuya-update"
    sync -f "${STAGE}" 2>/dev/null || sync || true  # a power cut must not leave empty files behind the marker
    printf '%s\n' "${STAGE##*/}" > "${marker}.furokuya-partial" || return 1
    mv -fT "${marker}.furokuya-partial" "${marker}" || return 1
    COMMITTED=true
    # Written beside and renamed: bash reads a running launcher from its file.
    # From here on the launcher finishes the update, now or at the next start.
    cp "${STAGE}/bin/furokuya" "${LAUNCHER}.furokuya-partial" || return 1
    mv -fT "${LAUNCHER}.furokuya-partial" "${LAUNCHER}" || return 1
}
# --- end furokuya_commit ---
# --- furokuya_move ---
# Furokuya was called VNPM before. $1 is --check (can it be moved now?) or --move.
move_from_vnpm() {
    local python="$2" tree="$3" old found=false
    for old in "${HOME}/.local/share/vnpm" "${HOME}/.config/vnpatchmanager" "${HOME}/.cache/vnpatchmanager" \
        "${XDG_CONFIG_HOME:-${HOME}/.config}/systemd/user/vnpm.service"; do
        if [ -e "${old}" ] || [ -L "${old}" ]; then
            found=true
        fi
    done
    [ "${found}" = true ] || return 0
    (cd / && PYTHONPATH="${tree}" "${python}" "${tree}/scripts/move_from_vnpm.py" "$1")
}
# --- end furokuya_move ---
PREPARED="${INSTALL_DIR}/venv.new"  # made above, unless the environment in use is up to date
[ -x "${PREPARED}/bin/python3" ] || PREPARED="${INSTALL_DIR}/venv"
# The window needs a few libraries of the system. Where one is missing, the version that works stays.
QT_PROBLEM="$(cd / && PYTHONPATH="${STAGE}${PYTHONPATH:+:${PYTHONPATH}}" "${PREPARED}/bin/python3" -c \
    'from furokuya.qt.display import qt_problem; print(qt_problem() or "")' 2>> "${INSTALL_DIR}/furokuya.log")" \
    || QT_PROBLEM="Furokuya's window could not be checked. See ${INSTALL_DIR}/furokuya.log."
if [ -n "${QT_PROBLEM}" ]; then
    echo "❌ Error: ${QT_PROBLEM} Nothing was changed."
    exit 1
fi
if ! move_from_vnpm --check "${PREPARED}/bin/python3" "${STAGE}"; then
    echo ""
    echo "This installation moves VNPM to its new name, Furokuya. Nothing was changed yet. Run the installer again after that."
    exit 1
fi
step "Waiting until nothing else uses Furokuya"
pause_daemon
# Stopping the daemon can take long enough for a window to be opened.
if [ -n "${UPDATE_WINDOW}" ]; then
    let_the_window_close || exit 1
elif ! wait_for_furokuya_to_close "${INSTALL_DIR}"; then
    echo ""
    echo "Nothing was changed."
    exit 1
fi
if ! commit_update || ! "${LAUNCHER}" --furokuya-setup; then
    echo "❌ Error: The new version could not be put in place. See ${INSTALL_DIR}/furokuya.log, then run the installer again."
    exit 1
fi

if ! move_from_vnpm --move "${INSTALL_DIR}/venv/bin/python3" "${INSTALL_DIR}"; then
    echo "❌ Error: The move from VNPM is not finished. Nothing was lost. Run the installer again to finish it."
    exit 1
fi

problem() {
    echo "⚠️  $1"
    PROBLEMS+=("$1")
}

# Runs the installed Python with Furokuya's modules, away from the user's folder:
# Python imports from the current folder first.
run_installed() {
    (cd / && PYTHONPATH="${INSTALL_DIR}" "${INSTALL_DIR}/venv/bin/python3" "$@")
}

# Symlink into ~/.local/bin/furokuya for CLI access, unless that name is taken by
# something that does not start this install.
# --- link_starts_launcher ---
# True when the link starts this install's launcher, also after that is gone.
link_starts_launcher() {
    local link="$1" launcher="$2" target
    [ -L "${link}" ] || return 1
    [ "$(readlink "${link}")" = "${launcher}" ] && return 0
    target="$(readlink -f "${link}")" || return 1
    [ -n "${target}" ] && [ "${target}" = "$(readlink -f "${launcher}")" ]
}
# --- end link_starts_launcher ---
# --- furokuya_cli_link ---
CLI_COMMAND="${BIN_DIR}/furokuya"
if [ -e "${CLI_COMMAND}" ] || [ -L "${CLI_COMMAND}" ]; then
    if ! link_starts_launcher "${CLI_COMMAND}" "${LAUNCHER}"; then
        echo "ℹ️  ${CLI_COMMAND} belongs to something else, so it was left alone. Start Furokuya with ${LAUNCHER}"
        CLI_COMMAND="${LAUNCHER}"
    fi
fi
if [ "${CLI_COMMAND}" != "${LAUNCHER}" ]; then
    ln -sfn "${LAUNCHER}" "${CLI_COMMAND}" || problem "The command ${CLI_COMMAND} could not be created."
fi
# --- end furokuya_cli_link ---

# 6. Create Desktop Shortcuts (.desktop)
# --- furokuya_desktop_entry ---
# A program path for Exec=. By the desktop entry rules one with anything special
# is put in double quotes with \ before " ` $ and \, a % is doubled, and then each \
# is doubled once more, as in every value of the file.
desktop_exec() {
    local path="$1" quote
    if [[ "${path}" =~ ^[A-Za-z0-9/._+:,@-]+$ ]]; then
        printf '%s' "${path}"
        return
    fi
    for quote in '\' '"' '`' '$'; do
        path="${path//"${quote}"/"\\${quote}"}"
    done
    path="${path//%/%%}"
    printf '"%s"' "${path//'\'/'\\'}"
}

write_desktop_entry() {
    local file="$1" icon
    icon="${INSTALL_DIR}/assets/app_icon.png"
    icon="${icon//'\'/'\\'}"
    cat << EOF > "${file}.furokuya-partial" || return 1
[Desktop Entry]
Name=Furokuya
GenericName=Visual Novel Patch Manager
Comment=Automated visual novel patch manager for Linux and Steam Deck
Exec=$(desktop_exec "${LAUNCHER}")
Icon=${icon}
Terminal=false
Type=Application
Categories=Game;Utility;
Keywords=visual;novel;patch;steam;vndb;
StartupWMClass=Furokuya
EOF
    chmod 755 "${file}.furokuya-partial" && mv -fT "${file}.furokuya-partial" "${file}"
}
# --- end furokuya_desktop_entry ---
write_desktop_entry "${APPS_DIR}/furokuya.desktop" || problem "The application menu entry could not be written."
if [ -d "${DESKTOP_DIR}" ]; then
    write_desktop_entry "${DESKTOP_DIR}/furokuya.desktop" || problem "The desktop icon could not be written."
fi

# 6b. Background daemon for the Quick Access plugin (systemd user unit).
echo "🔧 Installing the Furokuya daemon as a user service..."
install_furokuya_service "${LAUNCHER}"

# 6c. Steam starts games through the LunaTranslator wrapper, if there is one.
if [ -f "${INSTALL_DIR}/bin/luna-launch" ]; then
    run_installed -c 'import sys; from pathlib import Path; from furokuya.luna import refresh_wrapper; refresh_wrapper(Path(sys.argv[1]))' \
        "${INSTALL_DIR}" || problem "The LunaTranslator wrapper could not be brought up to date."
fi
if [ -f "${INSTALL_DIR}/bin/furokuya-launch" ]; then
    run_installed -c 'import sys; from pathlib import Path; from furokuya.game_starter import ensure; ensure(Path(sys.argv[1]))' \
        "${INSTALL_DIR}" || problem "Furokuya's starter for games could not be brought up to date."
fi

# 7. Add to Steam Game Mode with Custom Artwork. add_to_steam.py skips this
#    step while Steam runs (Steam would undo it on exit) and prints how to
#    rerun it once Steam is closed.
echo "🎮 Registering Furokuya into Steam Game Mode..."
run_installed "${INSTALL_DIR}/scripts/add_to_steam.py" "${LAUNCHER}" "${INSTALL_DIR}/assets" \
    || problem "Furokuya could not be added to Steam."

# 8. Result
echo ""
if [ "${#PROBLEMS[@]}" -gt 0 ]; then
    echo "⚠️  Furokuya was installed, but not everything worked:"
    printf '  • %s\n' "${PROBLEMS[@]}"
    echo "Fix these and run the installer again. Start Furokuya with: ${CLI_COMMAND}"
    echo ""
    return 1
fi
echo "========================================================"
echo "  ✨ Installation Complete!"
echo "========================================================"
echo "  • Launch in Steam Game Mode under 'Non-Steam' games"
echo "  • Launch from Desktop icon or Application Menu"
echo "  • Command line: ${CLI_COMMAND}"
echo "  • Plugin daemon: systemctl --user status furokuya.service"
echo "========================================================"
echo ""
}

{ FUROKUYA_INSTALLER="${BASH_SOURCE[0]:-}" furokuya_install "$@"; exit $?; }
