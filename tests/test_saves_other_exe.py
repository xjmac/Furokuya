"""The folder of a game that is not from Steam is the one of its .exe. Its saves stay where they are when that changes."""

import json
import os
import shutil

import pytest

from furokuya.save_places import ANYWHERE, GAME, Place, folder_of, look, roots_of
from furokuya.saves import BEFORE, BY_USER, PLAYED, SavesError, Store, places_now


@pytest.fixture
def store():
    return Store("900001")


class Game:
    """What the window does, with a game whose folder changes."""

    def __init__(self, store, top):
        self.store, self.top = store, top
        for folder in ("", "bin"):
            (top / folder).mkdir(parents=True, exist_ok=True)
            (top / folder / "game.exe").write_bytes(b"MZ")

    def starts_in(self, folder):
        self.path = folder
        self.store.is_in(str(folder))
        self.roots = roots_of(folder, None, None)

    def places(self):
        return places_now(self.store, lambda: look(self.roots, "Lantern"))[0]

    def back_up(self, why=PLAYED):
        self.store.note(path=str(self.path))
        return self.store.back_up(self.roots, self.places(), why)

    def restore(self, backup):
        return self.store.restore(self.roots, backup.name, self.places(), lambda: None)

    def moves(self, top, then):
        shutil.move(self.top, top)
        self.top = top
        self.starts_in(then)


def put(path, text, when=1_700_000_000):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    os.utime(path, (when, when))


def all_saves(tmp_path):
    return {path.relative_to(tmp_path).as_posix(): path.read_text() for path in tmp_path.rglob("one*") if "furokuya" not in path.as_posix()}


@pytest.fixture
def game(store, tmp_path):
    return Game(store, tmp_path / "a" / "Lantern")


@pytest.mark.parametrize("chosen", [False, True])
@pytest.mark.parametrize("before, after, saves", [
    ("", "bin", "bin/save"), ("", "bin", "save"), ("bin", "", "bin/save"),
])
def test_an_old_backup_goes_back_to_where_the_saves_are(game, store, tmp_path, before, after, saves, chosen):
    save = game.top / saves / "one.dat"
    put(save, "1")
    game.starts_in(game.top / before)
    if chosen:
        store.note(path=str(game.path), chosen=game.places())
    first = game.back_up()
    game.starts_in(game.top / after)
    put(save, "2", 1_700_000_100)
    second = game.back_up()
    assert [file.size for file in second.files.values()] == [1]  # the same saves are still backed up
    put(save, "3", 1_700_000_200)
    now = game.restore(first)
    assert all_saves(tmp_path) == {f"a/Lantern/{saves}/one.dat": "1"}
    assert now.why == BEFORE and len(now.files) == 1  # and not twice, by two names
    game.restore(second)
    assert all_saves(tmp_path) == {f"a/Lantern/{saves}/one.dat": "2"}
    game.starts_in(game.top / before)  # and back again
    game.restore(now)
    assert all_saves(tmp_path) == {f"a/Lantern/{saves}/one.dat": "3"}


@pytest.mark.parametrize("before, after", [("", "bin"), ("bin", "")])
def test_files_that_only_count_beside_the_game_still_do(game, tmp_path, before, after):
    """NScripter's names count only directly in the folder of the game."""
    folder = game.top / before
    put(folder / "save1.dat", "1")
    game.starts_in(folder)
    first = game.back_up()
    assert first.places[0].named
    game.starts_in(game.top / after)
    put(folder / "save1.dat", "2", 1_700_000_100)
    put(folder / "save2.dat", "2", 1_700_000_100)
    game.restore(first)
    assert (folder / "save1.dat").read_text() == "1" and not (folder / "save2.dat").exists()
    assert (folder / "game.exe").exists()


@pytest.mark.parametrize("chosen", [False, True])
def test_a_game_that_was_only_moved(game, store, tmp_path, chosen):
    put(game.top / "save" / "one.dat", "1")
    game.starts_in(game.top)
    if chosen:
        store.note(path=str(game.path), chosen=game.places())
    first = game.back_up()
    game.moves(tmp_path / "b" / "Other name", tmp_path / "b" / "Other name")
    assert game.places() == (Place(GAME, "save"),)
    put(game.top / "save" / "one.dat", "2", 1_700_000_100)
    game.restore(first)
    assert all_saves(tmp_path) == {"b/Other name/save/one.dat": "1"}


def test_a_copy_that_is_played_elsewhere(game, tmp_path):
    put(game.top / "save" / "one.dat", "1")
    game.starts_in(game.top)
    first = game.back_up()
    other = tmp_path / "b" / "Lantern"
    shutil.copytree(game.top, other)
    game.starts_in(other)
    put(other / "save" / "one.dat", "2", 1_700_000_100)
    game.restore(first)
    assert all_saves(tmp_path) == {"a/Lantern/save/one.dat": "1", "b/Lantern/save/one.dat": "1"}


def test_another_exe_and_then_moved_twice(game, store, tmp_path):
    put(game.top / "save" / "one.dat", "1")
    game.starts_in(game.top)
    store.note(path=str(game.path), chosen=game.places())
    backups = [game.back_up()]
    game.starts_in(game.top / "bin")
    for number, drive in enumerate("bcd"):
        put(game.top / "save" / "one.dat", f"{number} later", 1_700_000_100 + number)
        backups.append(game.back_up())
        game.moves(tmp_path / drive / "Lantern", tmp_path / drive / "Lantern" / "bin")
    for backup, text in zip(backups, ("1", "0 later", "1 later", "2 later")):
        game.restore(backup)
        assert all_saves(tmp_path) == {"d/Lantern/save/one.dat": text}


def test_nothing_is_guessed_when_only_a_part_was_moved(game, store, tmp_path):
    put(game.top / "save" / "one.dat", "1")
    game.starts_in(game.top)
    store.note(path=str(game.path), chosen=game.places())
    first = game.back_up()
    game.starts_in(game.top / "bin")
    shutil.move(game.top / "bin", tmp_path / "b" / "bin")
    shutil.rmtree(game.top)
    put(tmp_path / "b" / "save" / "one.dat", "of something else")
    game.starts_in(tmp_path / "b" / "bin")
    assert game.places() == ()
    with pytest.raises(SavesError, match="not there now"):
        game.restore(first)
    assert all_saves(tmp_path) == {"b/save/one.dat": "of something else"}


def test_a_restore_that_was_cut_off_before_the_exe_changed(game, store, tmp_path):
    save = game.top / "bin" / "save" / "one.dat"
    put(save, "1")
    game.starts_in(game.top)
    first = game.back_up()
    put(save, "2", 1_700_000_100)
    now = game.back_up(BY_USER)
    (store.folder / "restoring.json").write_text(json.dumps({"to": first.name, "before": now.name}))
    game.starts_in(game.top / "bin")
    assert store.finish(game.roots, lambda: None)
    assert all_saves(tmp_path) == {"a/Lantern/bin/save/one.dat": "1"}


def test_places_that_do_not_depend_on_the_game_stay(game, store, tmp_path):
    other = Place(ANYWHERE, str(tmp_path / "mine"))
    game.starts_in(game.top)
    store.note(path=str(game.path), chosen=(other,))
    game.starts_in(game.top / "bin")
    assert store.about().chosen == (other,) and folder_of(other, game.roots) == tmp_path / "mine"
