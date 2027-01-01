"""Backups of saves: nothing is ever lost, also when something fails or is cut off halfway."""

import json
import os
import shutil

import pytest

from furokuya import saves
from furokuya.save_places import ANYWHERE, GAME, PREFIX, Place, Roots
from furokuya.saves import BEFORE, BY_USER, KEEP, PLAYED, NothingThere, SavesError, Store, saves_dir

SAVES, WINDOWS = Place(GAME, "savedata"), Place(PREFIX, "users/steamuser/Documents/Lantern")


def closed():
    """The game does not run."""


@pytest.fixture
def roots(tmp_path):
    for name in ("game/savedata", "drive_c/users/steamuser/Documents/Lantern"):
        (tmp_path / name).mkdir(parents=True)
    (tmp_path / "game" / "game.exe").write_bytes(b"MZ")
    return Roots(tmp_path / "game", tmp_path / "drive_c", None, tmp_path / "home")


@pytest.fixture
def store():
    return Store("900001")


def put(folder, when=1_700_000_000, **files):
    for name, text in files.items():
        path = folder / name.replace("__", "/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        os.utime(path, (when, when))


def texts(folder):
    return {path.relative_to(folder).as_posix(): path.read_text() for path in sorted(folder.rglob("*")) if path.is_file() and ".furokuya-" not in str(path)}


def test_a_backup_has_every_file_and_a_restore_makes_it_exactly_so_again(roots, store):
    live = roots.game / "savedata"
    put(live, one="1", deep__two="2")
    first = store.back_up(roots, [SAVES], PLAYED, 65)
    assert first.seconds == 65 and len(first.files) == 2 and first.size == 2 and first.newest == 1_700_000_000
    put(live, 1_700_000_500, one="1 later", three="3")
    (live / "deep" / "two").unlink()
    was = texts(live)
    before = store.restore(roots, first.name, [SAVES], closed)
    assert texts(live) == {"deep/two": "2", "one": "1"}
    assert (live / "one").stat().st_mtime == 1_700_000_000
    assert before.why == BEFORE and [each.name for each in store.backups()] == [before.name, first.name]
    store.restore(roots, before.name, [SAVES], closed)
    assert texts(live) == was
    assert (roots.game / "game.exe").read_bytes() == b"MZ" and not store.was_cut_off()


def test_what_has_not_changed_is_not_backed_up_again(roots, store):
    live = roots.game / "savedata"
    with pytest.raises(NothingThere):
        store.back_up(roots, [SAVES], BY_USER)
    put(live, one="1", two="2")
    first = store.back_up(roots, [SAVES], PLAYED)
    assert store.back_up(roots, [SAVES], PLAYED) is None
    os.utime(live / "one", (1_700_009_999, 1_700_009_999))
    assert store.back_up(roots, [SAVES], PLAYED) is None
    put(live, 1_700_010_000, one="x")
    second = store.back_up(roots, [SAVES], PLAYED)
    assert second.path((0, "two")).samefile(first.path((0, "two")))  # takes no room twice
    assert not second.path((0, "one")).samefile(first.path((0, "one"))) and first.path((0, "one")).read_text() == "1"
    assert not [path for path in store.folder.iterdir() if path.name.startswith((".new", ".old"))]


def test_the_newest_ten_after_playing_are_kept_and_all_the_user_made(roots, store):
    live = roots.game / "savedata"
    put(live, one="by hand")
    mine = store.back_up(roots, [SAVES], BY_USER)
    for number in range(KEEP + 3):
        put(live, 1_700_000_000 + number, one=f"{number}")
        store.back_up(roots, [SAVES], PLAYED)
    found = store.backups()
    assert [backup.why for backup in found] == [PLAYED] * KEEP + [BY_USER]
    assert [backup.path((0, "one")).read_text() for backup in found] == [str(number) for number in range(KEEP + 2, 2, -1)] + ["by hand"]
    store.restore(roots, mine.name, [SAVES], closed)
    assert texts(live) == {"one": "by hand"}


def test_the_backup_that_is_restored_is_never_the_one_that_makes_room(roots, store):
    live = roots.game / "savedata"
    put(live, one="a")
    a = store.back_up(roots, [SAVES], BY_USER)
    for number in range(KEEP):
        put(live, 1_700_000_000 + number, one=f"{number}")
        store.restore(roots, a.name, [SAVES], closed)
    oldest = store.backups()[-2]
    assert oldest.why == BEFORE and oldest.path((0, "one")).read_text() == "0"
    put(live, 1_700_100_000, one="new")
    store.restore(roots, oldest.name, [SAVES], closed)
    assert texts(live) == {"one": "0"}


def test_two_folders_go_back_together_and_others_are_backed_up_first(roots, store, tmp_path):
    """The saves are somewhere else by now: the present ones are kept too, and stay."""
    here, there, other = roots.game / "savedata", roots.prefix / WINDOWS.path, tmp_path / "picked"
    put(here, one="1")
    put(there, one="w1")
    first = store.back_up(roots, [SAVES, WINDOWS], PLAYED)
    put(here, 1_700_000_001, one="2")
    shutil.rmtree(there)
    put(other, mine="m")
    now = store.restore(roots, first.name, [Place(ANYWHERE, str(other))], closed)
    assert texts(here) == {"one": "1"} and texts(there) == {"one": "w1"} and texts(other) == {"mine": "m"}
    assert sorted(now.path(key).read_text() for key in now.files) == ["2", "m"]


def test_only_files_named_like_saves_go_from_the_folder_of_the_game(roots, store):
    put(roots.game, save1__dat="", **{"save1.dat": "1", "data.xp3": "game"})
    shutil.rmtree(roots.game / "save1")
    first = store.back_up(roots, [Place(GAME, "", named=True)], PLAYED)
    assert [path for _place, path in first.files] == ["save1.dat"]
    put(roots.game, 1_700_000_001, **{"save1.dat": "2", "save2.dat": "3", "data.xp3": "patched"})
    store.restore(roots, first.name, [], closed)
    assert texts(roots.game) == {"data.xp3": "patched", "game.exe": "MZ", "save1.dat": "1"}


def test_a_damaged_backup_changes_nothing(roots, store):
    live = roots.game / "savedata"
    put(live, one="1", two="2")
    first = store.back_up(roots, [SAVES], PLAYED)
    put(live, 1_700_000_001, one="later")
    first.path((0, "two")).write_text("?")
    with pytest.raises(SavesError, match="damaged"):
        store.restore(roots, first.name, [SAVES], closed)
    assert texts(live) == {"one": "later", "two": "2"} and len(store.backups()) == 1
    (first.folder / "backup.json").write_text("{")
    assert store.backups() == [] and store.last() == 0.0
    put(live, 1_700_000_002, one="more")
    assert store.back_up(roots, [SAVES], PLAYED).number == 2  # and the damaged one stays
    assert first.folder.is_dir()


@pytest.mark.parametrize("why", [BY_USER, "restore"])
def test_a_damaged_backup_is_not_shared_with_the_next_one(roots, store, why):
    live = roots.game / "savedata"
    put(live, one="1")
    first = store.back_up(roots, [SAVES], PLAYED)
    put(live, 1_700_000_100, two="2")
    last = store.back_up(roots, [SAVES], PLAYED)
    (first.folder / "files/0/one").unlink()  # the same file as in the last one
    (first.folder / "files/0/one").write_text("1")
    last.path((0, "two")).write_text("?")
    if why == BY_USER:
        made = store.back_up(roots, [SAVES], BY_USER)
    else:
        made = store.restore(roots, first.name, [SAVES], closed)
        assert texts(live) == {"one": "1"}
    assert made.number == 3 and texts(made.folder / "files/0") == {"one": "1", "two": "2"}


def test_a_list_that_leads_elsewhere_is_not_used(roots, store):
    put(roots.game / "savedata", one="1")
    first = store.back_up(roots, [SAVES], PLAYED)
    stored = json.loads((first.folder / "backup.json").read_text())
    stored["files"][0][1] = "../../game.exe"
    (first.folder / "backup.json").write_text(json.dumps(stored))
    with pytest.raises(SavesError, match="can't be read"):
        store.restore(roots, first.name, [SAVES], closed)


def test_a_running_game_or_a_missing_folder_stops_a_restore(roots, store):
    put(roots.prefix / WINDOWS.path, one="1")
    first = store.back_up(roots, [WINDOWS], PLAYED)

    def runs():
        raise SavesError("Close the game first.")

    with pytest.raises(SavesError, match="Close the game"):
        store.restore(roots, first.name, [WINDOWS], runs)
    with pytest.raises(SavesError, match="Start it once"):
        store.restore(roots._replace(prefix=None), first.name, [], closed)
    assert len(store.backups()) == 1


def test_a_game_that_writes_while_it_is_copied(roots, store, monkeypatch):
    live = roots.game / "savedata"
    put(live, one="1", two="2")
    monkeypatch.setattr(saves.time, "sleep", lambda _seconds: None)
    copy, writes = saves._copy_file, [1]

    def busy(source, target):
        digest = copy(source, target)
        if writes:
            put(live, 1_700_000_000 + writes.pop(), two="longer")
        return digest

    monkeypatch.setattr(saves, "_copy_file", busy)
    first = store.back_up(roots, [SAVES], PLAYED)
    assert first.path((0, "two")).read_text() == "longer"
    writes.extend(range(50, 90))
    put(live, 1_700_000_200, one="new")
    with pytest.raises(SavesError, match="writing"):
        store.back_up(roots, [SAVES], PLAYED)
    assert len(store.backups()) == 1


OPERATIONS = ((saves.os, "replace"), (saves.os, "unlink"), (saves.os, "rename"), (saves, "_copy_file"), (saves, "atomic_write_text"))


def _at_operation(monkeypatch, number, act):
    """``act`` before the operation with this number."""
    seen = []

    def watch(real):
        def call(*args, **kwargs):
            seen.append(1)
            if len(seen) == number:
                act()
            return real(*args, **kwargs)
        return call

    for where, name in OPERATIONS:
        monkeypatch.setattr(where, name, watch(getattr(where, name)))


@pytest.fixture
def ready(roots, store):
    """A backup, and other saves since."""
    here, there = roots.game / "savedata", roots.prefix / WINDOWS.path
    put(here, one="1", deep__two="2", gone="g")
    put(there, w="w1")
    first = store.back_up(roots, [SAVES, WINDOWS], PLAYED)
    put(here, 1_700_000_100, one="1 later", new="n", other__new="o")
    (here / "gone").unlink()
    put(there, 1_700_000_100, w="w2", w3="w3")
    return first, lambda: (texts(here), texts(there))


@pytest.mark.parametrize("number", range(1, 40))
def test_a_restore_that_fails_leaves_the_saves_as_they_were(ready, roots, store, monkeypatch, number):
    first, live = ready
    was = live()

    def fail():
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patched:
        _at_operation(patched, number, fail)
        try:  # some only tidy up, and it works without them
            store.restore(roots, first.name, [SAVES, WINDOWS], closed)
        except SavesError as exc:
            assert "as they were" in str(exc) or "nothing was changed" in str(exc)
            assert live() == was
        else:
            assert live() == ({"one": "1", "deep/two": "2", "gone": "g"}, {"w": "w1"})
    assert not store.was_cut_off() or number > 15
    assert first.name in [backup.name for backup in store.backups()]


@pytest.mark.parametrize("number", range(1, 40))
def test_a_restore_that_is_cut_off_is_finished_later(ready, roots, store, monkeypatch, number):
    first, live = ready
    was, wanted = live(), ({"one": "1", "deep/two": "2", "gone": "g"}, {"w": "w1"})
    child = os.fork()
    if not child:
        try:
            _at_operation(monkeypatch, number, lambda: os._exit(7))
            store.restore(roots, first.name, [SAVES, WINDOWS], closed)
        finally:
            os._exit(0)
    os.waitpid(child, 0)
    kept = {text for backup in store.backups() for key in backup.files for text in [backup.path(key).read_text()]}
    lost = {*was[0].values(), *was[1].values()} - kept - {*live()[0].values(), *live()[1].values()}
    assert not lost
    if store.was_cut_off():
        assert store.finish(roots, closed) and live() == wanted
    else:
        assert live() in (was, wanted)
    store.back_up(roots, [SAVES, WINDOWS], BY_USER)
    assert not [path for path in roots.game.rglob(".furokuya-*")] and not store.was_cut_off()
    assert not [path for path in store.folder.iterdir() if path.name.startswith((".new", ".old"))]


def test_saves_made_after_a_cut_off_restore_stay(ready, roots, store):
    first, live = ready
    store.back_up(roots, [SAVES, WINDOWS], BEFORE)
    now = store.backups()[0]
    (store.folder / "restoring.json").write_text(json.dumps({"to": first.name, "before": now.name}))
    put(roots.game / "savedata", 1_700_000_900, one="played since")
    was = live()
    assert store.finish(roots, closed) is False
    assert live() == was and not store.was_cut_off()


def test_names_that_are_not_valid_text(roots, store):
    live = roots.game / "savedata"
    name = os.fsdecode(b"\x83Z\x81[\x83u.dat")
    (live / name).write_text("1")
    first = store.back_up(roots, [SAVES], PLAYED)
    (live / name).unlink()
    store.restore(roots, first.name, [SAVES], closed)
    assert (live / name).read_text() == "1"


def test_what_is_noted_and_a_game_added_again(roots, store):
    assert store.about() == saves.About() and not store.folder.exists()
    store.note(path="/games/lantern", chosen=(SAVES,), auto=False)
    assert Store("900001").about() == saves.About("", "/games/lantern", (SAVES,), False)
    saves.adopt("900002", "/games/lantern", ["900001", "900002"])
    assert not Store("900002").folder.exists()  # both are in the library
    saves.adopt("900002", "/games/lantern", ["900002"])
    assert Store("900002").about().chosen == (SAVES,) and not store.folder.exists()
    assert saves_dir().name == "furokuya-saves"
    with pytest.raises(ValueError):
        Store("../x")
