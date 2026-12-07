"""Restore via Steam asks first, states the disk space, and leaves game_data alone."""

from collections import namedtuple
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from vnpatchmanager.gui.views import game_detail_view
from vnpatchmanager.gui.views.game_detail_view import GamePage

_Usage = namedtuple("_Usage", "total used free")


def _page(game_data, calls, confirms):
    parent = SimpleNamespace(
        run_steam_restore=lambda *a, **k: calls.append(("steam_restore", a, k)),
        repo=SimpleNamespace(available_patches={}),
    )
    page = SimpleNamespace(
        app_id="900001",
        game_data=game_data,
        parent=parent,
        _open_confirm=lambda *a, **k: confirms.append(a),
    )
    page._patch_data = lambda: GamePage._patch_data(page)
    page._do_steam_restore = lambda: GamePage._do_steam_restore(page)
    return page


def test_steam_restore_button_asks_before_running(tmp_path):
    game = tmp_path / "SampleVN"
    game.mkdir()
    (game / "game.exe").write_bytes(b"x" * 2048)
    calls, confirms = [], []
    page = _page({"name": "Sample VN", "path": str(game)}, calls, confirms)
    # The install is measured off the Tk thread: capture the deferred work.
    deferred, shown = [], []
    page._confirm_token = 1
    page._run_off_tk = lambda work, done, name: deferred.append((work, done))
    page._show_confirm_extra = lambda token, text: shown.append((token, text))

    with patch(
        "vnpatchmanager.patch_execution.PatchExecutionEngine.steam_restore_space",
        side_effect=AssertionError("measured on the calling thread"),
    ):
        GamePage._steam_restore(page)

    assert calls == []
    assert len(confirms) == 1
    title, body, on_yes = confirms[0]
    assert title == "Restore via Steam"
    assert "Sample VN" in body
    assert len(deferred) == 1
    work, done = deferred[0]
    done(work())
    assert len(shown) == 1
    assert "2.0 KB" in shown[0][1]
    assert "free now" in shown[0][1]

    on_yes()
    assert [c[0] for c in calls] == ["steam_restore"]
    assert calls[0][2]["app_id"] == "900001"


def test_steam_restore_confirm_warns_when_space_is_short(tmp_path):
    game = tmp_path / "SampleVN"
    game.mkdir()
    (game / "game.exe").write_bytes(b"x" * 4096)

    with patch("shutil.disk_usage", return_value=_Usage(10_000, 9_000, 1000)):
        body = game_detail_view._steam_restore_body("Sample VN", game)

    assert "4.0 KB" in body
    assert "1000 B free now" in body
    assert "may not be enough" in body


def test_steam_restore_confirm_without_a_path_still_asks():
    calls, confirms = [], []
    page = _page({"name": "Sample VN"}, calls, confirms)

    GamePage._steam_restore(page)

    assert calls == []
    assert len(confirms) == 1
    assert "free" not in confirms[0][1]


def test_run_steam_restore_keeps_caller_game_data(tmp_path, monkeypatch):
    from vnpatchmanager.gui import app_window
    from vnpatchmanager.gui.app_window import VNPatchManagerApp

    # The confirm lives on the game page; the runner itself opens no dialog.
    for name in ("confirm", "choose"):
        monkeypatch.setattr(
            app_window.dialogs, name, lambda *a, _n=name, **k: (_ for _ in ()).throw(AssertionError(_n))
        )
    game = tmp_path / "SampleVN"
    game.mkdir()
    service = MagicMock()
    service.restore_via_steam.return_value = {"success": True}
    fake = SimpleNamespace(
        _mutation_in_flight=False,
        lbl_status=MagicMock(), progress_bar=MagicMock(), service=service,
        _status_log=lambda m: None, run_on_main_thread=lambda fn: None,
        repo=SimpleNamespace(available_patches={}),
    )
    fake._start_mutation = lambda task: task()
    game_data = {"name": "Sample VN", "path": str(game)}

    VNPatchManagerApp.run_steam_restore(fake, game_data, app_id="900001")

    assert service.restore_via_steam.call_count == 1
    passed = service.restore_via_steam.call_args.kwargs["game_data"]
    assert passed["steam_app_id"] == "900001"
    assert passed is not game_data
    assert game_data == {"name": "Sample VN", "path": str(game)}
