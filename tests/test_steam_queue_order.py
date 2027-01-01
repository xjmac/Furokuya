"""An older waiting change never undoes a newer one: not after a direct write, and not through the plugin."""

import threading
import time
from pathlib import Path

import pytest
import vdf

from furokuya import luna, steam_files, steam_guard, steam_paths

APP = "900001"


@pytest.fixture
def steam(furokuya_isolation, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    exe = luna.luna_exe_path()
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"MZ")
    root = furokuya_isolation.home / ".local" / "share" / "Steam"
    for account in ("10001", "10002"):
        config = root / "userdata" / account / "config"
        config.mkdir(parents=True)
        apps = {APP: {"LaunchOptions": ""}, "900002": {"LaunchOptions": ""}}
        data = {"UserLocalConfigStore": {"Software": {"Valve": {"Steam": {"apps": apps}}}}}
        (config / "localconfig.vdf").write_text(vdf.dumps(data), encoding="utf-8")
    _log_in(root, "10001")
    return root


def _log_in(root: Path, account: str) -> None:
    path = root / "config" / "loginusers.vdf"
    path.parent.mkdir(exist_ok=True)
    users = {str(steam_paths.STEAM_ID64_BASE + int(account)): {"MostRecent": "1"}}
    path.write_text(vdf.dumps({"users": users}), encoding="utf-8")


def _luna(enabled: bool, app_id: str = APP) -> dict:
    return {"kind": "luna_option", "app_id": app_id, "enabled": enabled, "wrapper_path": str(luna.luna_wrapper_path())}


CLEAR = {"kind": "clear_luna"}


def _queue(root: Path, change: dict) -> dict:
    return steam_guard.queue_change({"wrapper_path": str(luna.luna_wrapper_path()), **change}, steam_root=root)


# ------------------------------------------------------------------ dropping what is superseded


def _write(root: Path, change: dict, worked: bool = True, **kwargs) -> dict:
    change = {"wrapper_path": str(luna.luna_wrapper_path()), **change}
    return steam_guard.write_in_order(change, lambda: worked, steam_root=root, **kwargs)


def _ids() -> list:
    return [change["id"] for change in steam_guard.load_pending()]


@pytest.mark.parametrize("newer", [_luna(False), CLEAR], ids=["off", "clear"])
def test_a_superseded_change_is_dropped_only_after_the_new_one_worked(steam, newer):
    newer = {**newer, "wrapper_path": str(luna.luna_wrapper_path())}
    older = _queue(steam, _luna(True))  # waits for the first account
    shortcut = _queue(steam, {"kind": "remove_shortcut", "app_name": "VN", "appid_32": 5})
    _log_in(steam, "10002")
    assert len(_write(steam, newer, worked=False)["waiting"]) == 2
    assert _ids() == [older["id"], shortcut["id"]]
    _write(steam, newer)
    assert _ids() == [shortcut["id"]]


def test_switching_on_for_one_account_keeps_the_other_accounts_change(steam):
    older = _queue(steam, _luna(True))
    _log_in(steam, "10002")
    _write(steam, _luna(True))
    assert _ids() == [older["id"]]


def test_an_applied_change_also_drops_the_older_ones_it_supersedes(steam):
    _queue(steam, _luna(True))
    _log_in(steam, "10002")
    _queue(steam, CLEAR)
    summary = steam_guard.apply_pending_changes(steam_root=steam)
    assert len(summary["applied"]) == 1 and steam_guard.load_pending() == []


def test_nothing_new_is_written_while_older_changes_cannot_be(steam, monkeypatch):
    _queue(steam, _luna(True))
    busy = {"luna_option": lambda change: (False, steam_files.FILE_CHANGED_MESSAGE)}
    wrote = []
    with pytest.raises(steam_files.SteamFileError, match="kept changing"):
        steam_guard.write_in_order(_luna(False), lambda: bool(wrote.append(1)), steam_root=steam, handlers=busy)
    assert wrote == [] and len(_ids()) == 1


def test_a_new_change_waits_for_a_furokuya_that_is_working_through_the_queue(steam, monkeypatch):
    _queue(steam, _luna(True))
    started, release, order = threading.Event(), threading.Event(), []

    def slow(change):
        started.set()
        release.wait(10)
        order.append("older")
        return True, ""

    daemon = threading.Thread(
        target=lambda: steam_guard.apply_pending_changes(steam_root=steam, handlers={"luna_option": slow})
    )
    daemon.start()
    assert started.wait(10)
    monkeypatch.setattr(steam_guard, "WRITER_WAIT_SECONDS", 0.2)
    with pytest.raises(steam_files.SteamFileError, match="still working"):
        steam_guard.write_in_order(_luna(False), lambda: bool(order.append("too early")), steam_root=steam)
    monkeypatch.setattr(steam_guard, "WRITER_WAIT_SECONDS", 10.0)
    threading.Timer(0.2, release.set).start()
    steam_guard.write_in_order(_luna(False), lambda: order.append("newer") is None, steam_root=steam)
    daemon.join(10)
    assert order == ["older", "newer"]


# ------------------------------------------------------------------ the plugin


def _offered(root: Path, *kinds: str) -> list:
    steam_guard.record_plugin_hello(kinds or steam_guard.CHANGE_KINDS)
    return [change["id"] for change in steam_guard.changes_for_plugin(steam_root=root)]


def test_the_plugin_gets_no_change_that_an_older_one_would_undo_later(steam):
    off = _queue(steam, _luna(False))
    on = _queue(steam, _luna(True))
    other = _queue(steam, _luna(True, "900002"))
    assert _offered(steam) == [off["id"], on["id"], other["id"]]
    steam_guard.finish_plugin_change(off["id"], False)
    assert _offered(steam) == [other["id"]]


@pytest.mark.parametrize("held, later, offered", [
    ({"kind": "add_shortcut", "game_path": "/g/a", "app_name": "A"},
     {"kind": "remove_shortcut", "app_name": "A", "appid_32": 5}, False),
    ({"kind": "add_shortcut", "game_path": "/g/a", "app_name": "A"},
     {"kind": "remove_shortcut", "app_name": "Renamed", "exe_path": "/g/a/start.exe"}, False),
    ({"kind": "add_shortcut", "game_path": "/g/a", "app_name": "A"},
     {"kind": "remove_shortcut", "app_name": "B", "appid_32": 5}, True),
    ({"kind": "add_shortcut", "game_path": "/g/a", "app_name": "A"}, {**_luna(True, "5"), "is_non_steam": True}, False),
    ({"kind": "add_shortcut", "game_path": "/g/a", "app_name": "A"}, _luna(True), True),
    (CLEAR, _luna(True), False),
    (CLEAR, {"kind": "remove_shortcut", "app_name": "A", "appid_32": 5}, True),
])
def test_what_the_plugin_cannot_do_holds_back_only_what_belongs_to_it(steam, held, later, offered):
    _queue(steam, held)
    entry = _queue(steam, later)
    kinds = [kind for kind in steam_guard.CHANGE_KINDS if kind != held["kind"]]
    assert _offered(steam, *kinds) == ([entry["id"]] if offered else [])


def test_a_change_the_plugin_applied_drops_what_it_supersedes(steam):
    _queue(steam, _luna(True))
    _log_in(steam, "10002")
    clear = _queue(steam, CLEAR)
    assert steam_guard.finish_plugin_change(clear["id"], True)["status"] == "applied"
    assert steam_guard.load_pending() == []


def test_the_order_check_is_quick_for_a_long_queue(steam):
    for number in range(60):
        _queue(steam, _luna(True, str(number)))
    started = time.monotonic()
    assert len(_offered(steam)) == 60
    assert time.monotonic() - started < 5
