"""Another Proton version for a game: in Steam's file while Steam is closed, through the Steam that runs, or later."""

import json
import os
import re
import threading
import time
from unittest.mock import MagicMock

import pytest
import vdf

from tests._window import APP_ID, footer, make_game, only_dialog, open_window, pump, texts
from tests.test_steam_live import Debugger, steam as running_steam  # noqa: F401
from furokuya import steam_compat, steam_guard, steam_live
from furokuya.exceptions import SteamFileError, SteamLiveError, SteamRunningError
from furokuya.gui import proton_choice
from furokuya.gui.dialogs import open_dialogs, open_overlays
from furokuya.steam_compat import Setting

OTHER = "900002"


def config(mapping=None, **more):
    steam = {"AutoUpdateWindowEnabled": "0", **more}
    if mapping is not None:
        steam["CompatToolMapping"] = {key: {"name": name, "config": "", "priority": "250"} for key, name in mapping.items()}
    return vdf.dumps({"InstallConfigStore": {"Software": {"Valve": {"Steam": steam}}, "Music": {"path": 'a "b" \\ c'}}}, pretty=True)


def add_build(root, name, tool=""):
    folder = root / ("compatibilitytools.d" if tool else "steamapps/common") / name
    folder.mkdir(parents=True)
    (folder / "proton").write_text("#!/bin/sh\n")
    (folder / "proton").chmod(0o755)
    if tool:
        (folder / "compatibilitytool.vdf").write_text(
            vdf.dumps({"compatibilitytools": {"compat_tools": {tool: {"install_path": ".", "display_name": tool}}}})
        )


@pytest.fixture
def root(tmp_path, monkeypatch, temp_config_dir):
    folder = tmp_path / "Steam"
    (folder / "config").mkdir(parents=True)
    (folder / "steamapps" / "compatdata" / APP_ID).mkdir(parents=True)
    add_build(folder, "Proton 9.0 (Beta)")
    add_build(folder, "Proton - Experimental")
    add_build(folder, "GE-Proton10-34", "GE-Proton10-34")
    (folder / "config" / "config.vdf").write_text(config({"0": "proton_experimental"}))
    monkeypatch.setattr(steam_compat, "SYSTEM_TOOL_FOLDERS", ())
    monkeypatch.setenv("FUROKUYA_SHARE_DIR", str(tmp_path / "share"))
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: False)
    return folder


def mapping(root):
    data = vdf.loads((root / "config" / "config.vdf").read_text())
    return {key: tool["name"] for key, tool in
            data["InstallConfigStore"]["Software"]["Valve"]["Steam"].get("CompatToolMapping", {}).items()}


def user_sets(root, tools):
    """As in Steam itself, later than anything Furokuya did."""
    path = root / "config" / "config.vdf"
    path.write_text(config(tools))
    os.utime(path, (time.time() + 60, time.time() + 60))


# ------------------------------------------------------------ the versions


def test_the_installed_versions_with_the_names_steam_uses(root):
    assert steam_compat.tools(root) == [
        ("proton_experimental", "Proton Experimental"), ("GE-Proton10-34", "GE-Proton 10-34"), ("proton_9", "Proton 9.0"),
    ]


# ------------------------------------------------------------ Steam is closed


def test_a_change_and_its_undo(root):
    before = (root / "config" / "config.vdf").read_text()
    assert steam_compat.setting(root, APP_ID) == Setting("", None)
    steam_compat.write(root, APP_ID, "GE-Proton10-34")
    assert mapping(root) == {"0": "proton_experimental", APP_ID: "GE-Proton10-34"}
    assert steam_compat.setting(root, APP_ID) == Setting("GE-Proton10-34", "")
    assert [path.read_text() for path in (root / "config").glob("*.bak")] == [before]
    steam_compat.write(root, APP_ID, "proton_9")
    assert steam_compat.setting(root, APP_ID) == Setting("proton_9", "")  # what was there before the first change
    steam_compat.write(root, APP_ID, "")
    assert (root / "config" / "config.vdf").read_text() == before
    assert steam_compat.setting(root, APP_ID) == Setting("", None)


def test_undo_goes_back_to_what_the_user_had_set(root):
    (root / "config" / "config.vdf").write_text(config({APP_ID: "proton_9", OTHER: "proton_8"}))
    steam_compat.write(root, APP_ID, "GE-Proton10-34")
    assert steam_compat.setting(root, APP_ID).undo == "proton_9" and mapping(root)[OTHER] == "proton_8"


def test_a_later_change_in_steam_is_not_undone(root):
    steam_compat.write(root, APP_ID, "GE-Proton10-34")
    user_sets(root, {APP_ID: "proton_8"})
    assert steam_compat.setting(root, APP_ID) == Setting("proton_8", None)
    steam_compat.write(root, APP_ID, "proton_9")
    assert steam_compat.setting(root, APP_ID).undo == "proton_8"


def test_what_else_an_entry_holds_stays(root):
    path = root / "config" / "config.vdf"
    path.write_text(config({APP_ID: "proton_9"}).replace('"priority" "250"', '"priority" "250"\n"Extra" "1"'))
    steam_compat.write(root, APP_ID, "GE-Proton10-34")
    steam = vdf.loads(path.read_text())["InstallConfigStore"]["Software"]["Valve"]["Steam"]
    assert steam["CompatToolMapping"][APP_ID] == {"name": "GE-Proton10-34", "config": "", "priority": "250", "Extra": "1"}


def test_a_steam_without_any_choice_gets_the_section(root):
    (root / "config" / "config.vdf").write_text(config())
    steam_compat.write(root, APP_ID, "proton_9")
    assert mapping(root) == {APP_ID: "proton_9"}


@pytest.mark.parametrize("content", [
    b"", b"not { vdf", b'"InstallConfigStore" { "Other" "1" }',
    config({}).replace('"AutoUpdateWindowEnabled"', '"X" "1"\n"X" "2"\n"AutoUpdateWindowEnabled"').encode(),
    config({}).encode().replace(b"AutoUpdate", b"\xff\xfe"),
])
def test_a_file_that_would_not_survive_is_left_alone(root, content):
    path = root / "config" / "config.vdf"
    path.write_bytes(content)
    with pytest.raises(SteamFileError):
        steam_compat.write(root, APP_ID, "proton_9")
    assert path.read_bytes() == content and not list(path.parent.glob("*.bak"))
    assert steam_compat.setting(root, APP_ID).undo is None


def test_nothing_is_written_while_steam_runs(root, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    before = (root / "config" / "config.vdf").read_text()
    with pytest.raises(SteamRunningError):
        steam_compat.write(root, APP_ID, "proton_9")
    assert (root / "config" / "config.vdf").read_text() == before


@pytest.mark.parametrize("notes", ["", "[]", '{"900001": 5}', '{"900001": {"set": 1, "before": "", "at": 0}}'])
def test_damaged_notes_are_no_reason_to_fail(root, tmp_path, notes):
    (tmp_path / "share").mkdir(exist_ok=True)
    (tmp_path / "share" / steam_compat.NOTES_FILE).write_text(notes)
    assert steam_compat.setting(root, APP_ID) == Setting("", None)
    steam_compat.write(root, APP_ID, "proton_9")
    assert steam_compat.setting(root, APP_ID) == Setting("proton_9", "")


# ------------------------------------------------------------ it waits for Steam to close


def change(tool, app_id=APP_ID):
    return {"kind": "proton_version", "app_id": app_id, "tool": tool, "app_name": "Sample VN"}


def test_the_last_choice_waits_and_is_applied(root):
    for tool in ("proton_9", "GE-Proton10-34"):
        steam_guard.queue_change(change(tool), steam_root=root)
    steam_guard.queue_change(change("proton_9", OTHER), steam_root=root)
    assert steam_guard.pending_proton(APP_ID) == "GE-Proton10-34" and len(steam_guard.load_pending()) == 2
    summary = steam_guard.apply_pending_changes(steam_root=root)
    assert [item["change"] for item in summary["applied"]] == [
        "Set the Proton version of 'Sample VN' to GE-Proton 10-34", "Set the Proton version of 'Sample VN' to Proton 9.0",
    ]
    assert mapping(root) == {"0": "proton_experimental", APP_ID: "GE-Proton10-34", OTHER: "proton_9"}
    assert steam_compat.setting(root, APP_ID).undo == "" and steam_guard.pending_proton(APP_ID) is None


@pytest.mark.parametrize("wrong", [{"app_id": "x"}, {"tool": None}, {"app_name": ""}])
def test_a_change_that_says_too_little_is_refused(root, wrong):
    with pytest.raises(ValueError):
        steam_guard.queue_change({**change("proton_9"), **wrong}, steam_root=root)


# ------------------------------------------------------------ Steam runs


class ProtonDebugger(Debugger):
    """Steam's page, which knows the tool of each game and writes its file later."""

    tools: dict = {}
    refuses = False

    def run(self, code):
        found = re.search(r"SpecifyCompatTool\((\d+), (\".*?\")\)", code)
        if found is None:
            return super().run(code)
        if not self.refuses:
            self.tools[found.group(1)] = json.loads(found.group(2))
        return self.tools.get(found.group(1)) == json.loads(found.group(2))


@pytest.fixture
def live(running_steam, monkeypatch, root):  # noqa: F811
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    with ProtonDebugger(running_steam) as server:
        server.tools = {}
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        yield server
        server.shutdown()


def test_the_steam_that_runs_changes_it_before_it_writes_its_file(live, root):
    steam_guard.queue_change(change("proton_8"), steam_root=root)
    steam_compat.tell_steam(root, APP_ID, "GE-Proton10-34")
    assert live.tools == {APP_ID: "GE-Proton10-34"} and mapping(root) == {"0": "proton_experimental"}
    assert steam_compat.setting(root, APP_ID) == Setting("GE-Proton10-34", "")
    assert steam_guard.pending_proton(APP_ID) is None  # the older choice does not come after it
    steam_compat.tell_steam(root, APP_ID, "")
    assert steam_compat.setting(root, APP_ID) == Setting("", None)


@pytest.mark.parametrize("problem", ["refuses", "broken", "off"])
def test_without_a_plain_yes_nothing_counts_as_changed(live, root, problem, monkeypatch):
    live.refuses, live.broken = problem == "refuses", ""
    if problem == "broken":
        monkeypatch.setattr(ProtonDebugger, "run", lambda self, code: True if "typeof SteamClient !==" in code else 1 / 0)
        monkeypatch.setattr(steam_live, "ANSWER_SECONDS", 1.0)
    if problem == "off":
        live.title = "Something else"
    with pytest.raises(SteamLiveError):
        steam_compat.tell_steam(root, APP_ID, "GE-Proton10-34")
    assert steam_compat.setting(root, APP_ID) == Setting("", None)


# ------------------------------------------------------------ the page


@pytest.fixture
def app(root):
    with open_window() as window:
        window.steam_scanner.get_steam_root = lambda: root
        yield window


def open_page(app, tmp_path, root, **more):
    game = {**make_game(tmp_path), "library_path": str(root), **more}
    app._selected_app_id, app._selected_game, app._selected_status = APP_ID, game, game["status_info"]
    app._mount_game_page()
    page = app._game_page
    pump(app, page.running_looked_up.is_set)
    page._change_proton()
    return choices(app)


def choices(app):
    page = open_overlays(app)[-1]
    assert isinstance(page, proton_choice.ProtonPage)
    pump(app, lambda: page.choice is not None)
    return page


def pick(app, page, name):
    next(item for item in page.items if item.name == name.lower()).press()
    pump(app, lambda: not app._scan_running and not proton_choice.jobs.busy(app))
    app.update()


def shows(app, text):
    pump(app, app._game_page.running_looked_up.is_set)
    return any(text in line for line in texts(app._game_page))


def test_choose_and_undo_while_steam_is_closed(app, tmp_path, root):
    page = open_page(app, tmp_path, root)
    assert [item.name for item in page.items] == ["", "proton_experimental", "ge-proton10-34", "proton_9"]
    assert proton_choice.AT_ONCE in texts(page.scrim) and [button.name for button in page.buttons] == ["cancel", "video"]
    pick(app, page, "GE-Proton10-34")
    assert mapping(root)[APP_ID] == "GE-Proton10-34" and "starts with GE-Proton 10-34" in footer(app)
    assert shows(app, "Runs with GE-Proton 10-34, set by you.")
    app._game_page._change_proton()
    page = choices(app)
    assert page.focused().name == "ge-proton10-34" and "Set now" in texts(page.scrim) and "Set before" in texts(page.scrim)
    page.buttons[-1].press()
    pump(app, lambda: APP_ID not in mapping(root) and not proton_choice.jobs.busy(app))
    assert "Steam chooses again" in footer(app)


def test_the_one_that_is_set_changes_nothing(app, tmp_path, root):
    before = (root / "config" / "config.vdf").read_text()
    pick(app, open_page(app, tmp_path, root), "")
    assert (root / "config" / "config.vdf").read_text() == before


def test_fix_video_is_on_the_same_page(app, tmp_path, root):
    app.run_fix_video = MagicMock()
    page = open_page(app, tmp_path, root)
    page.buttons[1].press()
    assert app._game_page.confirming and open_overlays(app) == open_dialogs(app)
    app.run_fix_video.assert_not_called()
    assert only_dialog(app).title == "Fix video"
    app._game_page._accept_confirm()
    app.run_fix_video.assert_called_once()


def test_a_game_that_is_not_installed_has_no_proton_button(app, tmp_path):
    game = make_game(tmp_path, is_installed=False)
    names = [button._action_name for button in app._open_game_page(APP_ID, game, game["status_info"])._action_buttons]
    assert "Fix video" in names and "Proton version" not in names


def test_a_version_that_is_gone_is_still_named(app, tmp_path, root):
    (root / "config" / "config.vdf").write_text(config({APP_ID: "proton_8"}))
    page = open_page(app, tmp_path, root)
    assert "Set now, not installed" in texts(page.scrim) and "Proton 8.0" in texts(page.scrim)


def test_game_mode_says_first_that_it_waits(app, tmp_path, root, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: True)
    monkeypatch.setattr(steam_live, "connect", lambda: None)
    page = open_page(app, tmp_path, root)
    assert proton_choice.ONCE_CLOSED in texts(page.scrim)
    pick(app, page, "proton_9")
    pump(app, lambda: steam_guard.pending_proton(APP_ID) == "proton_9")
    app.update()
    assert APP_ID not in mapping(root) and steam_guard.PENDING_LABEL in footer(app)
    assert shows(app, "Proton 9.0 once Steam is closed.")
    app._game_page._change_proton()
    page = choices(app)
    assert "Once Steam is closed" in texts(page.scrim)
    pick(app, page, "")  # what is set now: the change is given up
    assert steam_guard.pending_proton(APP_ID) is None and not shows(app, "once Steam is closed")


def test_on_the_desktop_it_asks_to_exit_steam(app, tmp_path, root, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    monkeypatch.setattr(steam_live, "connect", lambda: None)
    page = open_page(app, tmp_path, root)
    assert proton_choice.AFTER_EXIT in texts(page.scrim)
    pick(app, page, "proton_9")
    pump(app, lambda: app._steam_gate_busy)
    app._steam_gate_cancel()
    assert APP_ID not in mapping(root)


def test_a_running_steam_does_it_at_once(live, app, tmp_path, root):
    page = open_page(app, tmp_path, root)
    assert proton_choice.AT_ONCE in texts(page.scrim)
    pick(app, page, "proton_9")
    assert live.tools == {APP_ID: "proton_9"} and not steam_guard.load_pending()
    assert shows(app, "Runs with Proton 9.0, set by you.")


def test_a_shortcut_has_the_id_steam_gave_it(app, tmp_path, root):
    page = open_page(app, tmp_path, root, is_non_steam=True, shortcut_app_id="2988863485")
    pick(app, page, "proton_9")
    assert mapping(root)["2988863485"] == "proton_9" and APP_ID not in mapping(root)


def test_without_steam_nothing_opens(app, tmp_path):
    app.steam_scanner.get_steam_root = lambda: None
    proton_choice.change(app, APP_ID, make_game(tmp_path), lambda: None)
    assert "does not know" in footer(app)
