"""What the daemon accepts: a request with a wrong type is refused and starts nothing."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from tests._daemon import quiet_service
from vnpatchmanager import steam_guard
from vnpatchmanager.ipc_service import _CONFIRM_PARAMS, IPCServer

PARSE, REQUEST, METHOD, PARAMS, SERVER = -32700, -32600, -32601, -32602, -32000
WRAPPER = "/w/luna-launch"


@pytest.fixture
def server():
    service = quiet_service()
    service.steam_scanner = SimpleNamespace(get_steam_root=lambda: None)
    service.choose_patch_game.side_effect = lambda patch, app_id: {"patch": patch, "app_id": app_id, "saved": True}
    instance = IPCServer(service=service, socket_path=Path("unused"))
    instance._accepting = True  # jobs are queued, and no worker takes them
    return instance


def _send(server, method, **request):
    return server._dispatch_rpc(json.dumps({"jsonrpc": "2.0", "id": 7, "method": method, **request}))


def _code(response):
    assert response["id"] == 7
    assert ("error" in response) != ("result" in response)
    return response.get("error", {}).get("code")


@pytest.mark.parametrize("params", [[], ["900001"], "900001", 5, True, False, 0, ""])
def test_params_must_be_an_object(server, params):
    assert _code(_send(server, "scan_games", params=params)) == PARAMS
    assert server._list_jobs() == []


@pytest.mark.parametrize("request_fields", [{}, {"params": None}, {"params": {}}])
def test_params_may_be_left_out(server, request_fields):
    assert _code(_send(server, "scan_games", **request_fields)) is None
    assert _code(_send(server, "get_status", **request_fields)) is None


@pytest.mark.parametrize("method", ["apply_patch", "restore_backup", "restore_via_steam", "fix_codecs"])
@pytest.mark.parametrize("params", [{}, *({"app_id": bad} for bad in (None, "", " ", True, 1.5, ["900001"], {"id": 1}))])
def test_a_job_for_a_game_needs_its_id(server, method, params):
    response = _send(server, method, params=params)
    assert _code(response) == PARAMS and "app_id" in response["error"]["message"]
    assert server._list_jobs() == []


@pytest.mark.parametrize("app_id", ["900001", 900001])
def test_a_number_is_still_an_app_id(server, app_id):
    assert _code(_send(server, "apply_patch", params={"app_id": app_id})) is None
    server._call_service("apply_patch", {"app_id": app_id}, print)
    assert server.service.apply_patch.call_args.args == ("900001",)


def test_unknown_methods_have_a_code_of_their_own(server):
    assert _code(_send(server, "nope")) == METHOD
    for method in (None, 5, ["scan_games"], {}):
        assert _code(_send(server, method)) == REQUEST


@pytest.mark.parametrize("method", ["get_job", "cancel_job"])
def test_a_job_id_is_a_string(server, method):
    for wrong in (5, ["x"], {}, True):
        assert _code(_send(server, method, params={"job_id": wrong})) == PARAMS
    for unknown in ({}, {"job_id": None}, {"job_id": ""}, {"job_id": "x"}):
        assert _send(server, method, params=unknown)["result"]["status"] == "missing"


def test_an_answer_that_is_left_out_is_not_none_of_these(server):
    """``null`` is stored as the user's answer, so it has to be there."""
    choose = server.service.choose_patch_game
    for wrong in ({}, {"patch": "p"}, {"app_id": "1"}, {"patch": "", "app_id": "1"}, {"patch": 5, "app_id": "1"},
                  {"patch": "p", "app_id": True}, {"patch": "p", "app_id": []}):
        assert _code(_send(server, "choose_patch_game", params=wrong)) == PARAMS
    choose.assert_not_called()
    for app_id, passed in ((None, ""), ("", ""), ("1", "1"), (1, "1")):
        assert _code(_send(server, "choose_patch_game", params={"patch": "p", "app_id": app_id})) is None
        assert choose.call_args.args == ("p", passed)


# ------------------------------------------------------------ Steam changes


def test_launch_options_are_never_computed_from_a_guess(server, monkeypatch):
    """The plugin writes the answer to Steam: "" for a missing ``current`` would erase the user's options."""
    monkeypatch.setattr(steam_guard, "check_luna_enable", MagicMock())
    good = {"current": "-novid %command%", "wrapper_path": WRAPPER, "enabled": False}
    assert _send(server, "steam_launch_options_compute", params=good)["result"]["launch_options"] == "-novid %command%"
    assert _code(_send(server, "steam_launch_options_compute", params={**good, "current": ""})) is None
    for name, wrong in (("current", (None, 5, ["-novid"])), ("enabled", (None, 0, 1, "false", "true")),
                        ("wrapper_path", (None, "", 5))):
        for value in wrong:
            response = _send(server, "steam_launch_options_compute", params={**good, name: value})
            assert _code(response) == PARAMS and name in response["error"]["message"]
        response = _send(server, "steam_launch_options_compute", params={k: v for k, v in good.items() if k != name})
        assert _code(response) == PARAMS
    steam_guard.check_luna_enable.assert_not_called()


@pytest.mark.parametrize(
    ("method", "params"),
    [
        ("steam_client_hello", {}),
        ("steam_client_hello", {"capabilities": "luna_option"}),
        ("steam_client_hello", {"capabilities": [{}]}),
        ("steam_client_hello", {"capabilities": [], "plugin_version": {"major": 1}}),
        ("steam_change_done", {}),
        ("steam_change_done", {"change_id": 5, "ok": True}),
        ("steam_change_done", {"change_id": "x", "ok": False, "error": {"why": "?"}}),
        ("steam_failures_dismiss", {}),
        ("steam_failures_dismiss", {"ids": "x"}),
        ("steam_failures_dismiss", {"ids": [5]}),
    ],
)
def test_wrong_types_about_steam_changes(server, method, params):
    assert _code(_send(server, method, params=params)) == PARAMS


def test_an_error_inside_a_method_keeps_the_general_code(server):
    server.service.choose_patch_game.side_effect = ValueError("not in the list any more")
    assert _code(_send(server, "choose_patch_game", params={"patch": "p", "app_id": "1"})) == SERVER


# ------------------------------------------------------------ only a real ``true`` is a yes


@pytest.mark.parametrize("almost", [1, "true", "yes", [1], {"a": 1}, None, False])
def test_what_the_user_confirmed_is_never_guessed(server, almost):
    for method, names in _CONFIRM_PARAMS.items():
        call = getattr(server.service, method)
        for name in names:
            server._call_service(method, {"app_id": "900001", name: almost}, print)
            assert name not in call.call_args.kwargs
            server._call_service(method, {"app_id": "900001", name: True}, print)
            assert call.call_args.kwargs[name] is True


@pytest.mark.parametrize("almost", [1, "true", None, False])
def test_a_steam_change_is_done_only_when_the_plugin_says_so(server, almost):
    """The change leaves the queue then, and is lost if it was not made."""
    change = steam_guard.queue_change({"kind": "clear_luna", "wrapper_path": WRAPPER})
    answer = _send(server, "steam_change_done", params={"change_id": change["id"], "ok": almost})["result"]
    assert answer["status"] == "pending"
    assert _send(server, "steam_change_done", params={"change_id": change["id"]})["result"]["status"] == "pending"
    answer = _send(server, "steam_change_done", params={"change_id": change["id"], "ok": True})["result"]
    assert answer["status"] == "applied" and steam_guard.load_pending() == []
