#!/usr/bin/env python3
"""Steam Game Mode Shortcut & Artwork Registration Helper for Furokuya.

Safely registers Furokuya into the active Steam account's shortcuts.vdf and deploys
custom grid artwork (vertical capsule, wide capsule, hero banner, and app icon).
"""

import hashlib
import sys
import zlib
from pathlib import Path
from typing import Any, Dict, List, NoReturn, Optional, Set, Tuple

# Run as a file, Python only looks in scripts/ for modules. The package is one
# folder up, both in an install and in a source checkout.
_ROOT = str(Path(__file__).resolve().parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

# "Could not check or do anything", never to be read as a yes (0) or a no (1).
EXIT_UNAVAILABLE = 3


def _unavailable(reason: object) -> NoReturn:
    print(f"Warning: the Steam step could not run: {reason}", file=sys.stderr)
    sys.exit(EXIT_UNAVAILABLE)


try:
    import vdf

    from furokuya import steam_guard, steam_paths
    from furokuya.exceptions import SteamFileError
    from furokuya.grid_art import remove_art, slot_files
    from furokuya.launch_option_words import names_wrapper
    from furokuya.safe_write import atomic_write_bytes
    from furokuya.shortcuts_vdf import (
        appids_in_use,
        edit_shortcuts,
        entry_appid32,
        field,
        find_conflicting_entries,
        find_entry_by_exe,
        merge_furokuya_entry,
        next_shortcut_index,
        normalize_exe,
        quote_path,
        renumber_shortcuts,
        same_exe,
        shortcuts_key,
        signed_appid,
        stored_appid,
    )
    from furokuya.version import APP_NAME
except ImportError as exc:
    _unavailable(exc)

if getattr(vdf, "binary_dumps", None) is None:
    _unavailable("the 'vdf' package is not usable")

# SHA-256 of the Steam pictures that earlier versions of Furokuya put in Steam.
# A picture in assets/ that changes gets the hash of its old version in here.
OLD_ART = {
    "d525f6fcf2ef3c79adc2aa4eaf63d2fd0572cf349057dfca8de53cf7c19d89e3",  # portrait
    "cec0a34ddc4b599515685797c9abc64f2a4f14b93d9b989bc17e625d91e99422",  # landscape
    "86070be9abe520282372afc05ee04bb86c0ebcc789246a60f7526206adb40d03",  # hero
    "e829137eae542f428aaebf74db77a3d0e69f81a6185885987f990026748f01dd",  # logo
}



def steam_running_skip(step: str, rerun: str) -> bool:
    """Print the Steam-running advice and return True when the Steam step must be skipped."""
    if not steam_guard.is_steam_running():
        return False
    print(f"⚠️  Steam is running, so {step} was skipped.")
    print("    Steam rewrites its config files when it exits and would undo the change.")
    print(f"    Exit Steam, then run: {rerun}")
    return True


def _rerun_command(*args: str) -> str:
    quoted = " ".join(f'"{arg}"' for arg in args)
    return f'"{sys.executable}" "{Path(__file__).resolve()}" {quoted}'.rstrip()


def calculate_shortcut_appid(exe_path: str, app_name: str) -> tuple[int, str]:
    """Calculates Valve's 64-bit internal AppID and 32-bit grid filename hash.

    Algorithm:
        crc = CRC32('"{exe_path}"{app_name}') | 0x80000000
        32-bit grid ID = crc
        64-bit VDF appid = (crc << 32) | 0x02000000
    """
    formatted_exe = f'"{exe_path}"' if not (str(exe_path).startswith('"') and str(exe_path).endswith('"')) else str(exe_path)
    key = f"{formatted_exe}{app_name}".encode("utf-8")
    crc = zlib.crc32(key) | 0x80000000
    appid_32 = str(crc & 0xFFFFFFFF)
    # In binary VDF, signed 32-bit integer conversion is used for the appid key
    signed_crc = crc - 0x100000000 if crc > 0x7FFFFFFF else crc
    return signed_crc, appid_32


def find_steam_userdata_dirs(all_roots: bool = False) -> List[Path]:
    """Steam profile folders of the Steam root Furokuya uses (the same resolver as the app).

    ``all_roots`` takes every native and Flatpak tree. Only clean-up uses it
    (the LunaTranslator clear and ``remove_own_shortcuts``), so no copy is
    missed. Adding uses ``find_active_userdata_dir`` instead.
    """
    return steam_paths.userdata_dirs(all_roots=all_roots)


def find_active_userdata_dir() -> Optional[Path]:
    """The active Steam account's profile folder of the Steam root Furokuya uses, or None.

    The same choice the app makes for cover art and game shortcuts
    (``steam_paths.active_userdata_dir``): the most recently logged-in account.
    """
    return steam_paths.active_userdata_dir(steam_paths.resolve_steam_root())


def _active_profile(step: str, rerun: str) -> Optional[Path]:
    """The active profile, or None after printing why ``step`` was skipped."""
    user_dir = find_active_userdata_dir()
    if user_dir is not None:
        return user_dir
    if find_steam_userdata_dirs():
        print(f"⚠️  Could not tell which Steam account is in use, so {step} was skipped.")
        print("    Furokuya only changes the active account's Steam profile, never every profile.")
        print(f"    Log in to Steam with the account you play on, exit Steam, then run: {rerun}")
    else:
        print(f"ℹ️ No Steam profiles found in userdata, so {step} was skipped.")
    return None


def _may_fill(target: Path, in_slot: List[Path]) -> bool:
    """Whether a slot is empty, or holds nothing but an old picture of Furokuya's own.

    Anything else, an unreadable picture too, may be the user's own choice.
    """
    if not in_slot:
        return True
    if in_slot != [target] or target.is_symlink():
        return False
    try:
        return hashlib.sha256(target.read_bytes()).hexdigest() in OLD_ART
    except OSError:
        return False


def register_shortcut(
    exe_path: Path,
    assets_dir: Path,
    userdata_dirs: Optional[List[Path]] = None
) -> int:
    """Registers Furokuya as a Non-Steam Game and deploys its grid artwork.

    Only the active Steam account's profile is written (``userdata_dirs``
    overrides the lookup). Only art slots that are empty or hold an old picture
    of Furokuya's own are filled: other art may be the user's own choice.
    """
    rerun = _rerun_command(str(exe_path), str(assets_dir))
    if userdata_dirs is None:
        active = _active_profile("adding Furokuya to Steam", rerun)
        if active is None:
            return 0
        userdata_dirs = [active]

    if steam_running_skip("adding Furokuya to Steam", rerun):
        return 0

    _, appid_32 = calculate_shortcut_appid(str(exe_path), APP_NAME)
    icon_path = assets_dir / "steam_icon.jpg"

    registered_count = 0
    for user_dir in userdata_dirs:
        config_dir = user_dir / "config"
        config_dir.mkdir(parents=True, exist_ok=True)
        grid_dir = config_dir / "grid"
        grid_dir.mkdir(parents=True, exist_ok=True)

        shortcuts_file = config_dir / "shortcuts.vdf"
        quoted_exe = quote_path(str(exe_path))
        quoted_start_dir = quote_path(str(exe_path.parent) + "/")

        others: List[str] = []
        id_taken_by = ""
        art_id = appid_32

        def _change(data: Dict[str, Any]) -> bool:
            nonlocal others, id_taken_by, art_id
            shortcuts = data[shortcuts_key(data)]
            # Only Furokuya's own entry (same launcher path) is updated. An older
            # "Furokuya" shortcut that points elsewhere is left alone.
            existing_idx = find_entry_by_exe(shortcuts, str(exe_path), APP_NAME)
            clashing = [] if existing_idx is not None else [
                shortcuts[idx] for idx in find_conflicting_entries(shortcuts, APP_NAME, str(exe_path), int(appid_32))
            ]
            others = [normalize_exe(field(entry, "Exe")) for entry in clashing]
            id_taken_by = others[0] if clashing and stored_appid(clashing[0]) == int(appid_32) else ""
            if id_taken_by:
                return False  # Furokuya's own shortcut, made to start something else in Steam
            target_idx = existing_idx if existing_idx is not None else next_shortcut_index(shortcuts)
            existing = shortcuts[existing_idx] if existing_idx is not None else None
            # Steam finds the prefix, art and settings by the stored id, so a shortcut keeps it.
            entry_id = (stored_appid(existing) if existing is not None else None) or int(appid_32)
            art_id = str(entry_id)
            shortcuts[target_idx] = merge_furokuya_entry(
                existing,
                {
                    "appid": signed_appid(entry_id),
                    "AppName": APP_NAME,
                    "Exe": quoted_exe,
                    "StartDir": quoted_start_dir,
                },
                {
                    "icon": str(icon_path) if icon_path.exists() else "",
                    "ShortcutPath": "",
                    "LaunchOptions": "",
                    "IsHidden": 0,
                    "AllowDesktopConfig": 0,
                    "AllowOverlay": 1,
                    "OpenVR": 0,
                    "Devkit": 0,
                    "DevkitGameID": "",
                    "DevkitOverrideAppID": 0,
                    "LastPlayTime": 0,
                    "tags": {},
                },
            )
            return True

        try:
            edit_shortcuts(shortcuts_file, _change)
        except (SteamFileError, OSError) as e:
            print(f"Warning: '{APP_NAME}' was not added to {shortcuts_file}: {e}")
            continue
        if id_taken_by:
            print(
                f"ℹ️ Left the '{APP_NAME}' shortcut alone in profile {user_dir.name}: it was changed in Steam "
                f"and starts {id_taken_by} now. Remove it in Steam to get a new one."
            )
            continue
        for other_exe in others:
            print(
                f"ℹ️ Left another '{APP_NAME}' shortcut alone in profile {user_dir.name} "
                f"(it starts {other_exe}). Remove it in Steam if it is not wanted."
            )

        # Deploy Grid Artwork
        portrait_src = assets_dir / "steam_grid_portrait.jpg"
        landscape_src = assets_dir / "steam_grid_landscape.jpg"
        hero_src = assets_dir / "steam_hero.jpg"
        logo_src = assets_dir / "steam_logo.png"
        icon_src = assets_dir / "steam_icon.jpg"

        for slot, src, name in (
            ("capsule", portrait_src, f"{art_id}p.jpg"),
            ("wide", landscape_src, f"{art_id}.jpg"),
            ("hero", hero_src, f"{art_id}_hero.jpg"),
            ("logo", logo_src, f"{art_id}_logo.png"),
            ("icon", icon_src, f"{art_id}_icon.jpg"),
        ):
            target = grid_dir / name
            if src.is_file() and _may_fill(target, slot_files(grid_dir, art_id, slot)):
                atomic_write_bytes(target, src.read_bytes(), follow_symlinks=False)

        registered_count += 1
        print(f"✅ Added '{APP_NAME}' to Steam profile {user_dir.name} with custom grid artwork.")

    return registered_count


def default_launcher_path() -> Path:
    """The launcher install.sh registers: <install dir>/bin/furokuya next to this script's folder."""
    return Path(__file__).resolve().parent.parent / "bin" / "furokuya"


def remove_shortcut(exe_path: Optional[Path] = None, userdata_dirs: Optional[List[Path]] = None) -> int:
    """Remove Furokuya's own shortcut (exact launcher ``Exe`` or its appid) and its grid artwork.

    Only the active Steam account's profile is changed (``userdata_dirs``
    overrides the lookup). Another shortcut named "Furokuya" that
    starts something else is left alone.
    """
    exe = Path(exe_path) if exe_path is not None else default_launcher_path()
    candidates = {str(exe)}
    try:
        candidates.add(str(exe.resolve()))
    except OSError:
        pass
    appids = {int(calculate_shortcut_appid(path, APP_NAME)[1]) for path in candidates}

    removed_count = 0
    step = f"removing '{APP_NAME}' from Steam"
    rerun = _rerun_command("--remove", str(exe))
    if steam_running_skip(step, rerun):
        return 0
    if userdata_dirs is None:
        active = _active_profile(step, rerun)
        if active is None:
            return 0
        userdata_dirs = [active]
    for user_dir in userdata_dirs:
        config_dir = user_dir / "config"
        shortcuts_file = config_dir / "shortcuts.vdf"
        grid_dir = config_dir / "grid"

        if not shortcuts_file.exists():
            continue

        dropped: List[Dict[str, Any]] = []
        ids_left: Set[int] = set()

        def _change(data: Dict[str, Any]) -> bool:
            nonlocal dropped, ids_left
            shortcuts = data[shortcuts_key(data)]
            drop = [
                str(idx) for idx, entry in shortcuts.items()
                if isinstance(entry, dict)
                and (normalize_exe(field(entry, "Exe")) in candidates or entry_appid32(entry) in appids)
            ]
            dropped = [shortcuts[idx] for idx in drop]
            data[shortcuts_key(data)] = left = renumber_shortcuts(shortcuts, drop)
            ids_left = appids_in_use(left)
            return bool(drop)

        try:
            edit_shortcuts(shortcuts_file, _change)
        except (SteamFileError, OSError) as e:
            print(f"Error: '{APP_NAME}' was not removed from {shortcuts_file}: {e}")
            continue
        if not dropped:
            continue
        removed_count += 1
        print(f"✅ Removed '{APP_NAME}' from Steam profile {user_dir.name}.")

        art_ids = set(appids)
        for entry in dropped:
            stored = entry_appid32(entry)
            if stored is not None:
                art_ids.add(stored)
        for art_id in art_ids - ids_left:  # another shortcut with the same id keeps its art
            remove_art(grid_dir, art_id)

    return removed_count


def _drop_own_entries(shortcuts_file: Path, exe: Path) -> Tuple[List[Optional[int]], Set[int]]:
    """Remove the entries that start ``exe`` from one file.

    Returns their stored app ids, and the ids of the shortcuts that stay.
    """
    dropped: List[Dict[str, Any]] = []
    ids_left: Set[int] = set()

    def _change(data: Dict[str, Any]) -> bool:
        nonlocal dropped, ids_left
        shortcuts = data[shortcuts_key(data)]
        drop = [
            str(idx) for idx, entry in shortcuts.items()
            if isinstance(entry, dict)
            and any(same_exe(value, str(exe)) for key, value in entry.items() if str(key).lower() == "exe")
        ]
        dropped = [shortcuts[idx] for idx in drop]
        data[shortcuts_key(data)] = left = renumber_shortcuts(shortcuts, drop)
        ids_left = appids_in_use(left)
        return bool(drop)

    edit_shortcuts(shortcuts_file, _change)
    return [entry_appid32(entry) for entry in dropped], ids_left


def remove_own_shortcuts(
    exe_path: Path, userdata_dirs: Optional[List[Path]] = None
) -> Tuple[int, List[str]]:
    """Uninstall: remove the shortcuts that start exactly this launcher from every Steam profile.

    The launcher is about to be deleted, so a shortcut left in another account
    would be dead. An entry that starts anything else stays, whatever its name
    or app id. Returns the number of files changed and one error per file that
    still names the launcher.
    """
    exe = Path(exe_path)
    rerun = _rerun_command("--remove", str(exe), "--all-profiles")
    if steam_running_skip(f"removing '{APP_NAME}' from Steam", rerun):
        return 0, [steam_guard.STEAM_RUNNING_MESSAGE]
    if userdata_dirs is None:
        userdata_dirs = find_steam_userdata_dirs(all_roots=True)
    own_id = int(calculate_shortcut_appid(str(exe), APP_NAME)[1])
    removed = 0
    errors: List[str] = []
    for user_dir in userdata_dirs:
        shortcuts_file = user_dir / "config" / "shortcuts.vdf"
        if not shortcuts_file.is_file():
            continue
        problem = "it is used in a way Furokuya does not edit"
        try:
            dropped, ids_left = _drop_own_entries(shortcuts_file, exe)
        except (SteamFileError, OSError) as exc:
            dropped, ids_left = [], set()
            problem = str(exc)
        if dropped:
            removed += 1
            print(f"✅ Removed '{APP_NAME}' from Steam profile {user_dir.name}.")
            for art_id in {own_id, *dropped} - ids_left:  # another shortcut with the same id keeps its art
                if art_id is not None:
                    remove_art(user_dir / "config" / "grid", art_id)
        try:
            left = names_wrapper(shortcuts_file.read_bytes().decode("utf-8", errors="replace"), exe)
        except OSError as exc:
            left, problem = True, str(exc)
        if left:
            errors.append(f"{shortcuts_file} may still have a shortcut to {exe}: {problem}")
    return removed, errors


def clear_luna_launch_option(
    wrapper_path: Path, userdata_dirs: Optional[List[Path]] = None, what: str = "LunaTranslator", flag: str = "--clear-luna"
) -> bool:
    """Strip Furokuya's LunaTranslator wrapper, or another one, from every Steam launch option.

    Returns True when every Steam file that named the wrapper was cleared.
    """
    from furokuya.steam_launch_options import clear_luna_launch_options

    if steam_running_skip(
        f"clearing the {what} launch option",
        _rerun_command(flag, str(wrapper_path)),
    ):
        return False
    if userdata_dirs is None:
        userdata_dirs = find_steam_userdata_dirs(all_roots=True)
    result = clear_luna_launch_options(wrapper_path=Path(wrapper_path), userdata_dirs=userdata_dirs, what=what)
    changed = int(result.get("changed") or 0)
    if changed:
        print(f"✅ Removed the {what} launch option from {changed} Steam file(s).")
    for error in result.get("errors") or []:
        print(f"Warning: {error}")
    return bool(result.get("success"))


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--steam-running":
        # Exit 0 when Steam is running, 1 when it is not (for the shell scripts).
        try:
            running = steam_guard.is_steam_running()
        except Exception as exc:
            _unavailable(exc)
        sys.exit(0 if running else 1)

    if len(sys.argv) > 1 and sys.argv[1] == "--clear-luna":
        if len(sys.argv) < 3:
            print("Usage: python3 add_to_steam.py --clear-luna <path_to_luna-launch>")
            sys.exit(1)
        ok = clear_luna_launch_option(Path(sys.argv[2]))
        sys.exit(0 if ok else 1)

    if len(sys.argv) > 2 and sys.argv[1] == "--clear-starter":
        sys.exit(0 if clear_luna_launch_option(Path(sys.argv[2]), what="Furokuya", flag="--clear-starter") else 1)

    if len(sys.argv) > 1 and sys.argv[1] == "--remove":
        launcher = Path(sys.argv[2]) if len(sys.argv) > 2 else None
        if "--all-profiles" in sys.argv[3:]:
            _removed, errors = remove_own_shortcuts(launcher or default_launcher_path())
            for error in errors:
                print(f"Warning: {error}")
            sys.exit(1 if errors else 0)
        remove_shortcut(launcher)
        return

    if len(sys.argv) < 3:
        print("Usage: python3 add_to_steam.py <path_to_furokuya_executable> <path_to_assets_dir>")
        print("       python3 add_to_steam.py --remove [path_to_furokuya_executable]")
        print("       python3 add_to_steam.py --remove <path_to_furokuya_executable> --all-profiles")
        print("       python3 add_to_steam.py --clear-luna <path_to_luna-launch>")
        print("       python3 add_to_steam.py --clear-starter <path_to_furokuya-launch>")
        print("       python3 add_to_steam.py --steam-running")
        sys.exit(1)

    exe_path = Path(sys.argv[1]).resolve()
    assets_dir = Path(sys.argv[2]).resolve()
    register_shortcut(exe_path, assets_dir)


if __name__ == "__main__":
    main()
