"""The engine and the Proton version on the page of a game, read from its files and from Steam's."""

from types import SimpleNamespace

import pytest
import vdf

from furokuya import steam_guard
from furokuya.proton_builds import ProtonUse
from furokuya.qt import how_it_runs
from furokuya.qt.how_it_runs import Running
from tests.qt.helpers import wait_until
from tests.qt.test_game_page import ONE, SHORTCUT, host, show  # noqa: F401  (fixture)

READ = how_it_runs.read  # the fixture of the page replaces it


@pytest.fixture
def steam(tmp_path):
    """A Steam with a Proton prefix for both games, and the folder of a KiriKiri game."""
    root = tmp_path / "Steam"
    for app_id, build in ((ONE, "GE-Proton10-34"), (SHORTCUT, "GE-Proton9-1")):
        prefix = root / "steamapps" / "compatdata" / app_id
        prefix.mkdir(parents=True)
        (prefix / "version").write_text(f"{build}\n")
    (root / "config").mkdir()
    folder = tmp_path / "game"
    folder.mkdir()
    (folder / "data.xp3").write_bytes(b"XP3")

    def choose(app_id, tool):
        tools = {"InstallConfigStore": {"Software": {"Valve": {"Steam": {"CompatToolMapping": {app_id: {"name": tool}}}}}}}
        (root / "config" / "config.vdf").write_text(vdf.dumps(tools))

    app = SimpleNamespace(steam_scanner=SimpleNamespace(get_steam_root=lambda: root))
    game = {"steam_app_id": ONE, "name": "Sample VN", "path": str(folder), "library_path": str(root), "is_installed": True}
    return SimpleNamespace(root=root, app=app, game=game, choose=choose)


def own(steam):
    return {**steam.game, "steam_app_id": SHORTCUT, "is_non_steam": True, "shortcut_app_id": int(SHORTCUT)}


def test_the_files_and_steam_are_read_and_nothing_is_changed(steam):
    steam.choose(ONE, "proton_9")
    before = sorted((path, path.stat().st_mtime_ns) for path in steam.root.rglob("*"))
    running = READ(steam.app, ONE, steam.game, False)
    assert (running.engine, running.proton, running.waiting) == ("KiriKiri", ProtonUse("Proton 9.0", True), None)
    assert sorted((path, path.stat().st_mtime_ns) for path in steam.root.rglob("*")) == before


def test_a_game_of_the_user_has_the_prefix_of_its_shortcut(steam):
    place = how_it_runs.place_of(steam.app, SHORTCUT, own(steam))
    assert (place.app_id, place.compatdata) == (SHORTCUT, steam.root / "steamapps" / "compatdata" / SHORTCUT)
    assert READ(steam.app, SHORTCUT, own(steam), False).proton == ProtonUse("GE-Proton 9-1", False)


def test_the_proton_that_waits_for_steam_to_close_is_named(steam, monkeypatch):
    monkeypatch.setattr(steam_guard, "pending_proton", {ONE: "proton_9"}.get)
    assert READ(steam.app, ONE, steam.game, False).waiting == "Proton 9.0"


def test_without_steam_the_engine_is_still_known(steam):
    steam.app.steam_scanner.get_steam_root = lambda: None
    assert READ(steam.app, ONE, steam.game, False) == Running("KiriKiri")
    assert READ(steam.app, ONE, steam.game, True) == Running()  # VNDB names it, so the files are not looked at


@pytest.mark.parametrize("app_id, vn, engine", [
    (ONE, {"engine": "Unity"}, "Unity"),
    (ONE, {"engine": None, "usual_engine": "Unity"}, "KiriKiri"),
    (SHORTCUT, {"engine": "Unity"}, "KiriKiri"),  # the release on Steam may be another edition
])
def test_the_steam_release_goes_before_the_files_and_other_releases_after_them(
    host, steam, monkeypatch, app_id, vn, engine,  # noqa: F811
):
    monkeypatch.setattr(how_it_runs, "read", READ)
    monkeypatch.setattr(host.steam_scanner, "get_steam_root", lambda: steam.root)
    host._all_supported_games[app_id].update(path=steam.game["path"], library_path=str(steam.root))
    page = show(host, app_id, vn_info=vn)
    wait_until(lambda: page.engine() == engine and page._running.proton is not None)
    assert page.view.value("runs").startswith(f"{engine} engine. Last ran with GE-Proton ")


def test_a_game_that_is_not_installed_shows_what_vndb_knows(host):  # noqa: F811
    page = show(host, ONE, vn_info={"usual_engine": "Unity"}, is_installed=False)
    assert page.view.value("runs") == "Unity engine."
