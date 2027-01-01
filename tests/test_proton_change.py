"""Another Proton version for a game: in Steam's file while Steam is closed, through the Steam that runs, or later."""

import json
import os
import re
import threading
import time

import pytest
import vdf

from tests._games import APP_ID
from tests.test_steam_live import Debugger, steam as running_steam  # noqa: F401
from furokuya import steam_compat, steam_guard, steam_live
from furokuya.exceptions import SteamFileError, SteamLiveError, SteamRunningError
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
    assert [tool[:2] for tool in steam_compat.tools(root)] == [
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
