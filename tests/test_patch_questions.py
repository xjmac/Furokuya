"""A patch that may be for several games is not offered as a normal patch; the user is asked."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from furokuya import ConfigManager, cli
from furokuya.ipc_service import IPCServer, FurokuyaService
from furokuya.patch_execution import PatchExecutionEngine
from furokuya.patch_repository import PatchRepository

SCANNER = "furokuya.steam_scanner.SteamScanner."
RED, BLUE = "900001", "900002"


@pytest.fixture
def library(tmp_path):
    """Two installed games that VNDB lists under one title."""
    names = {RED: "Sample VN Red", BLUE: "Sample VN Blue"}
    games = {app_id: {"name": name, "is_installed": True, "path": str(tmp_path / name)} for app_id, name in names.items()}
    with patch(SCANNER + "get_installed_games", side_effect=lambda: {k: dict(v) for k, v in games.items()}), \
            patch(SCANNER + "get_owned_games", side_effect=lambda: {k: dict(v) for k, v in games.items()}):
        yield games


@pytest.fixture
def root(tmp_path):
    folder = tmp_path / "patches"
    folder.mkdir()
    (tmp_path / "db.json").write_text(json.dumps({
        app_id: {"vn_title": "Sample VN", "has_18plus_en_patch": True, "is_vn": True} for app_id in (RED, BLUE)
    }), encoding="utf-8")
    return folder


def repository(root, **config):
    manager = SimpleNamespace(config={"mode": "local", "local_path": str(root), **config})
    return PatchRepository(manager, bundled_db_path=root.parent / "db.json")


def scanned(root, **config):
    repo = repository(root, **config)
    repo.refresh_patches()
    return repo


def test_a_patch_for_one_of_two_games_is_a_question(library, root):
    (root / "Sample VN Patch.zip").write_bytes(b"zip")
    repo = scanned(root)
    assert repo.available_patches == {}
    question, = repo.questions
    assert question["patch"] == str(root / "Sample VN Patch.zip")
    assert question["name"] == "Sample VN Patch.zip"
    assert question["candidates"] == [{"app_id": RED, "name": "Sample VN Red"}, {"app_id": BLUE, "name": "Sample VN Blue"}]
    assert repo.questions_for(BLUE) == [question]
    assert repo.questions_for("900003") == []


def test_no_question_when_only_one_of_them_is_installed(library, root):
    (root / "Sample VN Patch.zip").write_bytes(b"zip")
    del library[RED]
    repo = scanned(root)
    assert set(repo.available_patches) == {BLUE}
    assert repo.questions == []


# ------------------------------------------------ the daemon


@pytest.fixture
def service(library, root, tmp_path, temp_config_dir):
    """The daemon's service on the library above; applying a patch only notes its source."""
    manager = ConfigManager()
    manager.update_and_save({"mode": "local", "local_path": str(root)})
    daemon = FurokuyaService(manager)
    daemon.repo = PatchRepository(manager, bundled_db_path=root.parent / "db.json")
    daemon.steam_scanner = SimpleNamespace(
        get_installed_games=lambda: {k: dict(v) for k, v in library.items()},
        get_owned_games=lambda: {k: dict(v) for k, v in library.items()},
        get_steam_root=lambda: None,
    )
    daemon.vndb_scanner.bundled_db = json.loads((root.parent / "db.json").read_text())
    daemon.vndb_scanner.cache = {}
    for game in library.values():
        Path(game["path"]).mkdir()
    daemon.applied = []

    def apply(game, data, _config, log_callback, backup):
        daemon.applied.append((game["path"], data["actions"][0]["source"]))
        return True

    with patch.object(PatchExecutionEngine, "apply_patch", staticmethod(apply)):
        yield daemon


def test_the_daemon_names_the_archives_it_did_not_install(service, root):
    (root / "Sample VN Red").mkdir()
    for name in ("Main.zip", "Voice.zip"):
        (root / "Sample VN Red" / name).write_bytes(b"zip")
    result = service.apply_patch(RED, backup="full")
    assert result["success"] is True
    assert [source for _path, source in service.applied] == ["Main.zip"]
    assert len(result["notes"]) == 1 and "Voice.zip" in result["notes"][0]


# ------------------------------------------------ the window


@pytest.fixture
def asked(root):
    location = root / "Sample VN Patch.zip"
    location.write_bytes(b"zip")
    return str(location)


# ------------------------------------------------ the answer


def test_the_answer_holds_after_a_restart_and_can_be_changed(service, asked):
    repo = service.repo
    repo.refresh_patches()
    assert repo.choose_patch_game(asked, BLUE) is True
    assert set(repo.available_patches) == {BLUE}
    again = PatchRepository(ConfigManager(), bundled_db_path=repo.bundled_db_path)
    again.refresh_patches()
    assert set(again.available_patches) == {BLUE}
    assert again.questions_for(RED)[0]["answer"] == BLUE
    again.choose_patch_game(asked, RED)
    assert set(again.available_patches) == {RED}
    again.choose_patch_game(asked, "")
    assert again.available_patches == {}
    assert again.questions[0]["answer"] == ""


def test_the_answer_is_for_that_patch_and_not_for_its_name(service, root, asked):
    service.repo.refresh_patches()
    service.repo.choose_patch_game(asked, BLUE)
    (root / "aa").mkdir()
    (root / "aa" / "Sample VN Patch.zip").write_bytes(b"zip")
    service.repo.refresh_patches()
    assert [q["answer"] for q in service.repo.questions] == [BLUE, None]


def test_the_answer_ends_with_the_game(service, library, asked):
    repo = service.repo
    repo.refresh_patches()
    repo.choose_patch_game(asked, RED)
    del library[RED]
    repo.refresh_patches()
    assert repo.available_patches == {}  # it was not for Blue, so it is not given to Blue silently
    assert repo.questions_for(BLUE)[0]["answer"] is None


def test_the_answer_ends_when_the_volume_does_not_fit(service, library, root):
    location = root / "Sample VN Vol. 2.zip"
    location.write_bytes(b"zip")
    releases = [{"title": "Sample VN Vol. 2 - 18+ Patch"}]
    service.repo.bundled_db_path.write_text(json.dumps({
        app_id: {"vn_title": "Sample VN", "patch_releases": releases} for app_id in (RED, BLUE)
    }))
    repo = service.repo
    repo.refresh_patches()
    repo.choose_patch_game(str(location), RED)
    assert set(repo.available_patches) == {RED}
    library[RED]["name"] = "Sample VN Vol. 1"
    repo.refresh_patches()
    assert repo.available_patches == {}
    assert repo.questions_for(RED) == []


def test_none_of_them_holds_until_there_is_another_game(service, library, asked):
    repo = service.repo
    repo.refresh_patches()
    repo.choose_patch_game(asked, "")
    del library[BLUE]
    repo.refresh_patches()
    assert (repo.available_patches, repo.questions[0]["answer"]) == ({}, "")
    library[BLUE] = {"name": "Sample VN Blue", "is_installed": True, "path": "x"}
    library["900003"] = {"name": "Sample VN", "is_installed": True, "path": "y"}
    repo.refresh_patches()
    assert set(repo.available_patches) == set()
    assert repo.questions[0]["answer"] is None


def test_answers_of_the_window_and_the_daemon_do_not_overwrite_each_other(temp_config_dir):
    window, daemon = ConfigManager(), ConfigManager()
    assert daemon.remember_patch_choice("a.zip", {"app_id": RED, "asked": [RED, BLUE]})
    assert window.remember_patch_choice("b.zip", {"app_id": BLUE, "asked": [RED, BLUE]})
    assert window.update_and_save({"mode": "smb"})
    assert {k: v["app_id"] for k, v in ConfigManager().patch_choices().items()} == {"a.zip": RED, "b.zip": BLUE}
    assert set(daemon.patch_choices()) == {"a.zip", "b.zip"}


def test_a_damaged_answer_is_ignored(library, root):
    location = root / "Sample VN Patch.zip"
    location.write_bytes(b"zip")
    for damaged in ("x", {"app_id": 5}, {"app_id": "", "asked": 3}, None):
        repo = scanned(root, patch_choices={str(location): damaged})
        assert repo.available_patches == {} and repo.questions[0]["answer"] is None
    assert scanned(root, patch_choices="broken").available_patches == {}


# ------------------------------------------------ the question over the socket


def test_the_daemon_marks_refuses_and_stores(service, asked):
    listed = service.scan_games()
    for app_id in (RED, BLUE):
        assert listed[app_id]["has_local_patch"] is False
        assert listed[app_id]["patch_questions"][0]["patch"] == asked
    refused = service.apply_patch(RED)
    assert refused["success"] is False and refused["error_code"] == "patch_ambiguous"
    assert [c["app_id"] for c in refused["patch_questions"][0]["candidates"]] == [RED, BLUE]
    assert service.applied == []

    server = IPCServer(service, socket_path=Path("unused"))

    def call(**params):
        return server._dispatch_rpc(json.dumps({"id": 1, "method": "choose_patch_game", "params": params}))

    assert call(patch=asked, app_id=int(RED))["result"] == {"patch": asked, "app_id": RED, "saved": True}
    assert service.apply_patch(RED, backup="full")["success"] is True
    assert service.apply_patch(BLUE).get("error_code") is None  # answered: no patch for this one
    assert call(patch=asked, app_id=None)["result"]["app_id"] == ""
    for wrong in ({}, {"patch": "elsewhere", "app_id": RED}, {"patch": asked, "app_id": "5"}, {"patch": asked, "app_id": []}):
        assert "error" in call(**wrong)


def test_a_game_without_a_question_has_no_such_field(service):
    assert "patch_questions" not in service.scan_games()[RED]


# ------------------------------------------------ one bad game


def test_one_bad_game_does_not_hide_the_others(service, library, capsys):
    real = PatchExecutionEngine.get_patch_status

    def status(path, *args):
        if str(path) == library[RED]["path"]:
            raise RuntimeError("cannot be read")
        return real(path, *args)

    with patch.object(PatchExecutionEngine, "get_patch_status", staticmethod(status)):
        assert set(service.scan_games()) == {BLUE}
        with patch("furokuya.vndb_scanner.VNDBScanner.get_cached_vns", return_value=service.vndb_scanner.bundled_db):
            cli.cmd_list_games(None)
    assert "Sample VN Blue" in capsys.readouterr().out
