"""Which Proton runs the installer of a patch: the one of the game's own prefix, if possible."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import vdf

from vnpatchmanager import patch_execution, proton_builds
from vnpatchmanager.patch_execution import PatchExecutionEngine
from vnpatchmanager.steam_scanner import SteamScanner
from vnpatchmanager.types import UserNote

APP = "900001"


@pytest.fixture
def steam(tmp_path, monkeypatch):
    root = tmp_path / "Steam"
    common = root / "steamapps" / "common"
    game = common / "SampleVN"
    game.mkdir(parents=True)
    (game / "game.exe").write_bytes(b"MZ")
    source = tmp_path / "patches"
    source.mkdir()
    (source / "setup.exe").write_bytes(b"MZ")
    compatdata = root / "steamapps" / "compatdata" / APP
    compatdata.mkdir(parents=True)
    system_tools = tmp_path / "usr" / "compatibilitytools.d"
    monkeypatch.setattr(proton_builds, "SYSTEM_TOOL_FOLDERS", (system_tools,))
    monkeypatch.setattr(SteamScanner, "get_steam_root", staticmethod(lambda: root))
    monkeypatch.setattr(patch_execution, "PATCH_SOURCE_ROOT", tmp_path / "cache" / "patch-sources")

    def build(folder: Path, prefix_version: str = "", tool_name: str = "", install_path: str = ".") -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        # Also a shell script, so that it can run: the shell takes the line for an assignment.
        text = f'#!/bin/sh\nCURRENT_PREFIX_VERSION="{prefix_version}"\necho "$0" > "{tmp_path}/ran"\n'
        (folder / "proton").write_text(text + 'echo x > "$3/new.txt"\n')
        (folder / "proton").chmod(0o755)
        if tool_name:
            manifest = {"compatibilitytools": {"compat_tools": {tool_name: {"install_path": install_path}}}}
            (folder / "compatibilitytool.vdf").write_text(vdf.dumps(manifest))
        return folder

    def configure(**tools) -> None:
        mapping = {key.lstrip("_"): {"name": name, "config": "", "priority": "250"} for key, name in tools.items()}
        data = {"InstallConfigStore": {"Software": {"Valve": {"Steam": {"CompatToolMapping": mapping}}}}}
        (root / "config").mkdir(exist_ok=True)
        (root / "config" / "config.vdf").write_text(vdf.dumps(data))

    def apply(**record) -> tuple:
        logs: list = []
        data = {"steam_app_id": APP, "patch_source_dir": str(source), "actions": [
            {"type": "run_proton_executable", "source": "setup.exe", "args": ["{game_dir}"]},
        ]}
        entry = {"name": "Sample VN", "path": str(game), "library_path": str(root), "steam_app_id": APP, **record}
        assert PatchExecutionEngine.apply_patch(entry, data, MagicMock(config={"mode": "local"}), logs.append) is True
        used = Path((tmp_path / "ran").read_text().strip()).parent.name
        return used, next(line for line in logs if line.startswith("Running installer via")), logs

    return SimpleNamespace(root=root, common=common, tools=root / "compatibilitytools.d", system_tools=system_tools,
                           compatdata=compatdata, build=build, configure=configure, apply=apply)


@pytest.mark.parametrize("tool, folder", [
    ("proton_9", "Proton 9.0"), ("proton_9", "Proton 9.0 (Beta)"), ("proton_513", "Proton 5.13"),
    ("proton_10", "Proton 10.0"), ("proton_experimental", "Proton - Experimental"), ("proton_hotfix", "Proton Hotfix"),
    ("PROTON_9", "Proton 9.0"),
])
def test_the_tool_steam_uses_for_the_game_is_taken(steam, tool, folder):
    for name in ("Proton 11.0", "Proton 5.0", folder):
        steam.build(steam.common / name, "11.0-1")
    (steam.compatdata / "version").write_text("11.0-1\n")
    steam.configure(_900001=tool, _0="proton_5")
    before = (steam.root / "config" / "config.vdf").read_bytes()
    used, line, _logs = steam.apply()
    assert used == folder
    assert line == f"Running installer via {folder} (Steam uses it for this game)..."
    assert (steam.root / "config" / "config.vdf").read_bytes() == before


@pytest.mark.parametrize("place", ["tools", "system_tools"])
def test_a_custom_tool_is_found_by_the_name_in_its_manifest(steam, place):
    steam.build(steam.common / "Proton 9.0")
    steam.build(getattr(steam, place) / "my-folder", tool_name="Proton-Custom-1")
    steam.configure(_900001="Proton-Custom-1")
    assert steam.apply()[0] == "my-folder"


def test_a_manifest_beside_the_tool_says_where_it_is(steam, tmp_path):
    steam.build(tmp_path / "elsewhere" / "build")
    steam.tools.mkdir()
    manifest = {"compatibilitytools": {"compat_tools": {"Linked": {"install_path": str(tmp_path / "elsewhere/build")}}}}
    (steam.tools / "linked.vdf").write_text(vdf.dumps(manifest))
    steam.configure(_900001="Linked")
    assert steam.apply()[0] == "build"


def test_a_non_steam_game_uses_the_entry_of_its_shortcut(steam):
    for name in ("Proton 8.0", "Proton 9.0"):
        steam.build(steam.common / name)
    (steam.root / "steamapps" / "compatdata" / "3000000001").mkdir()
    steam.configure(_900001="proton_9", _3000000001="proton_8")
    assert steam.apply(is_non_steam=True, shortcut_app_id="3000000001")[0] == "Proton 8.0"


@pytest.mark.parametrize("tool", ["GE-Proton9-1", "steamlinuxruntime"])
def test_a_tool_that_is_not_installed_is_reported_and_the_prefix_decides(steam, tool):
    steam.build(steam.common / "Proton 8.0", "8.0-102")
    steam.build(steam.common / "Proton 9.0", "9.0-203")
    (steam.compatdata / "version").write_text("8.0-102\n")
    steam.configure(_900001=tool)
    used, line, logs = steam.apply()
    assert used == "Proton 8.0"
    assert "this game's prefix was made with it" in line
    (note,) = [text for text in logs if isinstance(text, UserNote) and "Steam is set" in text]
    assert note.startswith(f"Steam is set to use {tool} for this game, but no such Proton is installed.")


def test_the_prefix_comes_before_the_tool_for_all_other_games(steam):
    steam.build(steam.common / "Proton 8.0", "8.0-102")
    steam.build(steam.common / "Proton 9.0", "9.0-203")
    steam.build(steam.common / "Proton 10.0", "10.0-1")
    steam.configure(_0="proton_9", _900002="proton_10")
    used, line, _logs = steam.apply()
    assert (used, "for all other games" in line) == ("Proton 9.0", True)
    (steam.compatdata / "version").write_text("8.0-102\n")
    assert steam.apply()[0] == "Proton 8.0"


def test_the_prefix_names_the_build_even_after_an_update_of_it(steam):
    steam.build(steam.common / "Proton 9.0", "9.0-203")
    steam.build(steam.tools / "GE-Proton9-20", "9.0-203", tool_name="GE-Proton9-20")
    steam.build(steam.common / "Proton 10.0", "10.0-1")
    (steam.compatdata / "version").write_text("9.0-202\n")
    (steam.compatdata / "config_info").write_text(f"9.0-202\n{steam.tools}/GE-Proton9-20/files/share/fonts/\n")
    assert steam.apply()[0] == "GE-Proton9-20"


@pytest.mark.parametrize("content", [None, "", "{ damaged", '"InstallConfigStore" { "Software" "x" }'])
def test_without_any_setting_the_newest_is_taken(steam, content):
    for name in ("GE-Proton9-27", "GE-Proton10-4", "GE-Proton10-28"):
        steam.build(steam.tools / name)
    steam.build(steam.common / "Proton 9.0")
    (steam.root / "config").mkdir()
    if content is not None:
        (steam.root / "config" / "config.vdf").write_text(content)
    used, line, _logs = steam.apply()
    assert used == "GE-Proton10-28"
    assert "the newest one installed" in line


@pytest.mark.parametrize("names, expected", [
    (["GE-Proton10-9", "GE-Proton10-28", "GE-Proton9-99"], "GE-Proton10-28"),
    (["Proton 10.0", "GE-Proton10-28"], "Proton 10.0"),
    (["Proton 9.0", "Proton 10.0 (Beta)", "Proton Hotfix"], "Proton 10.0 (Beta)"),
    (["Proton - Experimental", "Proton 11.0"], "Proton - Experimental"),
    (["Proton 5.13", "Proton 5.0", "Proton 4.11"], "Proton 5.13"),
])
def test_the_order_of_versions(names, expected):
    builds = [proton_builds.ProtonBuild(name, Path(name) / "proton", frozenset()) for name in names]
    for order in (builds, builds[::-1]):
        assert proton_builds.newest(order).name == expected


def test_a_distributions_tool_is_not_taken_for_being_new(steam):
    steam.build(steam.common / "Proton 9.0")
    steam.build(steam.system_tools / "GE-Proton99-1")
    assert steam.apply()[0] == "Proton 9.0"
    assert json.loads((steam.common / "SampleVN" / ".patch_applied.json").read_text())["proton_action_ran"] is True
