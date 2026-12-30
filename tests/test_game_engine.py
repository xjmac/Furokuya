"""The engine of a game and the Proton it runs with, as its page shows them. Both are only read."""

import pytest
import vdf

from tests._window import APP_ID, make_game, open_window, pump, texts
from furokuya import game_engine
from furokuya.game_engine import engine_in
from furokuya.gui.status import how_it_runs
from furokuya.gui.views.game_detail_view import Running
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


@pytest.mark.parametrize("engine, proton, text", [
    ("KiriKiri", ProtonUse("Proton 9.0", False), "KiriKiri engine. Last ran with Proton 9.0."),
    ("SiglusEngine", None, "SiglusEngine."),
    ("", ProtonUse("GE-Proton 10-34", True), "Runs with GE-Proton 10-34, set by you."),
    ("", None, ""),
])
def test_what_is_not_known_is_left_out(engine, proton, text):
    assert how_it_runs(engine, proton) == text


# ------------------------------------------------------------ the page


@pytest.fixture
def app(temp_config_dir):
    with open_window() as window:
        yield window


def open_page(app, tmp_path, vn_info=None, **more):
    game = {**make_game(tmp_path, vn_info=vn_info or {}), **more}
    put(tmp_path / f"game_{APP_ID}", "data.xp3")
    page = app._open_game_page(APP_ID, game, game["status_info"])
    pump(app, page.running_looked_up.is_set)
    return page


def test_the_page_shows_both(app, tmp_path, steam):
    root, _prefix, configure = steam
    configure(_900001="GE-Proton10-34")
    app.steam_scanner.get_steam_root = lambda: root
    before = sorted((path, path.stat().st_mtime_ns) for path in root.rglob("*"))
    page = open_page(app, tmp_path, library_path=str(root))
    assert "KiriKiri engine. Runs with GE-Proton 10-34, set by you." in texts(page)
    page._toggle_details()
    assert {"Engine", "KiriKiri", "Proton", "GE-Proton 10-34, set by you"} <= set(texts(page))
    assert sorted((path, path.stat().st_mtime_ns) for path in root.rglob("*")) == before


def test_a_non_steam_game_has_the_prefix_of_its_shortcut(app, tmp_path, steam):
    root, prefix, _configure = steam
    (prefix / "config_info").write_text(INFO)
    app.steam_scanner.get_steam_root = lambda: root
    # Its files are those of this copy; the release on Steam may be another edition.
    page = open_page(app, tmp_path, {"engine": "Unity"}, is_non_steam=True, shortcut_app_id=APP_ID)
    assert "KiriKiri engine. Last ran with GE-Proton 10-34." in texts(page)


@pytest.mark.parametrize("vn_info, engine", [
    ({"engine": "Unity"}, "Unity"),
    ({"engine": None, "usual_engine": "Unity"}, "KiriKiri"),
])
def test_the_steam_release_goes_before_the_files_and_other_releases_after_them(app, tmp_path, vn_info, engine):
    assert f"{engine} engine." in texts(open_page(app, tmp_path, vn_info))


def test_a_game_that_is_not_installed_shows_what_vndb_knows(app, tmp_path):
    game = make_game(tmp_path, vn_info={"engine": "Unity"}, is_installed=False)
    page = app._open_game_page(APP_ID, game, game["status_info"])
    assert "Unity engine." in texts(page)


def test_nothing_known_shows_nothing(app, tmp_path):
    game = make_game(tmp_path)
    page = app._open_game_page(APP_ID, game, game["status_info"])
    pump(app, page.running_looked_up.is_set)
    assert not any(word in text for text in texts(page) for word in ("engine", "Runs with", "Last ran"))


def test_an_open_question_is_not_disturbed(app, tmp_path):
    game = make_game(tmp_path, word="Patched", has_clean_backup=True)
    page = app._open_game_page(APP_ID, game, game["status_info"])
    pump(app, page.running_looked_up.is_set)
    page._ask_restore()
    page._show_how_it_runs(Running("KiriKiri"))
    assert "KiriKiri engine." not in texts(page)
    page._confirm.close()
    page._confirm_closed()
    pump(app, lambda: "KiriKiri engine." in texts(page))
