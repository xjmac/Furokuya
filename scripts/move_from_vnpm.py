"""Move an installation from when Furokuya was called VNPM to the new names, once.

``install.sh`` runs it twice: with ``--check`` before it changes anything, and
with ``--move`` when the new version is in place. Settings, covers,
LunaTranslator, queued Steam changes, set-aside game files and Steam's own
references get their new names. Backups and patch records in the game folders
never had the app's name in theirs, so they stay as they are.

A step that was done before is skipped, so a move that was cut off is finished
by the next run. The old program is deleted last, and only after all the rest
worked. When no VNPM is left on any machine, this file and its two calls can go.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Iterator, List, Set

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import vdf  # noqa: E402

from furokuya import luna, steam_guard, steam_paths  # noqa: E402
from furokuya.grid_art import GRID_SLOT_PATTERNS, slot_files  # noqa: E402
from furokuya.safe_write import atomic_write_bytes, make_backup  # noqa: E402
from furokuya.shortcuts_vdf import field, normalize_exe, stored_appid  # noqa: E402

PROC_ROOT = Path("/proc")

# VNPM's own Steam pictures, by SHA-256. Any other picture is the user's choice and stays.
OLD_ART = {
    "75068ed31a396fcbbd4e0fc1212c88cc82eb085662d02f232c85b24c7f99fefa",  # landscape
    "fecba4a302e0f7048d8a7f892fa7f7692847fb2977aa566a42c659e7059ea1c7",  # portrait
    "60b36492d94df719cc8a51f8364c936ac868b32a15a9896db91832a5348b7912",  # hero
    "a1e2ae6644e8e1248de2c29d134d06a2310ff41b4e96f27dbd626234a21448a6",  # icon
    "0fd9a4d95d5de9456e32b87b4ede3608a368b2ce78c43cc0bd6485653e3b58a4",  # logo
}

# What the installer and the launcher put in the old folder. Everything else in it is moved.
PROGRAM = re.compile(
    r"bin|assets|scripts|vnpatchmanager(\.py)?|vndb_steam_database\.json|python(-\d+|_runtime\.tar\.gz)?"
    r"|\.?venv.*|\.vnpm-.*|\.python_tmp|__pycache__"
)

_NAME_END = rb"(?![\w.-])"
# Longest first. JSON files of LunaTranslator write a folder as "Z:\\home\\..." as well.
_SEP = rb"(/|\\+)"
PATHS = [
    (re.compile(rb"(\.local" + _SEP + rb"share" + _SEP + rb")vnpm(" + _SEP + rb"bin" + _SEP + rb")vnpm" + _NAME_END),
     rb"\1furokuya\4furokuya"),
    (re.compile(rb"(\.local" + _SEP + rb"share" + _SEP + rb")vnpm" + _NAME_END), rb"\1furokuya"),
    (re.compile(rb"(\.local" + _SEP + rb"bin" + _SEP + rb")vnpm" + _NAME_END), rb"\1furokuya"),
    (re.compile(rb"(\.(?:config|cache)" + _SEP + rb")vnpatchmanager" + _NAME_END), rb"\1furokuya"),
]


class Machine:
    """The places of one user, old and new."""

    def __init__(self, home: Path) -> None:
        self.home = home
        self.old_share = home / ".local" / "share" / "vnpm"
        self.share = home / ".local" / "share" / "furokuya"
        self.folders = [
            (home / ".config" / "vnpatchmanager", home / ".config" / "furokuya"),
            (home / ".cache" / "vnpatchmanager", home / ".cache" / "furokuya"),
        ]
        config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
        self.unit = config / "systemd" / "user" / "vnpm.service"

    def is_old(self) -> bool:
        return any(os.path.lexists(path) for path in (self.old_share, self.unit, *(old for old, _new in self.folders)))


def _processes(machine: Machine) -> Iterator[tuple[int, bool]]:
    """This user's processes of the old app, and whether each is a daemon."""
    python = {str(share / "venv" / "bin" / "python3") for share in (machine.old_share, machine.old_share.resolve())}
    launcher = {str(share / "bin" / "vnpm") for share in (machine.old_share, machine.old_share.resolve())}
    launcher.add(str(machine.home / ".local" / "bin" / "vnpm"))
    for folder in PROC_ROOT.glob("[0-9]*"):
        try:
            if folder.stat().st_uid != os.getuid():
                continue
            args = [os.fsdecode(arg) for arg in (folder / "cmdline").read_bytes().split(b"\0")]
        except OSError:
            continue
        if args[0] in python and args[1:3] == ["-m", "vnpatchmanager"]:
            rest = args[3:]
        elif os.path.basename(args[0]) == "bash" and len(args) > 1 and args[1] in launcher:
            rest = args[2:]
        else:
            continue
        yield int(folder.name), any(arg.startswith(("--da", "--se")) for arg in rest)


def blockers(machine: Machine) -> List[str]:
    """What has to be closed before anything can be moved."""
    found = []
    if any(not daemon for _pid, daemon in _processes(machine)):
        found.append("VNPM is open. Close it, also when it is open in Game Mode.")
    if steam_guard.is_steam_running(home=machine.home):
        found.append("Steam is running. Exit it (in Game Mode: switch to Desktop Mode first).")
    return found


def stop_daemon(machine: Machine) -> None:
    """End the old daemon. It finishes a running patch job first, which can take as long as the job."""
    if os.path.lexists(machine.unit):
        if shutil.which("systemctl"):
            print("Stopping the VNPM daemon (waits for a running patch job to finish)...")
            subprocess.run(["systemctl", "--user", "disable", "--now", "vnpm.service"], capture_output=True, check=False)
        machine.unit.unlink(missing_ok=True)
        (machine.unit.parent / "default.target.wants" / "vnpm.service").unlink(missing_ok=True)
        if shutil.which("systemctl"):
            subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True, check=False)
    asked: Set[int] = set()
    while pids := {pid for pid, _daemon in _processes(machine)}:
        for pid in pids - asked:
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        asked |= pids
        time.sleep(0.5)


def new_name(name: str) -> str:
    """``.Game.vnpm-old-kept-1`` is ``.Game.furokuya-old-kept-1`` now."""
    if name == "user.reg.vnpm_bak":
        return "user.reg.furokuya_bak"
    if name.startswith("vnpm.log"):
        return "furokuya" + name[len("vnpm"):]
    return name.replace(".vnpm-", ".furokuya-")


def _move(source: Path, target: Path) -> None:
    """Move without ever replacing anything."""
    if os.path.lexists(target):
        raise FileExistsError(f"{target} exists already, so {source} was left where it is")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(source, target)


def rename_own_names(folder: Path) -> None:
    """Give the files and folders the app put directly in ``folder`` its new name."""
    try:
        names = os.listdir(folder)
    except (FileNotFoundError, NotADirectoryError):
        return
    except OSError as exc:  # a network drive that is away must not hold up the rest
        print(f"ℹ️  {folder} could not be looked at ({exc.strerror}). Set-aside copies in it keep their old name.")
        return
    for name in names:
        if new_name(name) != name and not name.startswith("vnpm.log"):
            _move(folder / name, folder / new_name(name))


def move_folders(machine: Machine) -> None:
    for old, new in machine.folders:
        if not old.is_dir():
            continue
        for lock in old.glob("vnpm.sock*"):
            lock.unlink()
        if not os.path.lexists(new):
            _move(old, new)
            continue
        for item in sorted(old.iterdir()):
            target = new / item.name
            if item.name == "locks":
                shutil.rmtree(item)
            elif item.is_dir() and target.is_dir():
                for inner in sorted(item.iterdir()):  # covers a first start of the new version made already
                    if not os.path.lexists(target / inner.name):
                        _move(inner, target / inner.name)
                shutil.rmtree(item)
            else:
                _move(item, target)
        old.rmdir()
    for path in machine.folders[0][1].glob("config.json*"):  # where LunaTranslator is
        _replace_paths(path)


def _replace_paths(path: Path) -> None:
    if path.is_symlink() or not path.is_file():
        return
    before = after = path.read_bytes()
    for pattern, new in PATHS:
        after = pattern.sub(new, after)
    if after != before:
        atomic_write_bytes(path, after)


def move_share(machine: Machine) -> None:
    """LunaTranslator with its settings, queued Steam changes, the log, and anything else that is not the program."""
    old_wrapper = machine.old_share / "bin" / "luna-launch"
    if old_wrapper.is_file():
        machine.share.joinpath("bin").mkdir(parents=True, exist_ok=True)
        if "passthrough stub" in old_wrapper.read_text(encoding="utf-8", errors="replace"):
            luna.write_passthrough_wrapper(machine.share)
        else:
            luna.write_wrapper(machine.share)
    if machine.old_share.is_dir():
        for item in sorted(machine.old_share.iterdir()):
            if PROGRAM.fullmatch(item.name):
                continue
            target = machine.share / new_name(item.name)
            if item.name.startswith("vnpm.log") and target.exists():
                target = target.with_name(f"{target.name}.old")  # the installer wrote to the new one already
            _move(item, target)
    for path in machine.share.glob("steam-*.json"):
        _replace_paths(path)
    for path in machine.share.glob("lunatranslator*/**/userconfig/**/*.json"):
        _replace_paths(path)


def _shortcuts(path: Path) -> List[dict]:
    try:
        data = vdf.binary_loads(path.read_bytes())
    except FileNotFoundError:
        return []
    found = next((value for key, value in data.items() if key.lower() == "shortcuts"), {})
    return [entry for entry in found.values() if isinstance(entry, dict)]


def game_folders(machine: Machine) -> Iterator[Path]:
    """Every folder a game may be installed in, and the folders around non-Steam games."""
    seen: Set[Path] = set()
    for root in steam_paths.steam_roots(machine.home):
        for library in steam_paths.library_folders(root):
            common = library / "steamapps" / "common"
            seen.add(common)
            try:
                seen.update(path for path in common.iterdir() if path.is_dir() and not path.is_symlink())
            except OSError:
                pass  # not there now
        for profile in steam_paths.profile_dirs(root):
            for entry in _shortcuts(profile / "config" / "shortcuts.vdf"):
                # The game's folder can be some levels above its program.
                for text in (normalize_exe(field(entry, "Exe", "")), str(field(entry, "StartDir", "")).strip('"')):
                    if text.startswith("/"):
                        seen.update(parent for parent in Path(text, "x").parents if len(parent.parts) > 3)
    yield from (folder for folder in seen if not folder.is_relative_to(machine.old_share))


def rename_game_files(machine: Machine) -> None:
    folders = list(game_folders(machine))
    # The deepest first: a folder that gets a new name itself is done after what is in it.
    for folder in sorted(folders, key=lambda path: len(path.parts), reverse=True):
        rename_own_names(folder)
    for root in steam_paths.steam_roots(machine.home):
        for library in steam_paths.library_folders(root):
            for prefix in (library / "steamapps" / "compatdata").glob("*/pfx"):
                rename_own_names(prefix)


def update_steam(machine: Machine) -> None:
    """The app's shortcut, its tag on the games it added, and its wrapper in launch options."""
    for profile in steam_paths.userdata_dirs(home=machine.home, all_roots=True):
        config = profile / "config"
        rename_own_names(config)
        own = {
            stored_appid(entry) for entry in _shortcuts(config / "shortcuts.vdf")
            if re.search(r"/vnpm/bin/vnpm$|/\.local/bin/vnpm$", normalize_exe(field(entry, "Exe", "")))
        }
        for name in ("shortcuts.vdf", "localconfig.vdf"):
            path = config / name
            if not path.is_file():
                continue
            before = after = path.read_bytes()
            for pattern, new in PATHS:
                after = pattern.sub(new, after)
            if name == "shortcuts.vdf":  # binary: every text in it ends with a zero byte
                after = after.replace(b"\0VN Patch Manager\0", b"\0Furokuya\0").replace(b"\0VNPM\0", b"\0Furokuya\0")
            if after != before:
                make_backup(path)
                atomic_write_bytes(path, after)
        for app_id in own - {None}:
            for slot in GRID_SLOT_PATTERNS:
                for picture in slot_files(config / "grid", str(app_id), slot):
                    if hashlib.sha256(picture.read_bytes()).hexdigest() in OLD_ART:
                        picture.unlink()  # the installer fills the empty place


def delete_program(machine: Machine) -> None:
    link = machine.home / ".local" / "bin" / "vnpm"
    if link.is_symlink() and os.path.realpath(link) == os.path.realpath(machine.old_share / "bin" / "vnpm"):
        link.unlink()
    for folder in (machine.home / ".local" / "share" / "applications", machine.home / "Desktop"):
        (folder / "vnpm.desktop").unlink(missing_ok=True)
    for font in (machine.home / ".fonts").glob("vnpm-*.ttf"):
        font.unlink()
    if machine.old_share.is_symlink():
        print(f"The old program is still in {machine.old_share.resolve()}. You can delete that folder.")
        machine.old_share.unlink()
    elif machine.old_share.is_dir():
        shutil.rmtree(machine.old_share)


def move(machine: Machine) -> None:
    stop_daemon(machine)
    waiting = blockers(machine)  # stopping it can take long enough for something to be opened
    if waiting:
        raise OSError(" ".join(waiting))
    rename_game_files(machine)
    update_steam(machine)
    move_folders(machine)
    move_share(machine)
    delete_program(machine)


def main(args: List[str]) -> int:
    machine = Machine(Path.home())
    if args not in (["--check"], ["--move"]):
        print("Usage: move_from_vnpm.py --check | --move", file=sys.stderr)
        return 2
    if not machine.is_old():
        return 0
    if args == ["--check"]:
        waiting = blockers(machine)
        for line in waiting:
            print(f"⚠️  {line}")
        return 1 if waiting else 0
    print("🚚 Moving your VNPM settings, LunaTranslator and Steam entry to Furokuya...")
    try:
        move(machine)
    except (OSError, shutil.Error, SyntaxError, ValueError) as exc:
        print(f"⚠️  The move from VNPM stopped: {exc}")
        return 1
    print("✓ Everything of VNPM has its new name")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
