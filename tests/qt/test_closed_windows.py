"""Add and the artwork page can close while their job still runs. The result still reaches the user."""

import threading

import pytest

from furokuya.controller_manager import ACTION_BACK
from furokuya.qt import closing, jobs
from furokuya.qt.add_page import AddPage
from furokuya.qt.outcomes import tell

from tests.qt.helpers import find, seek, wait_until
from tests.qt.test_add_page import app, page  # noqa: F401


def test_add_closes_while_the_job_keeps_running(empty, tmp_path):
    AddPage(empty.host, tmp_path)
    jobs.announce(empty.host, "Adding Sample VN")
    job = jobs.begin(empty.host)
    empty.host._open_overlays[-1].close()
    wait_until(lambda: not empty.host._open_overlays)
    assert jobs.current(empty.host) is job
    assert jobs.busy(empty.host)
    tell(empty.host, None, "Could not add Sample VN", "The folder is missing.", worked=False)
    assert empty.host.status.message.startswith("❌ ")
    assert "folder is missing" in empty.host.status.message
    wait_until(lambda: seek(empty, "dialogTitle") is not None)
    assert find(empty, "dialogTitle").property("text") == "Could not add Sample VN"
    assert find(empty, "dialogBody").property("text") == "The folder is missing."


def test_a_result_for_a_page_that_is_still_open_is_not_a_second_dialog(empty):
    shown = []
    tell(empty.host, lambda: shown.append("page"), "Added", "Sample VN is in the library.", worked=True)
    assert shown == ["page"]
    assert empty.host.status.message.startswith("✅ ")
    assert empty.host.dialogs.top() is None


def test_a_success_for_a_closed_page_stays_on_the_status_line(empty):
    tell(empty.host, None, "Added", "Sample VN is in the library.", worked=True)
    assert empty.host.status.message == "✅ Sample VN is in the library."
    assert seek(empty, "dialogTitle") is None


def test_artwork_closes_while_a_side_job_still_runs(empty):
    from furokuya.qt import closing

    empty.host.run_custom_artwork("900001", {"name": "Sample VN"})
    wait_until(lambda: empty.host._open_overlays[-1].title == "Artwork")
    done = closing.start_side_job(empty.host, "Saving art for Sample VN")
    empty.host.handleAction("BACK")
    wait_until(lambda: not empty.host._open_overlays)
    assert "Saving art for Sample VN" in jobs.side_jobs(empty.host)
    tell(empty.host, None, "Could not save the picture", "The file could not be written.", worked=False)
    wait_until(lambda: seek(empty, "dialogTitle") is not None)
    assert find(empty, "dialogTitle").property("text") == "Could not save the picture"
    done()
    assert jobs.side_jobs(empty.host) == []
    assert empty.host.closed is False


def add_page(host, tmp_path):
    return AddPage(host, tmp_path)


def artwork_page(host, _tmp_path):
    host.run_custom_artwork("900001", {"name": "Sample VN"})
    return host._open_overlays[-1]


@pytest.mark.parametrize("show", [add_page, artwork_page])
def test_closing_a_page_twice_is_harmless(empty, tmp_path, monkeypatch, show):
    host = empty.host
    monkeypatch.setattr(host.steamgriddb_client, "has_api_key", lambda: False)
    monkeypatch.setattr(host.steamgriddb_client, "get_fallback_assets", lambda **_kw: [])
    below = []
    host._modal_controller_stack.append(below.append)
    opened = show(host, tmp_path)
    opened.close()
    opened.close()
    assert host._open_overlays == []
    host.handleAction(ACTION_BACK)
    assert below == [ACTION_BACK]


@pytest.mark.parametrize("closed", [True, False])
@pytest.mark.parametrize("result", [(False, "Disk full", None), RuntimeError("Disk full")], ids=["refused", "error"])
def test_an_add_that_failed_says_so(app, page, closed, result):  # noqa: F811
    go_on = threading.Event()

    def register(**_game):
        assert go_on.wait(20)
        if isinstance(result, Exception):
            raise result
        return result

    app.non_steam_manager.register_non_steam_game = register
    page.add()
    wait_until(lambda: page._adding)
    if closed:
        page.close()
    closing.plan_close(app)
    go_on.set()
    wait_until(lambda: not jobs.busy(app))
    assert "Disk full" in app.status.message and not jobs.closing(app) and not app.closed
    if closed:
        assert "Disk full" in app.dialogs.top().body
    else:
        assert "Disk full" in page.problem and app.dialogs.top() is None
