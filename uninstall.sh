#!/usr/bin/env bash
# ==============================================================================
#  🎮 Furokuya - Uninstaller
# ==============================================================================
# Everything runs from functions called on the last line, so a download that is
# cut off part-way does nothing.
#
# Order: nothing is deleted before Furokuya's own Steam shortcut is gone and the
# file LunaTranslator launch options may name is one that still starts the game.
# The daemon is stopped before that, and started again if nothing was deleted.
# A delete that fails does not stop the later steps; the script then ends with
# status 1 and says what is left.

# ------------------------------------------------------------------ Steam

# A Python that can really run the Steam helper: the one Furokuya installed, or
# another one with Furokuya's packages when a system update broke that.
find_helper_python() {
    local python site
    HELPER_PYTHON=""
    HELPER_PATH="${INSTALL_DIR}"
    [ -f "${STEAM_HELPER}" ] || return 0
    for site in "${INSTALL_DIR}"/venv/lib/python3*/site-packages; do
        [ -d "${site}" ] && HELPER_PATH="${HELPER_PATH}:${site}"
    done
    for python in "${INSTALL_DIR}/venv/bin/python3" "${INSTALL_DIR}"/python*/bin/python3 python3; do
        command -v "${python}" >/dev/null 2>&1 || continue
        HELPER_PYTHON="${python}"
        if run_helper -c "import vdf, furokuya.steam_guard, furokuya.shortcuts_vdf, furokuya.steam_launch_options" \
            >/dev/null 2>&1; then
            return 0
        fi
    done
    HELPER_PYTHON=""
}

run_helper() {
    (cd / && PYTHONPATH="${HELPER_PATH}" PYTHONDONTWRITEBYTECODE=1 "${HELPER_PYTHON}" "$@")
}

# STEAM_STATE is "running", "stopped" or "unknown". Only a clear answer counts.
read_steam_state() {
    local pid_file pid entry
    STEAM_STATE="unknown"
    if [ -n "${HELPER_PYTHON}" ]; then
        run_helper "${STEAM_HELPER}" --steam-running
        case "$?" in
            0) STEAM_STATE="running"; return 0 ;;
            1) STEAM_STATE="stopped"; return 0 ;;
        esac
    fi
    # Without the helper, look at the process Steam's own pid file names.
    pid_file="${HOME}/.steam/steam.pid"
    if [ -r "${pid_file}" ]; then
        pid="$(tr -cd '0-9' < "${pid_file}")"
        if [ -n "${pid}" ] && is_steam_process "${pid}"; then
            STEAM_STATE="running"
            return 0
        fi
    fi
    # The Flatpak numbers its own processes, so the number in its file means
    # nothing here: look for a Steam process that belongs to the Flatpak.
    pid_file="${HOME}/.var/app/com.valvesoftware.Steam/.steam/steam.pid"
    [ -e "${pid_file}" ] || return 0
    pid="$(tr -cd '0-9' < "${pid_file}" 2>/dev/null)"
    for entry in /proc/[0-9]*; do
        is_steam_process "${entry##*/}" || continue
        if [ "${entry##*/}" = "${pid}" ] || is_flatpak_steam "${entry}" "${pid}"; then
            STEAM_STATE="running"
            return 0
        fi
    done
}

is_steam_process() {
    local arg comm=""
    local -a argv=()
    { read -r comm < "/proc/$1/comm"; mapfile -d '' -n 2 -t argv < "/proc/$1/cmdline"; } 2>/dev/null
    for arg in "${comm}" "${argv[@]}"; do
        case "${arg##*/}" in
            steam|steam.sh) return 0 ;;
        esac
    done
    return 1
}

# True when the process folder $1 is inside the Steam Flatpak, or when that
# cannot be read and its number in there is $2, the one in Steam's pid file.
is_flatpak_steam() {
    local cgroup info
    cgroup="$(cat "$1/cgroup" 2>/dev/null)"
    case "${cgroup}" in
        *flatpak-com.valvesoftware.Steam-*) return 0 ;;
    esac
    if info="$(cat "$1/root/.flatpak-info" 2>/dev/null)"; then
        printf '%s\n' "${info}" | grep -qxF 'name=com.valvesoftware.Steam'
        return
    fi
    [ -n "${cgroup}" ] && [ -x "$1/root" ] && return 1
    [ -n "$2" ] && [ "$(awk '$1 == "NSpid:" { print $NF }' "$1/status" 2>/dev/null)" = "$2" ]
}

# Returns 1 when the uninstall must stop: Steam runs, or its files cannot be
# edited and hold a shortcut that would be dead without Furokuya.
wait_for_steam_to_close() {
    local answer
    while :; do
        read_steam_state
        [ "${STEAM_STATE}" = "stopped" ] && return 0
        if [ "${STEAM_STATE}" = "running" ]; then
            echo "⚠️  Steam is running. It rewrites its config files when it exits, so Furokuya's shortcut cannot be"
            echo "    removed now, and it would not start anything once Furokuya is gone."
            echo "    Exit Steam (in Game Mode: switch to Desktop Mode first), then run the uninstaller again."
        elif steam_names_launcher; then
            echo "⚠️  Steam has a shortcut that starts Furokuya, but Furokuya's own files are too damaged to remove it."
            echo "    Remove 'Furokuya' from your Steam library, exit Steam, then run the uninstaller again."
        else
            return 0  # nothing in Steam that could break, and nothing is written
        fi
        [ -t 0 ] || return 1
        echo ""
        answer=""
        read -r -p "Press Enter to check again, or type q to stop: " answer || return 1
        case "${answer}" in
            [qQ]*) return 1 ;;
        esac
    done
}

# ------------------------------------------------------------------ Furokuya itself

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

# ------------------------------------------------------------------ daemon

furokuya_unit() {
    printf '%s/systemd/user/furokuya.service\n' "${XDG_CONFIG_HOME:-${HOME}/.config}"
}

# While the daemon runs it can apply a waiting Steam change, which would put a
# shortcut or LunaTranslator's wrapper back right after they were removed.
# Stopping waits for a running patch or restore job of the daemon to finish.
pause_furokuya_daemon() {
    trap resume_furokuya_daemon EXIT  # also when the uninstall is interrupted
    pause_furokuya_unit
    stop_own_daemons "${INSTALL_DIR}"
}

pause_furokuya_unit() {
    [ -f "$(furokuya_unit)" ] && command -v systemctl >/dev/null 2>&1 || return 0
    if systemctl --user is-active --quiet furokuya.service >/dev/null 2>&1; then
        DAEMON_PAUSED=true
        echo "Stopping the Furokuya daemon (waits for a running patch job to finish)..."
    fi
    systemctl --user stop furokuya.service >/dev/null 2>&1 || true
}

# The uninstall stopped before it deleted anything: Furokuya stays usable.
resume_furokuya_daemon() {
    if [ "${HAND_STARTED_DAEMON}" = true ]; then
        HAND_STARTED_DAEMON=false
        echo "Starting the Furokuya daemon that was started by hand again."
        setsid "${LAUNCHER}" --daemon < /dev/null > /dev/null 2>&1 &
    fi
    [ "${DAEMON_PAUSED}" = true ] || return 0
    DAEMON_PAUSED=false
    echo "Starting the Furokuya daemon again."
    systemctl --user start furokuya.service >/dev/null 2>&1 \
        || echo "⚠️  That did not work. Start it with: systemctl --user start furokuya.service"
}

# Run "$1 <file>" for the given Steam files of every profile until it succeeds.
any_steam_file() {
    local check="$1" root name file
    shift
    for root in "${HOME}/.local/share/Steam" "${HOME}/.steam/steam" "${HOME}/.steam/root" \
        "${HOME}/.var/app/com.valvesoftware.Steam/.local/share/Steam" \
        "${HOME}/.var/app/com.valvesoftware.Steam/.steam/steam"; do
        for name in "$@"; do
            for file in "${root}"/userdata/*/config/"${name}"; do
                [ -f "${file}" ] || continue
                # A file that cannot be read may name anything.
                [ -r "${file}" ] || return 0
                "${check}" "${file}" && return 0
            done
        done
    done
    return 1
}

steam_names_launcher() {
    any_steam_file file_names_launcher shortcuts.vdf
}

steam_names_luna_wrapper() {
    any_steam_file file_names_luna_wrapper localconfig.vdf shortcuts.vdf
}

steam_names_starter() {
    any_steam_file file_names_starter localconfig.vdf shortcuts.vdf
}

file_names_launcher() {
    file_names_path "$1" "${LAUNCHER}" && return 0
    file_names_path "$1" "$(readlink -f "${LAUNCHER}")" && return 0
    [ "${CLI_LINK_IS_OURS}" = true ] && file_names_path "$1" "${BIN_DIR}/furokuya"
}

file_names_luna_wrapper() {
    file_names_wrapper "$1" "${LUNA_WRAPPER}"
}

file_names_starter() {
    file_names_wrapper "$1" "${STARTER}"
}

file_names_wrapper() {
    local name="${2##*/}"
    file_names_path "$1" "$2" && return 0
    # shellcheck disable=SC2016,SC2088  # the text itself, as a user may have typed it
    grep -aqF -e '$HOME/.local/share/furokuya/bin/'"${name}" -e '${HOME}/.local/share/furokuya/bin/'"${name}" \
        -e '~/.local/share/furokuya/bin/'"${name}" "$1"
}

# True when the file holds exactly this path, not a longer one that starts with it.
file_names_path() {
    local file="$1" path="$2" pattern
    [ -n "${path}" ] || return 1
    pattern="$(printf '%s' "${path}" | sed 's/[][\\.*^$+?(){}|]/\\&/g')"
    tr '\0' '\n' < "${file}" \
        | LC_ALL=C grep -aqE "(^|[^A-Za-z0-9_./~-])${pattern}(\$|[^A-Za-z0-9_./-])"
}

# ------------------------------------------------------------------ uninstall

furokuya_uninstall() {
HOME="${HOME:-}"
HOME="${HOME%/}"
case "${HOME}/" in
    *//*|*/./*|*/../*) HOME="" ;;
esac
if [ "${HOME#/}" = "${HOME}" ] || [ ! -d "${HOME}" ]; then
    echo "❌ HOME is not set to a home folder, so nothing was changed." >&2
    return 1
fi

INSTALL_DIR="${HOME}/.local/share/furokuya"
BIN_DIR="${HOME}/.local/bin"
APPS_DIR="${HOME}/.local/share/applications"
DESKTOP_DIR="${HOME}/Desktop"
CONFIG_DIR="${HOME}/.config/furokuya"
CACHE_DIR="${HOME}/.cache/furokuya"
LAUNCHER="${INSTALL_DIR}/bin/furokuya"
PROBLEMS=()  # what failed
KEPT=()      # what was left on purpose
DAEMON_PAUSED=false
HAND_STARTED_DAEMON=false

# 0. Parse arguments
PURGE_DATA=false
for arg in "$@"; do
    case "$arg" in
        --purge|-y)
            PURGE_DATA=true
            ;;
        --help|-h)
            usage
            return 0
            ;;
        *)
            echo "Unknown option: ${arg}" >&2
            usage >&2
            return 2
            ;;
    esac
done

echo ""
echo "========================================================"
echo "  🗑️ Furokuya Uninstaller"
echo "========================================================"
echo ""

STEAM_HELPER="${INSTALL_DIR}/scripts/add_to_steam.py"
find_helper_python

CLI_LINK_IS_OURS=false
if link_starts_launcher "${BIN_DIR}/furokuya" "${LAUNCHER}"; then
    CLI_LINK_IS_OURS=true
fi

# LunaTranslator wrapper named in Steam launch options ("<wrapper>" %command%).
# It also counts when only a Steam file still names it: an earlier uninstall
# may have failed before it left the stub.
LUNA_WRAPPER="${INSTALL_DIR}/bin/luna-launch"
HAD_LUNA_WRAPPER=false
if [ -e "${LUNA_WRAPPER}" ] || [ -L "${LUNA_WRAPPER}" ] || steam_names_luna_wrapper; then
    HAD_LUNA_WRAPPER=true
fi
# The same for the one that starts games with Furokuya's settings for them.
STARTER="${INSTALL_DIR}/bin/furokuya-launch"
HAD_STARTER=false
if [ -e "${STARTER}" ] || [ -L "${STARTER}" ] || steam_names_starter; then
    HAD_STARTER=true
fi

# Steam rewrites shortcuts.vdf and localconfig.vdf when it exits, so nothing is
# written or deleted while it runs: Furokuya's own shortcut would be left dead.
# An open window would go on without its files.
if ! wait_for_furokuya_to_close "${INSTALL_DIR}" || ! wait_for_steam_to_close; then
    echo ""
    echo "Nothing was deleted."
    return 1
fi
pause_furokuya_daemon
# That can take long enough for Furokuya or Steam to be opened again.
if { [ "${DAEMON_PAUSED}" = true ] || [ "${HAND_STARTED_DAEMON}" = true ]; } \
    && { ! wait_for_furokuya_to_close "${INSTALL_DIR}" || ! wait_for_steam_to_close; }; then
    echo ""
    echo "Nothing was deleted."
    return 1
fi
STEAM_RUNNING=true  # also when it is not known: no Steam file is written then
[ "${STEAM_STATE}" = "stopped" ] && STEAM_RUNNING=false

# 1. Remove Steam shortcut and artwork
if [ -n "${HELPER_PYTHON}" ] && [ "$STEAM_RUNNING" = false ]; then
    echo "🎮 Checking and removing Steam Game Mode shortcuts..."
    # Only shortcuts that start this install's launcher, in every profile.
    run_helper "${STEAM_HELPER}" --remove "${INSTALL_DIR}/bin/furokuya" --all-profiles
fi
if steam_names_launcher; then
    echo "❌ Steam still has a shortcut that starts Furokuya, and it could not be removed."
    echo "   Remove 'Furokuya' from your Steam library, exit Steam, then run the uninstaller again."
    echo ""
    echo "Nothing was deleted."
    return 1
fi

# 1b. Strip the LunaTranslator wrapper from Steam launch options
if [ "$HAD_LUNA_WRAPPER" = true ] && [ "$STEAM_RUNNING" = false ]; then
    echo "🎮 Removing the LunaTranslator wrapper from Steam launch options..."
    if [ -n "${HELPER_PYTHON}" ]; then
        run_helper "${STEAM_HELPER}" --clear-luna "${LUNA_WRAPPER}" || true
    fi
fi

# 1c. Put the passthrough stub in place before anything is deleted.
if [ "$HAD_LUNA_WRAPPER" = true ]; then
    if ! write_stub "${LUNA_WRAPPER}" luna_stub_text; then
        echo "❌ Could not write ${LUNA_WRAPPER}, which Steam launch options may still use to start games."
        echo ""
        echo "Nothing was deleted."
        return 1
    fi
    if steam_names_luna_wrapper; then
        problem "Some Steam launch options still name LunaTranslator's wrapper. Those games keep starting through ${LUNA_WRAPPER}; edit their Launch Options in Steam to remove it."
    fi
fi
if [ "$HAD_STARTER" = true ]; then
    if [ "$STEAM_RUNNING" = false ] && [ -n "${HELPER_PYTHON}" ]; then
        echo "🎮 Removing Furokuya's starter from Steam launch options..."
        run_helper "${STEAM_HELPER}" --clear-starter "${STARTER}" || true
    fi
    if ! write_stub "${STARTER}" starter_stub_text; then
        echo "❌ Could not write ${STARTER}, which Steam launch options may still use to start games."
        echo ""
        echo "Nothing was deleted."
        return 1
    fi
    if steam_names_starter; then
        problem "Some Steam launch options still name Furokuya's starter. Those games keep starting through ${STARTER}; edit their Launch Options in Steam to remove it."
    fi
fi

# 1d. Ask about the user's own data before the files around it go away.
if [ "$PURGE_DATA" = false ] && [ -t 0 ]; then
    echo "Furokuya's settings and cover art cache are in ~/.config/furokuya and ~/.cache/furokuya."
    if [ -d "${INSTALL_DIR}/lunatranslator" ]; then
        echo "LunaTranslator's settings are in ${INSTALL_DIR}/lunatranslator."
    fi
    if ask_yes "Do you want to delete these settings and the cache too?"; then
        PURGE_DATA=true
    fi
fi

# 1e. Remove the daemon's systemd user unit before its files go away. It is
#     stopped already; from here on it is not started again.
DAEMON_PAUSED=false
HAND_STARTED_DAEMON=false
# --- furokuya_user_service_remove ---
remove_furokuya_service() {
    local unit="${XDG_CONFIG_HOME:-${HOME}/.config}/systemd/user/furokuya.service"
    if command -v systemctl >/dev/null 2>&1; then
        systemctl --user disable --now furokuya.service >/dev/null 2>&1 || true
    fi
    if [ -f "${unit}" ] || [ -L "${unit}" ]; then
        if rm -f "${unit}"; then
            echo "Removed the user service ${unit}"
        else
            problem "Could not delete ${unit}"
        fi
    fi
    if command -v systemctl >/dev/null 2>&1; then
        systemctl --user daemon-reload >/dev/null 2>&1 || true
    fi
    return 0
}
# --- end furokuya_user_service_remove ---
remove_furokuya_service

# 1f. Switch Steam's debugging connection off again, if Furokuya switched it on
remove_steam_connection

# 2. Remove application files
remove_app_files

# 3. Remove executable symlink
if [ "${CLI_LINK_IS_OURS}" = true ]; then
    echo "Removing executable symlink..."
    remove_path "${BIN_DIR}/furokuya"
elif [ -e "${BIN_DIR}/furokuya" ] || [ -L "${BIN_DIR}/furokuya" ]; then
    KEPT+=("${BIN_DIR}/furokuya, which does not belong to this install")
fi

# 4. Remove desktop shortcuts
echo "Removing desktop shortcuts..."
remove_path "${APPS_DIR}/furokuya.desktop"
remove_path "${DESKTOP_DIR}/furokuya.desktop"

# 4b. Remove the window's font, which Furokuya put with the user's fonts
for font in "${HOME}"/.fonts/furokuya-*.ttf; do
    if [ -e "${font}" ]; then
        remove_path "${font}"
    fi
done

# 5. Optional cleanup of config and cache
if [ "$PURGE_DATA" = true ]; then
    echo "Purging configuration directory ${CONFIG_DIR}..."
    remove_path "${CONFIG_DIR}"
    echo "Purging cover art cache directory ${CACHE_DIR}..."
    remove_path "${CACHE_DIR}"
elif [ -e "${CONFIG_DIR}" ] || [ -e "${CACHE_DIR}" ]; then
    KEPT+=("Furokuya's configuration and cache in ~/.config/furokuya and ~/.cache/furokuya (--purge deletes them)")
fi

# 6. Say what is left
if [ "$HAD_LUNA_WRAPPER" = true ]; then
    KEPT+=("${LUNA_WRAPPER}, a passthrough stub that starts the game for any launch option that still names it (safe to delete once no Steam launch option names it)")
fi
if [ "$HAD_STARTER" = true ]; then
    KEPT+=("${STARTER}, which does the same for launch options that still name Furokuya's starter")
fi
echo ""
if [ "${#KEPT[@]}" -gt 0 ]; then
    echo "Left in place on purpose:"
    printf '  • %s\n' "${KEPT[@]}"
fi
echo "Any downloaded patches and saved backups remain in your configured folders."
[ ! -d "$HOME/.local/share/furokuya-saves" ] || echo "The backups of your saves remain in ~/.local/share/furokuya-saves."
echo ""
if [ "${#PROBLEMS[@]}" -gt 0 ]; then
    echo "⚠️  Furokuya was uninstalled, but not everything worked:"
    printf '  • %s\n' "${PROBLEMS[@]}"
    echo "Fix these and run the uninstaller again, or delete what is left by hand."
    echo ""
    return 1
fi
echo "✓ Furokuya has been uninstalled successfully."
echo ""
}

usage() {
    echo "Usage: ./uninstall.sh [--purge | -y]"
    echo "  --purge, -y   Also delete Furokuya's configuration and cover art cache,"
    echo "                and LunaTranslator's settings"
    echo "  --help, -h    Show this help"
}

problem() {
    PROBLEMS+=("$1")
}

# Yes/no question on the terminal. Anything but yes means no.
ask_yes() {
    local answer=""
    read -r -p "$1 [y/N]: " answer || true
    case "${answer}" in
        [yY]|[yY][eE][sS]) return 0 ;;
    esac
    return 1
}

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

# ------------------------------------------------------------------ files

# Delete one path below the home folder and note what could not be deleted.
remove_path() {
    local path="$1" real errors
    case "${path}/" in
        */../*|*/./*|*//*) problem "Refused to delete the unexpected path '${path}'"; return 1 ;;
        "${HOME}"/?*) ;;
        *) problem "Refused to delete the unexpected path '${path}'"; return 1 ;;
    esac
    [ -e "${path}" ] || [ -L "${path}" ] || return 0
    if [ -L "${path}" ] && [ -d "${path}" ]; then
        real="$(readlink -f "${path}")"
        KEPT+=("${real}: ${path} was a link to this folder, and only the link was deleted")
    fi
    errors="$(rm -rf -- "${path}" 2>&1)"
    errors="$(printf '%s\n' "${errors}" | head -n 3)"
    if [ -e "${path}" ] || [ -L "${path}" ]; then
        problem "Could not delete ${path}${errors:+ (${errors//$'\n'/; })}"
        return 1
    fi
}

# Delete the file that makes Steam open its debugging connection, but only the one
# Furokuya made: it noted the time and the path (furokuya/steam_connection.py).
# Another time means that Decky or somebody else made or touched it since.
remove_steam_connection() {
    local note="${CONFIG_DIR}/steam-connection" made file
    [ -f "${note}" ] || return 0
    IFS=$'\t' read -r made file < "${note}"
    if [ "${file##*/}" = ".cef-enable-remote-debugging" ] && [ -f "${file}" ]; then
        if [ "$(stat -c %.9Y "${file}")" != "${made}" ] || [ -e "${HOME}/homebrew/services/PluginLoader" ]; then
            KEPT+=("${file}, because Decky or another program uses it to change Steam while it runs")
        else
            echo "Switching off the connection that let Furokuya change Steam while it runs..."
            remove_path "${file}" || return 0
        fi
    fi
    remove_path "${note}" || true
}

# Delete everything in a folder except the given names. Never goes through a
# link inside the install folder.
remove_all_but() {
    local dir="$1" item name keep
    local -a items=()
    shift
    if [ -L "${dir}" ] && [ "${dir}" != "${INSTALL_DIR}" ]; then
        KEPT+=("${dir}, which is a link to $(readlink -f "${dir}")")
        return 0
    fi
    [ -d "${dir}" ] || return 0
    mapfile -d '' -t items < <(find "${dir}/" -mindepth 1 -maxdepth 1 -printf '%f\0')
    for name in "${items[@]}"; do
        for keep in "$@"; do
            [ "${name}" = "${keep}" ] && continue 2
        done
        item="${dir}/${name}"
        remove_path "${item}" || true
    done
}

# Keep only LunaTranslator's settings and history of one managed copy. A copy
# that is a link is left alone altogether.
keep_luna_settings() {
    local copy="$1" app="$1/LunaTranslator_x64" part item
    remove_all_but "${copy}" LunaTranslator_x64
    [ -L "${copy}" ] && return 0
    remove_all_but "${app}" userconfig cache
    [ -L "${app}" ] && return 0
    if [ ! -L "${app}/cache" ]; then
        for item in "${app}/cache/temp" "${app}"/cache/update*; do
            remove_path "${item}" || true
        done
    fi
    for part in userconfig cache; do
        [ -e "${app}/${part}" ] && KEPT+=("LunaTranslator's ${part} in ${app}/${part} (--purge deletes it)")
    done
}

has_luna_settings() {
    [ -e "$1/LunaTranslator_x64/userconfig" ] || [ -e "$1/LunaTranslator_x64/cache" ]
}

remove_app_files() {
    local real="" copy
    local -a keep=()
    local -a wrappers=()
    [ "$HAD_LUNA_WRAPPER" = true ] && wrappers+=(luna-launch)
    [ "$HAD_STARTER" = true ] && wrappers+=(furokuya-launch)
    [ "${#wrappers[@]}" -gt 0 ] && keep+=(bin)
    if [ "$PURGE_DATA" = false ]; then
        if has_luna_settings "${INSTALL_DIR}/lunatranslator"; then
            keep+=(lunatranslator)
        fi
        # An interrupted LunaTranslator update leaves the settings in .furokuya-old, or
        # moved on to .furokuya-partial as long as there is no lunatranslator. Furokuya
        # brings them back from there only when it finds both folders.
        if [ -e "${INSTALL_DIR}/lunatranslator.furokuya-old" ] && [ ! -e "${INSTALL_DIR}/lunatranslator" ] \
            && has_luna_settings "${INSTALL_DIR}/lunatranslator.furokuya-partial"; then
            keep+=(lunatranslator.furokuya-old lunatranslator.furokuya-partial)
        elif has_luna_settings "${INSTALL_DIR}/lunatranslator.furokuya-old"; then
            keep+=(lunatranslator.furokuya-old)
        fi
        for copy in "${INSTALL_DIR}"/lunatranslator-settings.furokuya-found*; do
            if [ -e "${copy}" ] || [ -L "${copy}" ]; then
                keep+=("${copy##*/}")
                KEPT+=("other LunaTranslator settings in ${copy} (--purge deletes them)")
            fi
        done
        # Left by an interrupted removal: it can be the only copy.
        if [ -e "${INSTALL_DIR}/lunatranslator-userconfig.furokuya-keep" ]; then
            keep+=(lunatranslator-userconfig.furokuya-keep)
            KEPT+=("LunaTranslator's userconfig in ${INSTALL_DIR}/lunatranslator-userconfig.furokuya-keep (--purge deletes it)")
        fi
    fi

    if [ -L "${INSTALL_DIR}" ] && [ -d "${INSTALL_DIR}" ]; then
        real="$(readlink -f "${INSTALL_DIR}")"
        echo "ℹ️  ${INSTALL_DIR} is a link. Furokuya's files are really in ${real}."
        if ! folder_is_an_install "${real}" || [ ! -t 0 ] || ! ask_yes "Delete everything in ${real}?"; then
            KEPT+=("Furokuya's files in ${real} (delete that folder yourself if you do not need it)")
            if [ "${#wrappers[@]}" -gt 0 ]; then
                KEPT+=("the link ${INSTALL_DIR}, because the passthrough stub is behind it")
            else
                rm -f "${INSTALL_DIR}" || problem "Could not delete the link ${INSTALL_DIR}"
            fi
            return 0
        fi
    fi

    echo "Removing application files from ${INSTALL_DIR}..."
    if [ "${#keep[@]}" -eq 0 ] && [ -z "${real}" ]; then
        if ! rm -rf "${INSTALL_DIR}"; then
            problem "Could not delete all of ${INSTALL_DIR}"
        fi
        return 0
    fi
    remove_all_but "${INSTALL_DIR}" "${keep[@]}"
    if [ "${#wrappers[@]}" -gt 0 ]; then
        remove_all_but "${INSTALL_DIR}/bin" "${wrappers[@]}"
    fi
    for copy in lunatranslator lunatranslator.furokuya-old lunatranslator.furokuya-partial; do
        case " ${keep[*]} " in
            *" ${copy} "*) keep_luna_settings "${INSTALL_DIR}/${copy}" ;;
        esac
    done
    if [ -n "${real}" ] && [ "${#keep[@]}" -eq 0 ] && rmdir "${real}" 2>/dev/null; then
        rm -f "${INSTALL_DIR}" || problem "Could not delete the link ${INSTALL_DIR}"
    fi
}

# Only a folder that holds Furokuya and is not the home folder or above it.
folder_is_an_install() {
    local home_real
    home_real="$(readlink -f "${HOME}")"
    case "${home_real}/" in
        "${1%/}"/*) return 1 ;;
    esac
    [ -d "$1/furokuya" ]
}

luna_stub_text() {
    stub_text '# luna-launch: passthrough stub left by Furokuya after LunaTranslator was removed.'
}

starter_stub_text() {
    stub_text '# furokuya-launch: passthrough stub left by Furokuya when it was uninstalled.'
}

stub_text() {
    printf '%s\n' \
        '#!/bin/sh' \
        "$1" \
        '# Steam launch options that still name this file just run the game.' \
        'if [ "$#" -eq 0 ]; then' \
        '    exit 0' \
        'fi' \
        'exec "$@"'
}

# Leave a passthrough stub, whose text the command $2 prints, where the wrapper $1 was, so any launch
# option Steam still holds keeps starting the game. Written beside it and moved
# over it: there is a working file at every moment.
write_stub() {
    local wrapper="$1" text="$2" partial="$1.furokuya-partial"
    if [ -f "${wrapper}" ] && [ "$(cat "${wrapper}")" = "$("${text}")" ]; then
        [ -x "${wrapper}" ] || chmod 755 "${wrapper}"
        return
    fi
    if [ -L "${INSTALL_DIR}" ] && [ ! -e "${INSTALL_DIR}" ]; then
        rm -f "${INSTALL_DIR}" || return 1  # a dead link: nothing can start through it
    fi
    mkdir -p "${INSTALL_DIR}/bin" || return 1
    if ! "${text}" > "${partial}" || ! chmod 755 "${partial}" || ! mv -fT "${partial}" "${wrapper}"; then
        rm -f "${partial}"
        return 1
    fi
}

{ furokuya_uninstall "$@"; exit $?; }
