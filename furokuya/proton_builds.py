"""Finds the installed Proton builds and picks the one for a game's prefix.

An installer runs in the prefix the game really uses, so the build matters:
another one changes the prefix. In this order:

1. the tool Steam is set to use for this game (``CompatToolMapping`` in
   ``config/config.vdf``, which is only read here),
2. the build that set up the prefix (``version`` and ``config_info`` in
   ``compatdata/<id>``),
3. the tool Steam is set to use for all other games (the entry ``0``). It comes
   after the prefix: Steam does not use it for games Valve chose a tool for, and
   that choice is not in the file,
4. the newest build.

``used_by`` is for the page of a game: it only says what the settings and the prefix tell.
"""

import logging
import os
import re
from pathlib import Path
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, NamedTuple, Optional, Tuple, Union

import vdf

from .steam_paths import is_flatpak_root, library_folders

logger = logging.getLogger(__name__)

# Tools installed by a Linux distribution. They are used when Steam is set to
# one of them or the prefix was made with it, but never just for being the newest.
SYSTEM_TOOL_FOLDERS = (
    Path("/usr/share/steam/compatibilitytools.d"),
    Path("/usr/local/share/steam/compatibilitytools.d"),
)
_SCRIPTS = ("proton", "proton.sh", "files/bin/proton")


class ProtonBuild(NamedTuple):
    name: str  # of its folder
    script: Path
    tool_names: FrozenSet[str]  # what Steam's settings may call it, in lower case
    steam_name: str  # what Steam itself writes there


def _script_in(folder: Path) -> Optional[Path]:
    for name in _SCRIPTS:
        script = folder / name
        if script.exists() and os.access(script, os.X_OK):
            return script
    return None


def _read_vdf(path: Path, levels: int = -1) -> Dict[str, Any]:
    """The file with lower-case keys, or {} when there is none that can be read. ``levels``: only on so many."""
    def lowered(value: Any, left: int = levels) -> Any:
        if not isinstance(value, dict) or left == 0:
            return value
        return {str(k).lower(): lowered(v, left - 1) for k, v in value.items()}

    if not path.is_file():
        return {}
    try:
        return lowered(vdf.loads(path.read_text(encoding="utf-8", errors="replace")))
    except Exception as exc:  # vdf raises several types on bad input
        logger.warning("Could not read %s: %s", path, exc)
        return {}


def _section(data: Any, *keys: str) -> Dict[str, Any]:
    for key in keys:
        data = data.get(key) if isinstance(data, dict) else None
    return data if isinstance(data, dict) else {}


def _valve_names(folder_name: str) -> FrozenSet[str]:
    """Steam's names for one of Valve's builds: ``Proton 9.0 (Beta)`` is ``proton_9``."""
    match = re.match(r"Proton (\d+)\.(\d+)", folder_name)
    if match:
        major, minor = match.groups()
        return frozenset({f"proton_{major}{minor}"} | ({f"proton_{major}"} if minor == "0" else set()))
    return frozenset({re.sub(r"[^a-z0-9]+", "_", folder_name.lower())})  # Experimental, Hotfix


def _valve_builds(common: Path) -> List[ProtonBuild]:
    builds = []
    for folder in _folders(common):
        script = _script_in(folder) if "Proton" in folder.name else None
        if script is not None:
            names = _valve_names(folder.name)
            builds.append(ProtonBuild(folder.name, script, names, min(names, key=len)))
    return builds


def custom_builds(tools: Path) -> List[ProtonBuild]:
    """Builds in a ``compatibilitytools.d``, by the names their manifests give them."""
    named: Dict[Path, set] = {folder: set() for folder in _folders(tools)}
    # A manifest lies in the tool's folder, or beside it and says where that is.
    manifests = [folder / "compatibilitytool.vdf" for folder in named] + sorted(tools.glob("*.vdf"))
    for manifest in manifests:
        for name, tool in _section(_read_vdf(manifest, levels=2), "compatibilitytools", "compat_tools").items():
            keys = {str(key).lower(): value for key, value in tool.items()} if isinstance(tool, dict) else {}
            where = keys.get("install_path")
            folder = Path(os.path.normpath(manifest.parent / str(where or ".")))
            named.setdefault(folder, set()).add(name)
    builds = []
    for folder, names in named.items():
        script, own = _script_in(folder), names or {folder.name}
        if script is not None:
            builds.append(ProtonBuild(folder.name, script, frozenset(name.lower() for name in own), min(own)))
    return builds


def _folders(parent: Path) -> List[Path]:
    try:
        return sorted(item for item in parent.iterdir() if item.is_dir())
    except FileNotFoundError:
        return []
    except OSError as exc:
        logger.warning("Error accessing %s: %s", parent, exc)
        return []


def installed_builds(library_path: Optional[Union[str, Path]], steam_root: Optional[Path]) -> List[ProtonBuild]:
    """Builds in the game's library, in every library of Steam, and in its folders for custom tools."""
    libraries = [Path(library_path)] if library_path else []
    libraries += library_folders(steam_root)
    found = _each_once(library / "steamapps" / "common" for library in libraries)
    builds = [build for common in found for build in _valve_builds(common)]
    if steam_root:
        tools = _each_once(base / "compatibilitytools.d" for base in (steam_root, steam_root.parent))
        builds += [build for folder in tools for build in custom_builds(folder)]
    return builds


def _each_once(folders: Iterable[Path]) -> List[Path]:
    return list(dict.fromkeys(folder.resolve() for folder in folders if folder.exists()))


def order(build: ProtonBuild) -> Tuple:
    """Experimental, else the highest version. A Valve build goes before a GE build of the same version."""
    name = build.name
    if "Experimental" in name:
        return (100, 0, 1, (), name)
    numbers = [int(number) for number in re.findall(r"\d+", name)]
    version = re.search(r"(\d+)(?:\.(\d+))?", name)
    if version is None:
        return (0, 0, 0, (), name)
    minor = int(version.group(2) or 0)
    rest = tuple(numbers[2 if version.group(2) else 1:])  # GE-Proton10-28 is build 28 of 10
    return (int(version.group(1)), minor, name.startswith("Proton "), rest, name)


def made_by(build: ProtonBuild) -> str:
    """The version a build says it has, such as ``GE-Proton11-3``, else the name of its folder."""
    words = _text(build.script.parent / "version").split()  # "1788000000 GE-Proton11-3"
    return words[-1] if words else build.name


def newest(builds: List[ProtonBuild]) -> Optional[ProtonBuild]:
    return max(builds, key=order, default=None)


def configured_tool(steam_root: Path, app_id: str) -> str:
    """Steam's name for the tool set for ``app_id`` (``"0"``: for all other games), or ``""``."""
    mapping = _section(
        _read_vdf(steam_root / "config" / "config.vdf"),
        "installconfigstore", "software", "valve", "steam", "compattoolmapping",
    )
    return str(_section(mapping, app_id).get("name") or "").strip()


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _made_the_prefix(builds: List[ProtonBuild], compatdata: Path) -> Optional[ProtonBuild]:
    """The build that set the prefix up last.

    Proton notes the folders of the build in ``config_info``. That build may have
    been updated since. ``version`` alone can fit several builds.
    """
    info = _text(compatdata / "config_info")
    named = [build for build in builds if f"/{build.name}/" in info]
    if named:
        return newest(named)
    version = _text(compatdata / "version").strip()
    if not version:
        return None
    pattern = re.compile(r"^CURRENT_PREFIX_VERSION\s*=\s*[\"']" + re.escape(version) + r"[\"']", re.M)
    same = [build for build in builds if pattern.search(_text(build.script))]
    if not same:
        logger.info("No installed Proton makes prefixes of version %s", version)
    return newest(same)


class ProtonUse(NamedTuple):
    name: str  # as Steam shows it
    chosen: bool  # set for this game in Steam. False: the one the game ran with last


def shown_name(tool: str) -> str:
    """A tool as Steam's menu has it, from its folder or from Steam's settings: ``proton_9`` is ``Proton 9.0``."""
    if match := re.fullmatch(r"proton_(\d+)(?:_beta)?", tool.lower()):
        digits = match.group(1)
        major = 2 if digits[0] == "1" else 1  # proton_10 and proton_513: there never was a Proton 1
        return f"Proton {digits[:major]}.{digits[major:] or 0}"
    if tool.lower() in ("proton_experimental", "proton_hotfix"):
        return f"Proton {tool[7:].capitalize()}"
    name = re.sub(r"^Proton - ", "Proton ", re.sub(r" \(Beta\)$", "", tool))
    return re.sub(r"^GE-Proton(?=\d)", "GE-Proton ", name)


def used_by(tool: str, compatdata: Path) -> Optional[ProtonUse]:
    """The Proton of a game, or None when it has none, or never ran. Steam's default is not a guess for those:
    the game may be made for Linux. ``tool`` is what is set for the game in Steam, or "".
    """
    if tool:
        # A game can also be set to run without Proton.
        return None if tool.lower().startswith("steamlinuxruntime") else ProtonUse(shown_name(tool), True)
    # Proton notes folders of its own there, such as ".../Proton 9.0/files/share/fonts/".
    if match := re.search(r"/([^/\n]+)/(?:files|dist)/", _text(compatdata / "config_info")):
        return ProtonUse(shown_name(match.group(1)), False)
    version = _text(compatdata / "version").strip()
    if match := re.match(r"(\d+\.\d+)-", version):
        return ProtonUse(f"Proton {match.group(1)}", False)
    return ProtonUse(shown_name(version), False) if version else None


def choose(
    steam_root: Path,
    library_path: Path,
    app_id: str,
    compatdata: Path,
    say: Callable[[str], None],
) -> Tuple[Optional[ProtonBuild], str]:
    """The build for the game's prefix and why, or None when only the newest one is left.

    ``say`` gets a message when Steam is set to a tool that is not there.
    """
    builds = installed_builds(library_path, steam_root)
    if not is_flatpak_root(steam_root):
        builds += [build for folder in SYSTEM_TOOL_FOLDERS for build in custom_builds(folder)]

    def named(app: str, whose: str) -> Optional[ProtonBuild]:
        tool = configured_tool(steam_root, app)
        wanted = re.sub(r"_beta$", "", tool.lower())
        for build in builds if tool else []:
            if wanted in build.tool_names:
                return build
        if tool:
            say(f"Steam is set to use {tool} for {whose}, but no such Proton is installed. Trying another one.")
        return None

    build = named(app_id, "this game")
    if build is not None:
        return build, "Steam uses it for this game"
    build = _made_the_prefix(builds, compatdata)
    if build is not None:
        return build, "this game's prefix was made with it"
    build = named("0", "all other games")
    if build is not None:
        return build, "Steam uses it for all other games"
    return None, ""
