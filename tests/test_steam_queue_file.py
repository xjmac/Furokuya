"""The file with the waiting Steam changes: damage never loses more than the damaged part, and is reported."""

import json
import threading
from pathlib import Path

import pytest

from vnpatchmanager import steam_guard

LUNA = {"kind": "luna_option", "app_id": "900001", "enabled": False, "wrapper_path": "/w/luna-launch"}
CLEAR = {"kind": "clear_luna", "wrapper_path": "/w/luna-launch"}


@pytest.fixture
def share(tmp_path) -> Path:
    path = tmp_path / "share"
    path.mkdir()
    return path


@pytest.fixture
def queue_file(share) -> Path:
    return steam_guard.pending_file(share)


def _kinds(share) -> list:
    return [change["kind"] for change in steam_guard.load_pending(share)]


@pytest.mark.parametrize("text", ['{"version": 1, "chan', "", "[1, 2]", '{"changes": {"a": 1}}', '{"version": 1}', "\x00\x00\x00"])
def test_a_damaged_file_is_kept_aside_and_reported_once(share, queue_file, text):
    queue_file.write_text(text, encoding="utf-8")
    assert steam_guard.load_pending(share) == []
    steam_guard.queue_change(CLEAR, share_dir=share)

    asides = list(share.glob("steam-pending.json.corrupt-*"))
    assert [path.read_text(encoding="utf-8") for path in asides] == [text]
    failures = steam_guard.load_failures(share)
    assert len(failures) == 1 and str(asides[0]) in failures[0]["error"]
    assert _kinds(share) == ["clear_luna"]


def test_an_unreadable_file_is_not_taken_for_an_empty_one(share, queue_file):
    steam_guard.queue_change(CLEAR, share_dir=share)
    text = queue_file.read_bytes()
    queue_file.chmod(0)
    try:
        for action in (
            lambda: steam_guard.load_pending(share),
            lambda: steam_guard.queue_change(LUNA, share_dir=share),
            lambda: steam_guard.drop_pending_luna_enables(share),
            lambda: steam_guard.apply_pending_changes(share_dir=share, handlers={}),
        ):
            with pytest.raises(OSError, match="could not read the Steam changes"):
                action()
    finally:
        queue_file.chmod(0o600)
    assert queue_file.read_bytes() == text


BAD_ENTRIES = [
    {"kind": "luna_option", "id": "x"},
    {"kind": "luna_option", "app_id": "\u00b2", "wrapper_path": "/w"},
    {"kind": "remove_shortcut", "app_name": ["list"], "appid_32": 5},
    {"kind": "from_a_newer_version"},
    "text", None, 7, ["list"],
]


def test_a_bad_entry_does_not_cost_the_others(share, queue_file):
    good = [{**CLEAR, "id": "one", "queued_at": 5}, {**LUNA, "id": "two", "plugin_failed": True, "plugin_error": "no"}]
    queue_file.write_text(json.dumps({"version": 1, "changes": [good[0], *BAD_ENTRIES, good[1]]}), encoding="utf-8")

    first, second = steam_guard.load_pending(share)
    assert (first["id"], first["kind"], first["queued_at"]) == ("one", "clear_luna", 5)
    assert (second["id"], second["plugin_failed"], second["plugin_error"]) == ("two", True, "no")
    failures = steam_guard.load_failures(share)
    assert len(failures) == len(BAD_ENTRIES)
    assert failures[2]["change"] == "Remove the non-Steam shortcut '['list']'"
    # Reported once, not again on every look.
    assert steam_guard.load_failures(share) == failures
    # Every later step works with what is left.
    steam_guard.queue_change(LUNA, share_dir=share)
    assert _kinds(share) == ["clear_luna", "luna_option"]


def test_failures_go_away_only_when_dismissed(share, queue_file):
    queue_file.write_text(json.dumps({"changes": [1, 2]}), encoding="utf-8")
    first, second = steam_guard.load_failures(share)
    steam_guard.queue_change(CLEAR, share_dir=share)
    assert steam_guard.withdraw_change("nothing", share) is False
    assert steam_guard.dismiss_failures([first["id"]], share) == 1
    assert steam_guard.load_failures(share) == [second]
    assert _kinds(share) == ["clear_luna"]


def test_changes_queued_at_the_same_moment_all_stay(share):
    """Every look at the file and every change of it happens under the queue's lock."""
    start = threading.Barrier(8)

    def add(worker: int) -> None:
        start.wait()
        for number in range(6):
            steam_guard.queue_change({**LUNA, "app_id": str(worker * 100 + number)}, share_dir=share)

    threads = [threading.Thread(target=add, args=(worker,)) for worker in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert sorted(int(change["app_id"]) for change in steam_guard.load_pending(share)) == sorted(
        worker * 100 + number for worker in range(8) for number in range(6)
    )
