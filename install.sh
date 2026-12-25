#!/usr/bin/env bash
set -e

# ==============================================================================
#  🎮 Visual Novel Patch Manager (VNPM) - Steam Deck & Linux Installer
# ==============================================================================
#  Installs completely into user-space (~/.local/share/vnpm)
#  100% persistent across SteamOS system updates (No sudo or read-only bypass required)
# ==============================================================================

# Everything runs from one function called on the last line, so a download that
# is cut off part-way does nothing. The body is not indented: it holds files
# written word for word.
vnpm_install() {

INSTALL_DIR="${HOME}/.local/share/vnpm"
BIN_DIR="${HOME}/.local/bin"
APPS_DIR="${HOME}/.local/share/applications"
DESKTOP_DIR="${HOME}/Desktop"

# 7-Zip 26.04 standalone console build. `l -ba -slt` lists members and
# `x -y -oDIR` extracts. The archive's 7zz is installed under the name 7z.
SEVEN_ZIP_VERSION="26.04"
SEVEN_ZIP_URL="https://github.com/ip7z/7zip/releases/download/${SEVEN_ZIP_VERSION}/7z2604-linux-x64.tar.xz"
SEVEN_ZIP_SHA256="fc0327ba27e89bd086cf426dff17d77de582953cdbbc10a6576540a06853ffcd"

# python-build-standalone release 20240415, install_only, from that release's SHA256SUMS.
PY_URL="https://github.com/astral-sh/python-build-standalone/releases/download/20240415/cpython-3.11.9+20240415-x86_64-unknown-linux-gnu-install_only.tar.gz"
PY_SHA256="78b1c16a9fd032997ba92a60f46a64f795cd18ff335659dfdf6096df277b24d5"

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
fetch_source_tree() {
    local dest_dir="$1"
    local api="https://api.github.com/repos/xjmac/Visual-Novel-Patch-Manager/commits/main"
    local sha tar_file
    if ! sha=$(curl -fsSL \
        -H "Accept: application/vnd.github+json" \
        -H "User-Agent: vnpm-install" \
        "${api}" | "${BASE_PY}" -c 'import json,sys; print(json.load(sys.stdin)["sha"])'); then
        echo "❌ Error: Could not resolve the VNPM source commit."
        return 1
    fi
    if ! [[ "${sha}" =~ ^[0-9a-f]{40}$ ]]; then
        echo "❌ Error: Could not resolve the VNPM source commit."
        return 1
    fi
    tar_file="${dest_dir}/vnpm-source.tar.gz"
    if ! curl -fL -o "${tar_file}" "https://github.com/xjmac/Visual-Novel-Patch-Manager/archive/${sha}.tar.gz"; then
        rm -f "${tar_file}"
        echo "❌ Error: Failed to download VNPM source."
        return 1
    fi
    # --- verify_source_archive ---
    if ! "${BASE_PY}" - "${tar_file}" "${sha}" << 'VERIFY_SOURCE'
import sys
import tarfile
path, sha = sys.argv[1], sys.argv[2]
prefix = "Visual-Novel-Patch-Manager-" + sha
with tarfile.open(path, "r:gz") as archive:
    next(iter(archive))
    comment = archive.pax_headers.get("comment", "")
    names = archive.getnames()
if comment != sha:
    raise SystemExit(1)
if not names or not all(name == prefix or name.startswith(prefix + "/") for name in names):
    raise SystemExit(1)
VERIFY_SOURCE
    then
        rm -f "${tar_file}"
        echo "❌ Error: VNPM source archive failed the commit check."
        return 1
    fi
    # --- end verify_source_archive ---
    tar -xzf "${tar_file}" -C "${dest_dir}"
    rm -f "${tar_file}"
}
# --- end fetch_source_tree ---

# --- is_steamos ---
# SteamOS replaces /usr on every update, so a venv built on the system Python
# breaks after an update. On SteamOS VNPM always uses its own runtime.
is_steamos() {
    local release="${VNPM_OS_RELEASE:-/etc/os-release}"
    [ -r "${release}" ] || return 1
    grep -Eq '^ID="?steamos"?$|^VARIANT_ID="?steamdeck"?$' "${release}"
}
# --- end is_steamos ---

copy_innoextract() {
    local src="$1"
    if [ ! -f "${src}/innoextract" ] || [ ! -f "${src}/LICENSE" ] || [ ! -f "${src}/version" ]; then
        echo "❌ Error: innoextract is not included in this VNPM source (${src})."
        return 1
    fi
    cp "${src}/innoextract" "${INSTALL_DIR}/bin/innoextract"
    cp "${src}/LICENSE" "${INSTALL_DIR}/bin/innoextract.LICENSE"
    cp "${src}/version" "${INSTALL_DIR}/bin/innoextract.version"
    if [ -d "${src}/license" ]; then
        mkdir -p "${INSTALL_DIR}/bin/innoextract-licenses"
        cp -a "${src}/license/." "${INSTALL_DIR}/bin/innoextract-licenses/"
    fi
    chmod 755 "${INSTALL_DIR}/bin/innoextract"
}

install_7zip() {
    local tmp sha_file
    tmp=$(mktemp -d)
    sha_file="${tmp}/7z.tar.xz"
    if ! curl -fL -o "${sha_file}" "${SEVEN_ZIP_URL}"; then
        echo "❌ Error: Failed to download 7-Zip ${SEVEN_ZIP_VERSION}."
        rm -rf "${tmp}"
        return 1
    fi
    if ! echo "${SEVEN_ZIP_SHA256}  ${sha_file}" | sha256sum -c -; then
        echo "❌ Error: 7-Zip download failed the checksum check."
        rm -rf "${tmp}"
        return 1
    fi
    tar -xJf "${sha_file}" -C "${tmp}"
    if [ ! -f "${tmp}/7zz" ] || [ ! -f "${tmp}/License.txt" ]; then
        echo "❌ Error: 7-Zip archive did not contain 7zz and License.txt."
        rm -rf "${tmp}"
        return 1
    fi
    cp "${tmp}/7zz" "${INSTALL_DIR}/bin/7z"
    cp "${tmp}/License.txt" "${INSTALL_DIR}/bin/7z.LICENSE"
    printf '%s\n' "${SEVEN_ZIP_VERSION}" > "${INSTALL_DIR}/bin/7z.version"
    chmod 755 "${INSTALL_DIR}/bin/7z"
    rm -rf "${tmp}"
}

echo ""
echo "========================================================"
echo "  🎮 Visual Novel Patch Manager (VNPM) Installer"
echo "========================================================"
echo "  Target: ${INSTALL_DIR}"
echo ""

# 1. Check Python and Tkinter availability. On SteamOS the bundled runtime is
#    always used, even when the system python3 has Tkinter.
BASE_PY=""
if [ -x "${INSTALL_DIR}/python/bin/python3" ] && "${INSTALL_DIR}/python/bin/python3" -c "import tkinter" &>/dev/null; then
    BASE_PY="${INSTALL_DIR}/python/bin/python3"
    echo "✓ Found existing standalone Python runtime"
elif ! is_steamos && command -v python3 >/dev/null 2>&1 && python3 -c "import tkinter" &>/dev/null; then
    BASE_PY="python3"
    PYTHON_VERSION=$(python3 -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
    echo "✓ Found System Python ${PYTHON_VERSION} with Tkinter"
else
    echo "ℹ️  Using a user-space Python runtime (always on SteamOS). Downloading it..."
    mkdir -p "${INSTALL_DIR}"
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
    rm -rf "${INSTALL_DIR}/python"
    mv "${PY_TMP}/python" "${INSTALL_DIR}/python"
    rm -rf "${PY_TMP}"
    rm -f "${PY_TAR}"
    BASE_PY="${INSTALL_DIR}/python/bin/python3"
    echo "✓ Provisioned standalone Python runtime"
fi

# 2. Create Directory Structure
mkdir -p "${INSTALL_DIR}/bin" "${BIN_DIR}" "${APPS_DIR}"

# 3. The virtual environment is built by the launcher (step 5) from the
#    pinned vnpatchmanager/requirements-lock.txt, so install and repair share
#    one code path.

# 4. Populate App Files
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)"
if [ -d "${SCRIPT_DIR}/vnpatchmanager" ] && [ -d "${SCRIPT_DIR}/assets" ]; then
    echo "📂 Installing from local source..."
    cp -r "${SCRIPT_DIR}/vnpatchmanager" "${INSTALL_DIR}/"
    cp -r "${SCRIPT_DIR}/assets" "${INSTALL_DIR}/"
    [ -f "${SCRIPT_DIR}/vnpatchmanager.py" ] && cp "${SCRIPT_DIR}/vnpatchmanager.py" "${INSTALL_DIR}/"
    [ -f "${SCRIPT_DIR}/vndb_steam_database.json" ] && cp "${SCRIPT_DIR}/vndb_steam_database.json" "${INSTALL_DIR}/"
    mkdir -p "${INSTALL_DIR}/scripts"
    if [ -d "${SCRIPT_DIR}/scripts" ]; then
        cp -r "${SCRIPT_DIR}/scripts/"* "${INSTALL_DIR}/scripts/"
    fi
    if ! copy_innoextract "${SCRIPT_DIR}/tools/innoextract"; then
        exit 1
    fi
else
    echo "🌐 Downloading latest VNPM release from GitHub..."
    TMP_DIR=$(mktemp -d)
    if ! fetch_source_tree "${TMP_DIR}"; then
        rm -rf "${TMP_DIR}"
        exit 1
    fi
    SRC_EXTRACT=$(find "${TMP_DIR}" -maxdepth 1 -type d -name "Visual-Novel-Patch-Manager*" | head -n 1)
    if [ -z "${SRC_EXTRACT}" ]; then
        echo "❌ Error: Failed to download and extract VNPM archive."
        rm -rf "${TMP_DIR}"
        exit 1
    fi
    cp -r "${SRC_EXTRACT}/vnpatchmanager" "${INSTALL_DIR}/"
    cp -r "${SRC_EXTRACT}/assets" "${INSTALL_DIR}/"
    [ -f "${SRC_EXTRACT}/vnpatchmanager.py" ] && cp "${SRC_EXTRACT}/vnpatchmanager.py" "${INSTALL_DIR}/"
    [ -f "${SRC_EXTRACT}/vndb_steam_database.json" ] && cp "${SRC_EXTRACT}/vndb_steam_database.json" "${INSTALL_DIR}/"
    mkdir -p "${INSTALL_DIR}/scripts"
    if [ -d "${SRC_EXTRACT}/scripts" ]; then
        cp -r "${SRC_EXTRACT}/scripts/"* "${INSTALL_DIR}/scripts/"
    fi
    if ! copy_innoextract "${SRC_EXTRACT}/tools/innoextract"; then
        rm -rf "${TMP_DIR}"
        exit 1
    fi
    rm -rf "${TMP_DIR}"
fi

# 5. Create Executable Launch Wrapper
LAUNCHER="${INSTALL_DIR}/bin/vnpm"
cat > "${LAUNCHER}" << EOF
#!/usr/bin/env bash
PY_URL="${PY_URL}"
PY_SHA256="${PY_SHA256}"
EOF
cat >> "${LAUNCHER}" << 'EOF'
# --- vnpm_launcher ---
# Resolve the ~/.local/bin/vnpm symlink so SCRIPT_DIR is the install folder.
SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd -P)"
export PYTHONPATH="${SCRIPT_DIR}${PYTHONPATH:+:${PYTHONPATH}}"
cd "${SCRIPT_DIR}" || exit 1

LOG_FILE="${SCRIPT_DIR}/vnpm.log"
VENV_DIR="${SCRIPT_DIR}/venv"
RUNTIME_PY="${SCRIPT_DIR}/python/bin/python3"
LOCK_FILE="${SCRIPT_DIR}/vnpatchmanager/requirements-lock.txt"
NOTICE_SCRIPT="${SCRIPT_DIR}/vnpatchmanager/launch_notice.py"
STAMP_NAME=".vnpm-stamp"
REPAIR_ERROR=""
BASE_PY=""

# `vnpm --vnpm-setup` (used by install.sh) only prepares the environment.
SETUP_ONLY=0
if [ "${1:-}" = "--vnpm-setup" ]; then
    SETUP_ONLY=1
    shift
fi

is_steamos() {
    local release="${VNPM_OS_RELEASE:-/etc/os-release}"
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
    local venv="$1" want runtime_dir
    [ -x "${venv}/bin/python3" ] || return 1
    [ -f "${venv}/${STAMP_NAME}" ] || return 1
    want="$(stamp_text "${venv}")" || return 1
    [ "$(cat "${venv}/${STAMP_NAME}")" = "${want}" ] || return 1
    if is_steamos; then
        runtime_dir="$(readlink -f "${SCRIPT_DIR}/python")" || return 1
        case "${want}" in
            "base=${runtime_dir}/"*) ;;
            *) return 1 ;;
        esac
    fi
    return 0
}

venv_imports() {
    "$1/bin/python3" -c "import tkinter, customtkinter, vdf, smbprotocol, PIL, requests" >/dev/null 2>&1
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
            rm -rf "${SCRIPT_DIR}/python"
            mv "${PY_TMP}/python" "${SCRIPT_DIR}/python"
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

# Build the new venv next to the old one and swap only once it works, so a
# failed repair (offline, full disk) never leaves VNPM without a venv.
build_venv() {
    local new="${VENV_DIR}.new" old="${VENV_DIR}.old"
    rm -rf "${new}"
    if [ ! -f "${LOCK_FILE}" ]; then
        REPAIR_ERROR="the package list ${LOCK_FILE} is missing. Reinstall VNPM"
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
        REPAIR_ERROR="VNPM's Python packages could not be downloaded (no internet connection?)"
        return 1
    fi
    if ! venv_imports "${new}" || ! stamp_text "${new}" > "${new}/${STAMP_NAME}"; then
        rm -rf "${new}"
        REPAIR_ERROR="the new Python environment does not work"
        return 1
    fi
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
    return 0
}

# Game Mode has no terminal: show the error in a window, not only the log.
show_launch_error() {
    local msg="$1" py
    log_line "ERROR: ${msg}"
    printf 'VNPM: %s\n' "${msg}" >&2
    [ "${SETUP_ONLY}" = 1 ] && return 0
    for py in "${RUNTIME_PY}" "$(command -v python3 2>/dev/null)"; do
        [ -n "${py}" ] && [ -x "${py}" ] && [ -f "${NOTICE_SCRIPT}" ] || continue
        if "${py}" -I "${NOTICE_SCRIPT}" "${msg}" "${LOG_FILE}"; then
            return 0
        fi
    done
    if command -v zenity >/dev/null 2>&1 && zenity --error --title="VN Patch Manager" --text="${msg}"; then
        return 0
    fi
    if command -v kdialog >/dev/null 2>&1 && kdialog --title "VN Patch Manager" --error "${msg}"; then
        return 0
    fi
    if command -v notify-send >/dev/null 2>&1; then
        notify-send "VN Patch Manager" "${msg}"
    fi
    return 0
}
# --- end vnpm_launcher ---

# --- rotate_vnpm_log ---
# A desktop launch has no terminal. Keep one previous log once it passes 1 MiB.
rotate_vnpm_log() {
    local log="$1"
    if [ -f "${log}" ]; then
        local size
        size="$(stat -c%s "${log}")"
        if [ "${size}" -gt 1048576 ]; then
            mv -f "${log}" "${log}.1"
        fi
    fi
}
# --- end rotate_vnpm_log ---

# --- vnpm_launcher_main ---
# Without a terminal (desktop entry, Steam shortcut) everything, including a
# repair, goes to vnpm.log.
if [ ! -t 1 ]; then
    rotate_vnpm_log "${LOG_FILE}"
    exec >> "${LOG_FILE}" 2>&1
fi

VENV_PYTHON=""
if [ ! -d "${VENV_DIR}" ] && [ -x "${SCRIPT_DIR}/.venv/bin/python3" ]; then
    # Source checkout with a developer-managed .venv.
    VENV_PYTHON="${SCRIPT_DIR}/.venv/bin/python3"
elif venv_is_current "${VENV_DIR}"; then
    VENV_PYTHON="${VENV_DIR}/bin/python3"
else
    echo "Preparing VNPM's Python environment (details in ${LOG_FILE})..."
    log_line "Python environment missing or out of date; rebuilding"
    if build_venv >> "${LOG_FILE}" 2>&1; then
        log_line "Python environment ready"
        VENV_PYTHON="${VENV_DIR}/bin/python3"
    elif [ "${SETUP_ONLY}" = 0 ] && [ -x "${VENV_DIR}/bin/python3" ] && venv_imports "${VENV_DIR}"; then
        log_line "Repair failed (${REPAIR_ERROR}); starting with the existing environment"
        VENV_PYTHON="${VENV_DIR}/bin/python3"
    else
        show_launch_error "VNPM could not start because ${REPAIR_ERROR}. Connect to the internet and start VNPM again."
        exit 1
    fi
fi

if [ "${SETUP_ONLY}" = 1 ]; then
    exit 0
fi
exec "${VENV_PYTHON}" -m vnpatchmanager "$@"
# --- end vnpm_launcher_main ---
EOF
chmod +x "${LAUNCHER}"
echo "📦 Setting up the isolated Python environment (pinned packages)..."
if ! "${LAUNCHER}" --vnpm-setup; then
    echo "❌ Error: The Python environment could not be set up. See ${INSTALL_DIR}/vnpm.log"
    exit 1
fi

# Symlink into ~/.local/bin/vnpm for CLI access, unless that name is taken by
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
# --- vnpm_cli_link ---
CLI_COMMAND="${BIN_DIR}/vnpm"
if [ -e "${CLI_COMMAND}" ] || [ -L "${CLI_COMMAND}" ]; then
    if ! link_starts_launcher "${CLI_COMMAND}" "${LAUNCHER}"; then
        echo "ℹ️  ${CLI_COMMAND} belongs to something else, so it was left alone. Start VNPM with ${LAUNCHER}"
        CLI_COMMAND="${LAUNCHER}"
    fi
fi
if [ "${CLI_COMMAND}" != "${LAUNCHER}" ]; then
    ln -sf "${LAUNCHER}" "${CLI_COMMAND}"
fi
# --- end vnpm_cli_link ---

# 6. Create Desktop Shortcuts (.desktop)
ICON_PATH="${INSTALL_DIR}/assets/app_icon.png"
DESKTOP_FILE="${APPS_DIR}/vnpm.desktop"

cat << EOF > "${DESKTOP_FILE}"
[Desktop Entry]
Name=VN Patch Manager
GenericName=Visual Novel Patch Manager
Comment=Automated Visual Novel patch manager for Linux and Steam Deck
Exec=${LAUNCHER}
Icon=${ICON_PATH}
Terminal=false
Type=Application
Categories=Game;Utility;
Keywords=visual;novel;patch;steam;vndb;
StartupWMClass=VNPatchManager
EOF
chmod +x "${DESKTOP_FILE}"

if [ -d "${DESKTOP_DIR}" ]; then
    cp "${DESKTOP_FILE}" "${DESKTOP_DIR}/vnpm.desktop"
    chmod +x "${DESKTOP_DIR}/vnpm.desktop"
fi

# 6b. Background daemon for the Quick Access plugin (systemd user unit).
# --- vnpm_user_service ---
# The Quick Access plugin talks to `vnpm --daemon` over its socket. A systemd
# *user* unit starts it with the session as the desktop user (the daemon
# refuses to run as root) and restarts it after a crash. On stop or SIGTERM the
# daemon first lets the running job finish, so TimeoutStopSec must cover the
# longest job limit (4 hours for apply_patch, restore_backup and
# restore_via_steam) plus the 30 second stop grace; it is 4 h 1.5 min here.
# KillMode=mixed sends SIGTERM to the daemon only, never to a patch installer
# it is waiting for.
VNPM_SERVICE_NAME="vnpm.service"
vnpm_service_unit_path() {
    printf '%s/systemd/user/%s\n' "${XDG_CONFIG_HOME:-${HOME}/.config}" "${VNPM_SERVICE_NAME}"
}

# Stop a VNPM daemon that was started by hand (not by the user unit) so that
# only the unit-managed daemon is left running. Only this user's own processes
# whose command line is the VNPM launcher (or `-m vnpatchmanager`) with
# --daemon are signalled, and never one that lives in the vnpm.service cgroup.
# SIGTERM only: the daemon lets a running job finish. VNPM_PROC_DIR is a test
# hook for a fake /proc.
stop_hand_started_daemon() {
    local launcher="$1" proc="${VNPM_PROC_DIR:-/proc}" dir pid i arg matched has_daemon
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
            if [ "${i}" -le 2 ] && { [ "${arg}" = "${launcher}" ] || [ "${arg##*/}" = "vnpm" ] \
                || [ "${arg}" = "vnpatchmanager" ]; }; then
                matched=1
            fi
        done
        [ "${matched}" = 1 ] && [ "${has_daemon}" = 1 ] || continue
        if [ -r "${dir}/cgroup" ] && [[ "$(< "${dir}/cgroup")" == *"${VNPM_SERVICE_NAME}"* ]]; then
            continue
        fi
        if kill -TERM "${pid}" 2>/dev/null; then
            stopped+=("${pid}")
        fi
    done
    [ "${#stopped[@]}" -gt 0 ] || return 0
    echo "• Stopped a VNPM daemon that was started by hand (pid ${stopped[*]}); the user service takes over."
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

install_vnpm_service() {
    local launcher="$1" unit
    unit="$(vnpm_service_unit_path)"
    if ! mkdir -p "$(dirname "${unit}")"; then
        echo "⚠️  Could not create $(dirname "${unit}"); start the daemon by hand with: ${launcher} --daemon"
        return 0
    fi
    if ! cat > "${unit}" << UNIT
[Unit]
Description=VN Patch Manager daemon (backend of the Steam Deck Quick Access plugin)

[Service]
Type=simple
ExecStart="${launcher}" --daemon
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
        && systemctl --user enable "${VNPM_SERVICE_NAME}" \
        && systemctl --user --no-block restart "${VNPM_SERVICE_NAME}"; then
        echo "✓ VNPM daemon installed as the user service ${VNPM_SERVICE_NAME}"
    else
        echo "⚠️  The user service could not be enabled now. Enable it later with:"
        echo "    systemctl --user enable --now ${VNPM_SERVICE_NAME}"
    fi
    return 0
}
# --- end vnpm_user_service ---
echo "🔧 Installing the VNPM daemon as a user service..."
install_vnpm_service "${LAUNCHER}"

# 7. Add to Steam Game Mode with Custom Artwork. add_to_steam.py skips this
#    step while Steam runs (Steam would undo it on exit) and prints how to
#    rerun it once Steam is closed.
echo "🎮 Registering VN Patch Manager into Steam Game Mode..."
if [ -f "${INSTALL_DIR}/scripts/add_to_steam.py" ]; then
    PYTHONPATH="${INSTALL_DIR}${PYTHONPATH:+:$PYTHONPATH}" \
        "${INSTALL_DIR}/venv/bin/python3" "${INSTALL_DIR}/scripts/add_to_steam.py" "${LAUNCHER}" "${INSTALL_DIR}/assets" || true
fi

# 8. Archive tools. 7z is downloaded; innoextract was copied from the source tree.
echo "📦 Installing 7-Zip ${SEVEN_ZIP_VERSION}..."
if ! install_7zip; then
    exit 1
fi
echo "✓ Archive tools installed in ${INSTALL_DIR}/bin"

# 9. Success Banner
echo ""
echo "========================================================"
echo "  ✨ Installation Complete!"
echo "========================================================"
echo "  • Launch in Steam Game Mode under 'Non-Steam' games"
echo "  • Launch from Desktop icon or Application Menu"
echo "  • Command line: ${CLI_COMMAND}"
echo "  • Plugin daemon: systemctl --user status vnpm.service"
echo "========================================================"
echo ""
}

{ vnpm_install "$@"; exit $?; }
