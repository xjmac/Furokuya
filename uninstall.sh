#!/usr/bin/env bash
set -e

# ==============================================================================
#  🎮 Visual Novel Patch Manager (VNPM) - Uninstaller
# ==============================================================================

INSTALL_DIR="${HOME}/.local/share/vnpm"
BIN_DIR="${HOME}/.local/bin"
APPS_DIR="${HOME}/.local/share/applications"
DESKTOP_DIR="${HOME}/Desktop"
CONFIG_DIR="${HOME}/.config/vnpatchmanager"
CACHE_DIR="${HOME}/.cache/vnpatchmanager"

# 0. Parse arguments
PURGE_DATA=false
for arg in "$@"; do
    case "$arg" in
        --purge|-y)
            PURGE_DATA=true
            ;;
        --help|-h)
            echo "Usage: ./uninstall.sh [--purge | -y]"
            echo "  --purge, -y   Automatically remove user configuration and cover art cache"
            exit 0
            ;;
    esac
done

echo ""
echo "========================================================"
echo "  🗑️ Visual Novel Patch Manager (VNPM) Uninstaller"
echo "========================================================"
echo ""

STEAM_HELPER="${INSTALL_DIR}/scripts/add_to_steam.py"
HELPER_PYTHON=""
if [ -f "${STEAM_HELPER}" ] && [ -x "${INSTALL_DIR}/venv/bin/python3" ]; then
    HELPER_PYTHON="${INSTALL_DIR}/venv/bin/python3"
elif command -v python3 >/dev/null 2>&1 && [ -f "${STEAM_HELPER}" ]; then
    HELPER_PYTHON="python3"
fi

# LunaTranslator wrapper named in Steam launch options ("<wrapper>" %command%).
LUNA_WRAPPER="${INSTALL_DIR}/bin/luna-launch"
HAD_LUNA_WRAPPER=false
if [ -e "${LUNA_WRAPPER}" ] || [ -L "${LUNA_WRAPPER}" ]; then
    HAD_LUNA_WRAPPER=true
fi

# Steam rewrites shortcuts.vdf and localconfig.vdf when it exits, so the Steam
# steps are skipped while it runs.
STEAM_RUNNING=false
if [ -n "${HELPER_PYTHON}" ] && "${HELPER_PYTHON}" "${STEAM_HELPER}" --steam-running; then
    STEAM_RUNNING=true
    echo "⚠️  Steam is running, so the Steam steps are skipped."
    echo "    Steam rewrites its config files when it exits and would undo them."
    echo "    To include them, stop here (Ctrl+C), exit Steam and run ./uninstall.sh again."
    echo "    Otherwise remove the 'VN Patch Manager' shortcut from your Steam library by hand."
    echo "    Any LunaTranslator launch option keeps working through a passthrough stub."
    if [ -t 0 ]; then
        read -r -p "Press Enter to continue without the Steam steps: " _
    fi
fi

# 1. Remove Steam shortcut and artwork
if [ -n "${HELPER_PYTHON}" ] && [ "$STEAM_RUNNING" = false ]; then
    echo "🎮 Checking and removing Steam Game Mode shortcuts..."
    # Only the shortcut that starts this install's launcher is removed.
    "${HELPER_PYTHON}" "${STEAM_HELPER}" --remove "${INSTALL_DIR}/bin/vnpm" || true
fi

# 1b. Strip the LunaTranslator wrapper from Steam launch options
if [ "$HAD_LUNA_WRAPPER" = true ] && [ "$STEAM_RUNNING" = false ]; then
    echo "🎮 Removing the LunaTranslator wrapper from Steam launch options..."
    if [ -n "${HELPER_PYTHON}" ]; then
        "${HELPER_PYTHON}" "${STEAM_HELPER}" --clear-luna "${LUNA_WRAPPER}" || \
            echo "⚠️  Some launch options could not be cleared; a passthrough stub keeps those games launching."
    fi
fi

# 1c. Stop and remove the daemon's systemd user unit before its files go away.
# --- vnpm_user_service_remove ---
# Stopping waits for a running patch or restore job of the daemon to finish.
remove_vnpm_service() {
    local unit="${XDG_CONFIG_HOME:-${HOME}/.config}/systemd/user/vnpm.service"
    if command -v systemctl >/dev/null 2>&1; then
        if [ -f "${unit}" ]; then
            echo "Stopping the VNPM daemon (waits for a running patch job to finish)..."
        fi
        systemctl --user disable --now vnpm.service >/dev/null 2>&1 || true
    fi
    if [ -f "${unit}" ] || [ -L "${unit}" ]; then
        rm -f "${unit}"
        echo "Removed the user service ${unit}"
    fi
    if command -v systemctl >/dev/null 2>&1; then
        systemctl --user daemon-reload >/dev/null 2>&1 || true
    fi
    return 0
}
# --- end vnpm_user_service_remove ---
remove_vnpm_service

# 2. Remove application files
echo "Removing application files from ${INSTALL_DIR}..."
rm -rf "${INSTALL_DIR}"

# 2b. Leave a passthrough stub where the LunaTranslator wrapper was, so any
#     launch option Steam still holds keeps starting the game.
if [ "$HAD_LUNA_WRAPPER" = true ]; then
    mkdir -p "$(dirname "${LUNA_WRAPPER}")"
    printf '%s\n' \
        '#!/bin/sh' \
        '# luna-launch: passthrough stub left by VNPM after LunaTranslator was removed.' \
        '# Steam launch options that still name this file just run the game.' \
        'if [ "$#" -eq 0 ]; then' \
        '    exit 0' \
        'fi' \
        'exec "$@"' > "${LUNA_WRAPPER}"
    chmod 755 "${LUNA_WRAPPER}"
    echo "ℹ️  Left a passthrough stub at ${LUNA_WRAPPER} (safe to delete once no Steam launch option names it)."
fi

# 3. Remove executable symlink
echo "Removing executable symlink..."
rm -f "${BIN_DIR}/vnpm"

# 4. Remove desktop shortcuts
echo "Removing desktop shortcuts..."
rm -f "${APPS_DIR}/vnpm.desktop"
if [ -d "${DESKTOP_DIR}" ]; then
    rm -f "${DESKTOP_DIR}/vnpm.desktop"
fi

# 5. Optional cleanup of config and cache

if [ "$PURGE_DATA" = false ] && [ -t 0 ]; then
    read -p "Do you want to delete user configuration and cover art cache? (~/.config/vnpatchmanager and ~/.cache/vnpatchmanager) [y/N]: " confirm
    case "$confirm" in
        [yY][eE][sS]|[yY]) PURGE_DATA=true ;;
        *) PURGE_DATA=false ;;
    esac
fi

if [ "$PURGE_DATA" = true ]; then
    echo "Purging configuration directory ${CONFIG_DIR}..."
    rm -rf "${CONFIG_DIR}"
    echo "Purging cover art cache directory ${CACHE_DIR}..."
    rm -rf "${CACHE_DIR}"
    echo "✓ Configuration and cache files removed."
else
    echo "ℹ️  Configuration and cache preserved in ~/.config/vnpatchmanager and ~/.cache/vnpatchmanager"
fi

echo ""
echo "✓ VN Patch Manager has been uninstalled successfully."
echo "Note: Any downloaded patches and saved backups remain in your configured folders."
echo ""
