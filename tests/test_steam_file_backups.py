"""Backups of Steam files: no partial copy stays, the new one always stays, and the order is right in any time zone."""

import os
import shutil
import time
from datetime import datetime, timedelta, timezone

import pytest

from furokuya import safe_write, steam_files


@pytest.fixture
def cfg(tmp_path):
    path = tmp_path / "localconfig.vdf"
    path.write_text("now", encoding="utf-8")
    return path


def _old(cfg, when: datetime, suffix: str = ""):
    path = cfg.with_name(f"{cfg.name}.furokuya-{when:%Y%m%d-%H%M%S-%f}{suffix}.bak")
    path.write_text("old", encoding="utf-8")
    return path


@pytest.fixture
def edit(cfg, monkeypatch):
    """Writes the Steam file as Furokuya does, keeping ``keep`` backups. Returns the new backup."""

    def write(keep: int):
        monkeypatch.setattr(steam_files, "BACKUP_KEEP", keep)
        return steam_files.edit_steam_file(cfg, lambda content: content).backup

    return write


def _in_zone(monkeypatch, zone: str) -> None:
    monkeypatch.setenv("TZ", zone)
    time.tzset()


@pytest.fixture(autouse=True)
def restore_zone(monkeypatch):
    yield
    monkeypatch.undo()
    time.tzset()


def test_a_failed_copy_leaves_no_partial_backup_and_deletes_no_old_one(cfg, edit, monkeypatch):
    old = _old(cfg, datetime(2025, 1, 1))

    def disk_full(src, dst):
        with open(dst, "wb") as handle:
            handle.write(b"no")
        raise OSError("disk full")

    monkeypatch.setattr(shutil, "copy2", disk_full)
    with pytest.raises(OSError, match="disk full"):
        edit(keep=1)
    assert sorted(cfg.parent.iterdir()) == sorted([cfg, old])


def test_the_new_backup_stays_when_older_ones_carry_a_later_time(cfg, edit):
    ahead = datetime.now(timezone.utc) + timedelta(days=400)
    olds = [_old(cfg, ahead + timedelta(hours=hour), "Z") for hour in range(3)]
    new = edit(keep=2)
    assert new.read_text(encoding="utf-8") == "now"
    assert set(safe_write.list_backups(cfg)) == {new, olds[-1]}


# UTC+9 and UTC-8 (POSIX zones count the other way round)
@pytest.mark.parametrize("zone", ["XXX-9", "XXX8"])
def test_local_time_names_of_older_versions_keep_their_place(cfg, edit, monkeypatch, zone):
    _in_zone(monkeypatch, zone)
    now = datetime.now()
    olds = [_old(cfg, now - timedelta(hours=hours)) for hours in (30, 20, 1)]
    new = edit(keep=5)
    assert new.name.endswith("Z.bak")
    assert safe_write.list_backups(cfg) == [*olds, new]
    newer = edit(keep=3)
    assert safe_write.list_backups(cfg) == [olds[-1], new, newer]


def test_a_backup_the_user_named_is_neither_counted_nor_deleted(cfg, edit):
    mine = cfg.with_name(f"{cfg.name}.furokuya-before-update.bak")
    mine.write_text("mine", encoding="utf-8")
    not_a_date = cfg.with_name(f"{cfg.name}.furokuya-20259999-000000-000000.bak")
    not_a_date.write_text("?", encoding="utf-8")
    for _ in range(3):
        edit(keep=1)
    assert mine.exists() and not_a_date.exists()
    assert len(safe_write.list_backups(cfg)) == 1


def test_two_backups_in_the_same_instant_sort_by_their_number(cfg, edit, monkeypatch):
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2025, 1, 1, tzinfo=tz)

    monkeypatch.setattr(safe_write, "datetime", Frozen)
    made = [edit(keep=20) for _ in range(12)]
    assert safe_write.list_backups(cfg) == made


def test_the_newest_backups_stay(cfg):
    now = datetime.now(timezone.utc)
    olds = [_old(cfg, now - timedelta(days=days), "Z") for days in (4, 3, 2, 1)]
    safe_write.prune_backups(cfg, keep=2)
    assert safe_write.list_backups(cfg) == olds[2:]


def test_a_file_is_flushed_before_it_takes_the_old_ones_place(cfg, monkeypatch):
    events = []
    real_fsync, real_replace = os.fsync, os.replace

    def fsync(fd):
        events.append(("flush", os.path.realpath(f"/proc/self/fd/{fd}")))
        real_fsync(fd)

    def replace(src, dst):
        events.append(("rename", str(src)))
        real_replace(src, dst)

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "replace", replace)
    safe_write.atomic_write_text(cfg, "new")
    partial = events[1][1]
    assert events == [("flush", partial), ("rename", partial), ("flush", str(cfg.parent))]
    assert cfg.read_text(encoding="utf-8") == "new"
