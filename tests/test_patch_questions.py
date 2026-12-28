"""A patch that may be for several games is not offered as a normal patch; the user is asked."""

import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from furokuya import ConfigManager, FurokuyaApp, cli
from furokuya.controller_manager import ACTION_BACK, ACTION_DOWN, ACTION_RIGHT, ACTION_SELECT, ACTION_UP
from furokuya.gui import furoko, patch_question
from furokuya.gui.scroll_focus import is_in_view
from furokuya.ipc_service import IPCServer, FurokuyaService
from furokuya.patch_execution import PatchExecutionEngine
from furokuya.patch_repository import PatchRepository
from furokuya.scan_status import ScanStatus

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

    def apply(game, data, _config, log_callback, full_backup):
        daemon.applied.append((game["path"], data["actions"][0]["source"]))
        return True

    with patch.object(PatchExecutionEngine, "apply_patch", staticmethod(apply)):
        yield daemon


def test_the_daemon_names_the_archives_it_did_not_install(service, root):
    (root / "Sample VN Red").mkdir()
    for name in ("Main.zip", "Voice.zip"):
        (root / "Sample VN Red" / name).write_bytes(b"zip")
    result = service.apply_patch(RED, full_backup=True)
    assert result["success"] is True
    assert [source for _path, source in service.applied] == ["Main.zip"]
    assert len(result["notes"]) == 1 and "Voice.zip" in result["notes"][0]


# ------------------------------------------------ the window


@pytest.fixture
def app(service):
    with patch.object(FurokuyaApp, "refresh_data"):
        window = FurokuyaApp()
    window.withdraw()
    window.repo = service.repo
    window.service = service
    yield window
    try:
        window.destroy()
    except Exception:
        pass


def pump(app, done, seconds=30.0):
    end = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < end, "timed out"
        app._process_gui_queue()
        app.update()
        time.sleep(0.01)


def open_page(app, library, app_id):
    app.repo.refresh_patches()
    app._all_supported_games = app._build_supported_games({k: dict(v) for k, v in library.items()})
    game = app._all_supported_games[app_id]
    return app._open_game_page(app_id, game, game["status_info"])


def test_the_page_names_the_archives_before_applying(app, library, root):
    (root / "Sample VN Red").mkdir()
    for name in ("Main.zip", "Voice.zip"):
        (root / "Sample VN Red" / name).write_bytes(b"zip")
    page = open_page(app, library, RED)
    assert any("Voice.zip" in line.label.cget("text") for line in page._lines.winfo_children())
    assert open_page(app, library, BLUE)._lines.winfo_children() == []


@pytest.fixture
def asked(root):
    location = root / "Sample VN Patch.zip"
    location.write_bytes(b"zip")
    return str(location)


def test_the_window_asks_with_a_pad_and_remembers(app, library, asked):
    page = open_page(app, library, RED)
    assert page._strip.word.cget("text") == "Is this your patch?"
    assert page._pose() == furoko.QUESTION
    assert page._action_buttons[page._focused_btn_idx].cget("text") == "Choose the game"
    app._handle_controller_action(ACTION_SELECT)
    choice = page._confirm
    assert choice.names == ["Sample VN Red", "Sample VN Blue", "None of these games"]
    assert page.hints() == [("A", "Choose"), ("B", "Cancel")]
    app._handle_controller_action(ACTION_RIGHT)  # the first one is the game of this page
    app._handle_controller_action(ACTION_SELECT)
    pump(app, lambda: not app._scan_running and "Your choice is saved." in app.lbl_status.cget("text"))

    assert set(app.repo.available_patches) == {BLUE}
    assert app._all_supported_games[BLUE]["status_info"]["status_word"] == "Ready"
    assert app._game_page._pose() is None
    # The open page is redrawn, and the answer can be changed there.
    assert "Change patch's game" in [button.cget("text") for button in app._game_page._action_buttons]
    assert set(scanned_again(app).available_patches) == {BLUE}


def test_cancel_leaves_the_question_open(app, library, asked):
    open_page(app, library, RED)
    patch_question.ask(app, app.repo.questions[0])
    page = app._game_page
    place = page._scroll._parent_frame.winfo_manager  # a scrolled frame is in a canvas itself
    assert page.confirming and not place()
    app._handle_controller_action(ACTION_BACK)
    assert not page.confirming and place()  # the page is as it was
    assert page._strip.word.cget("text") == "Is this your patch?"
    assert app.repo.questions[0]["answer"] is None


def test_the_question_waits_while_a_scan_runs(app, library, asked):
    open_page(app, library, RED)
    app._scan_running = True
    patch_question.ask(app, app.repo.questions[0])
    assert not app._game_page.confirming
    assert "scanning" in app.lbl_status.cget("text")
    app._scan_running = False


def test_many_games_scroll_and_equal_names_can_be_told_apart(app, library, asked):
    app.deiconify()
    app.geometry("1000x610")
    app.update()
    page = open_page(app, library, RED)
    names = ["Sample VN", "Sample VN"] + [f"Tale {n}" for n in range(10)]
    candidates = [{"app_id": str(n), "name": name} for n, name in enumerate(names)]
    patch_question.ask(app, {"patch": "x", "name": "x.zip", "candidates": candidates, "answer": None})
    choice = page._confirm
    assert choice.names[:2] == ["Sample VN (App 0)", "Sample VN (App 1)"] and len(choice.cards) == len(names) + 1
    app.update()
    assert not is_in_view(choice.frame, choice.cards[-1])
    for _ in range(20):
        app._handle_controller_action(ACTION_DOWN)
    for _ in range(3):
        app._handle_controller_action(ACTION_RIGHT)
    assert choice.focus_index == len(names) + 1 and is_in_view(choice.frame, choice.cards[-1])
    for _ in range(20):
        app._handle_controller_action(ACTION_UP)
    app._handle_controller_action(ACTION_SELECT)  # the button in the strip: Cancel
    assert not page.confirming and choice.closed


# ------------------------------------------------ the answer


def scanned_again(app):
    """A new process: the settings are read from the file."""
    repo = PatchRepository(ConfigManager(), bundled_db_path=app.repo.bundled_db_path)
    repo.refresh_patches()
    return repo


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
    assert service.apply_patch(RED, full_backup=True)["success"] is True
    assert service.apply_patch(BLUE).get("error_code") is None  # answered: no patch for this one
    assert call(patch=asked, app_id=None)["result"]["app_id"] == ""
    for wrong in ({}, {"patch": "elsewhere", "app_id": RED}, {"patch": asked, "app_id": "5"}, {"patch": asked, "app_id": []}):
        assert "error" in call(**wrong)


def test_a_game_without_a_question_has_no_such_field(service):
    assert "patch_questions" not in service.scan_games()[RED]


# ------------------------------------------------ one bad game


@pytest.fixture
def broken_red(library):
    """Reading the state of one game fails."""
    real = PatchExecutionEngine.get_patch_status

    def status(path, *args):
        if str(path) == library[RED]["path"]:
            raise RuntimeError("cannot be read")
        return real(path, *args)

    with patch.object(PatchExecutionEngine, "get_patch_status", staticmethod(status)):
        yield


def test_one_bad_game_does_not_hide_the_others(service, app, library, broken_red, capsys):
    assert set(service.scan_games()) == {BLUE}
    assert set(app._build_supported_games({k: dict(v) for k, v in library.items()})) == {BLUE}
    with patch("furokuya.vndb_scanner.VNDBScanner.get_cached_vns", return_value=service.vndb_scanner.bundled_db):
        cli.cmd_list_games(None)
    assert "Sample VN Blue" in capsys.readouterr().out


def test_the_footer_keeps_the_note_while_the_window_changes(app, library, asked):
    app.deiconify()
    app.geometry("1280x800")
    open_page(app, library, RED)
    for size in ("1200x800", "1280x800"):
        app.geometry(size)
        end = time.monotonic() + 0.5
        pump(app, lambda: time.monotonic() > end)
    app._apply_filters_and_render()
    assert app.lbl_status.cget("text") == "1 patch fits more than one game. Open the game to choose."
    line = app._game_page._strip.lines[0]
    assert line.cget("text") == "Sample VN Patch.zip fits this game and one more."
    assert line.winfo_reqwidth() <= line.master.winfo_width()


def test_the_footer_counts_only_patches_for_games_in_the_list(app, library, root, asked):
    database = json.loads((root.parent / "db.json").read_text())
    for app_id in ("900003", "900004"):
        database[app_id] = {"vn_title": "Other Tale", "has_18plus_en_patch": True, "is_vn": True}
    (root.parent / "db.json").write_text(json.dumps(database), encoding="utf-8")
    (root / "Other Tale Patch.zip").write_bytes(b"zip")
    open_page(app, library, RED)
    assert len(app.repo.questions) == 2
    app._apply_filters_and_render()
    assert app.lbl_status.cget("text") == "1 patch fits more than one game. Open the game to choose."

    Path(asked).unlink()
    open_page(app, library, RED)
    assert len(app.repo.questions) == 1
    for show in (app._apply_filters_and_render, app._show_scan_note):
        show()
        assert app.lbl_status.cget("text") == ""


@pytest.mark.parametrize(
    "fits, line",
    [
        ([1], "1 patch may be for a game in your list. Open the game to answer."),
        ([1, 2], "2 patches may be for a game in your list. Open the game to answer."),
        ([2, 3], "2 patches fit more than one game. Open the game to choose."),
    ],
)
def test_the_footer_says_more_than_one_game_only_when_it_is_so(fits, line):
    questions = [
        {"patch": f"p{n}", "name": f"p{n}", "answer": None,
         "candidates": [{"app_id": f"90000{i}", "name": f"Sample VN {i}"} for i in range(count)]}
        for n, count in enumerate(fits)
    ]
    repo = SimpleNamespace(scan_status=ScanStatus("complete"), questions=questions, available_patches={})
    assert patch_question.scan_note(repo) == line


def test_the_footer_for_a_lone_later_volume(app, library, root, asked):
    Path(asked).unlink()
    database = {RED: {"vn_title": "Sample VN 2", "has_18plus_en_patch": True, "is_vn": True}}
    (root.parent / "db.json").write_text(json.dumps(database), encoding="utf-8")
    library[RED]["name"] = "Sample VN 2"
    (root / "Sample VN.part2.rar").write_bytes(b"rar")
    open_page(app, library, RED)
    (question,) = app.repo.questions
    assert len(question["candidates"]) == 1
    app._show_scan_note()
    assert app.lbl_status.cget("text") == "1 patch may be for a game in your list. Open the game to answer."
