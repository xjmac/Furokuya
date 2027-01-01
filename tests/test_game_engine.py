"""The engine of a game and the Proton it runs with. Both are only read."""

import pytest
import vdf

from tests._games import APP_ID
from furokuya import game_engine
from furokuya.game_engine import engine_in
from furokuya.proton_builds import ProtonUse, configured_tool, shown_name, used_by


def put(folder, *names, start=b""):
    for name in names:
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(start + b"rest")


# ------------------------------------------------------------ the engine, from the files


@pytest.mark.parametrize("name, start, engine", [
    ("data.xp3", b"", "KiriKiri"),
    ("DATA.XP3", b"", "KiriKiri"),
    ("sample.hcb", b"", "FVP"),
    ("data.hfa", b"", "HuneX"),
    ("Scene.pck", b"", "SiglusEngine"),
    ("RealLive.exe", b"MZ", "RealLive"),
    ("UnityPlayer.dll", b"MZ", "Unity"),
    ("Sample_Data/globalgamemanagers", b"", "Unity"),
    ("renpy/common/x.rpy", b"", "Ren'Py"),
    ("data01.arc", b"BURIKO ARC20", "BGI/Ethornell"),
    ("data01.arc", b"PackFile    ", "BGI/Ethornell"),
    ("scenario.arc", b"MajiroArcV3.000\0", "Majiro"),
    ("scene.int", b"KIF\0", "CatSystem2"),
    ("Script.pac", b"PAC\0", "NeXAS"),
    ("cg.pak", b"NEKOPACK4A", "NekoSDK"),
    ("root.pfs", b"pf8", "Artemis Engine"),
    ("pac/bn.ypf", b"YPF\0", "YU-RIS"),
    ("GameData/data1.xp3", b"", "KiriKiri"),
    ("data/tyrano/tyrano.js", b"", "TyranoScript"),
    # An ending that several engines have says nothing alone.
    ("data.arc", b"other", ""),
    ("data.pac", b"PAC ", ""),
    ("data.int", b"other", ""),
    ("game.exe", b"MZ", ""),
    ("a/b/c/data.xp3", b"", ""),
])
def test_the_files_name_the_engine(tmp_path, name, start, engine):
    put(tmp_path, name, start=start)
    assert engine_in(tmp_path) == engine


def test_files_of_two_engines_name_none(tmp_path):
    put(tmp_path, "data.xp3", "renpy/x.rpy")
    assert engine_in(tmp_path) == ""


@pytest.mark.parametrize("folder", [None, "", "/nowhere/at/all"])
def test_no_folder_no_engine(folder):
    assert engine_in(folder) == ""


def test_a_folder_that_cannot_be_read_names_none(tmp_path, monkeypatch):
    put(tmp_path, "data.xp3")
    monkeypatch.setattr(game_engine.os, "scandir", lambda _path: (_ for _ in ()).throw(PermissionError("no")))
    assert engine_in(tmp_path) == ""


def test_only_some_files_of_an_ending_are_read(tmp_path, monkeypatch):
    put(tmp_path, *(f"{number}.arc" for number in range(20)))
    read = []
    monkeypatch.setattr(game_engine, "_beginning", lambda path: read.append(path) or b"")
    assert engine_in(tmp_path) == "" and len(read) == game_engine._MOST_READ


# ------------------------------------------------------------ the Proton


@pytest.mark.parametrize("tool, name", [
    ("proton_9", "Proton 9.0"), ("proton_10", "Proton 10.0"), ("proton_63", "Proton 6.3"), ("proton_513", "Proton 5.13"),
    ("proton_8_beta", "Proton 8.0"), ("proton_experimental", "Proton Experimental"), ("proton_hotfix", "Proton Hotfix"),
    ("Proton 9.0 (Beta)", "Proton 9.0"), ("Proton - Experimental", "Proton Experimental"),
    ("GE-Proton10-34", "GE-Proton 10-34"), ("proton-cachyos", "proton-cachyos"),
])
def test_the_name_steam_shows(tool, name):
    assert shown_name(tool) == name


@pytest.fixture
def steam(tmp_path):
    root = tmp_path / "Steam"
    prefix = root / "steamapps" / "compatdata" / APP_ID
    prefix.mkdir(parents=True)
    (root / "config").mkdir()

    def configure(**tools):
        mapping = {key.lstrip("_"): {"name": name} for key, name in tools.items()}
        data = {"InstallConfigStore": {"Software": {"Valve": {"Steam": {"CompatToolMapping": mapping}}}}}
        (root / "config" / "config.vdf").write_text(vdf.dumps(data))

    root_and = (root, prefix, configure)
    return root_and


INFO = "GE-Proton10-34\n/home/deck/.steam/root/compatibilitytools.d/GE-Proton10-34/files/share/fonts/\n"


def test_the_one_set_for_the_game_goes_first(steam):
    root, prefix, configure = steam
    (prefix / "config_info").write_text(INFO)
    configure(_900001="proton_9", _0="proton_experimental")
    assert used_by(configured_tool(root, APP_ID), prefix) == ProtonUse("Proton 9.0", True)


@pytest.mark.parametrize("info, version, name", [
    (INFO, "", "GE-Proton 10-34"),
    ("9.0-203\n/mnt/example/steamapps/common/Proton 9.0 (Beta)/files/share/fonts/\n", "9.0-203\n", "Proton 9.0"),
    ("", "8.0-105\n", "Proton 8.0"),
    ("", "GE-Proton9-1\n", "GE-Proton 9-1"),
])
def test_else_the_one_the_game_ran_with_last(steam, info, version, name):
    root, prefix, configure = steam
    configure(_0="proton_experimental")
    (prefix / "config_info").write_text(info)
    (prefix / "version").write_text(version)
    assert used_by(configured_tool(root, APP_ID), prefix) == ProtonUse(name, False)


def test_a_game_that_never_ran_has_none(steam):
    root, prefix, configure = steam
    configure(_0="proton_experimental")  # the game may be one for Linux
    assert used_by(configured_tool(root, APP_ID), prefix) is None


def test_a_game_set_to_run_without_proton_has_none(steam):
    root, prefix, configure = steam
    (prefix / "config_info").write_text(INFO)
    configure(_900001="steamlinuxruntime_sniper")
    assert used_by(configured_tool(root, APP_ID), prefix) is None
