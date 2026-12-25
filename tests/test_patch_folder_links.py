"""Links in a patch folder: they may lead to other files of the patch, never out of it."""

from pathlib import Path

import pytest

from tests._games import apply, make_game, make_patch, snapshot
from vnpatchmanager.exceptions import PatchExtractionError, PatchSecurityError

WHOLE = [{"type": "copy_file", "source": ".", "destination": "{game_dir}/"}]
FOLDER = [{"type": "copy_file", "source": "files", "destination": "{game_dir}/"}]
INSTALLER = [{"type": "extract_inno_setup", "source": "files/setup.exe", "destination": "{game_dir}/"}]


@pytest.fixture
def private(tmp_path):
    folder = tmp_path / "private"
    folder.mkdir()
    (folder / "secret.txt").write_text("private")
    return folder


def patch_with(tmp_path: Path, actions: list) -> tuple:
    data = make_patch(tmp_path, {"files/setup.exe": b"MZ", "files/sub/a.txt": b"a"}, actions)
    return data, Path(data["patch_source_dir"])


def assert_refused(tmp_path: Path, data: dict, error, match: str) -> None:
    game = make_game(tmp_path)
    before = snapshot(game)
    logs: list = []
    with pytest.raises(error, match=match):
        apply(tmp_path, game, data, logs)
    assert snapshot(game) == before
    assert not any("step 1" in line for line in logs)  # noticed before any step ran


@pytest.mark.parametrize("actions", [WHOLE, FOLDER, INSTALLER])
@pytest.mark.parametrize("place", ["files/link", "files/sub/link"])
@pytest.mark.parametrize("target", ["", "secret.txt"])
def test_a_link_out_of_the_patch_folder_is_refused(tmp_path, private, actions, place, target):
    data, src = patch_with(tmp_path, actions)
    (src / place).symlink_to(private / target)
    assert_refused(tmp_path, data, PatchSecurityError, f"leads outside the patch folder: {place}")


def test_a_linked_volume_of_a_split_archive_is_refused(tmp_path, private):
    data = make_patch(tmp_path, {"a.part1.rar": b"Rar!"}, [
        {"type": "extract_archive", "source": "a.part1.rar", "destination": "{game_dir}/"},
    ])
    (Path(data["patch_source_dir"]) / "a.part2.rar").symlink_to(private / "secret.txt")
    assert_refused(tmp_path, data, PatchSecurityError, "outside the patch folder")


def test_nothing_is_copied_when_a_later_folder_holds_such_a_link(tmp_path, private, monkeypatch):
    from vnpatchmanager import patch_execution

    data, src = patch_with(tmp_path, [
        {"type": "copy_file", "source": "first", "destination": "{game_dir}/"},
        {"type": "copy_file", "source": "second", "destination": "{game_dir}/"},
    ])
    for name in ("first", "second"):
        (src / name).mkdir()
        (src / name / "x.txt").write_text(name)
    (src / "second" / "link").symlink_to(private)
    copied: list = []
    monkeypatch.setattr(patch_execution._LocalPatchSource, "copy_tree", lambda _self, rel, _dest: copied.append(rel))
    assert_refused(tmp_path, data, PatchSecurityError, "leads outside the patch folder: second/link")
    assert copied == []


@pytest.mark.parametrize("through_a_link", [False, True])
def test_links_inside_the_patch_folder_are_followed(tmp_path, through_a_link):
    data, src = patch_with(tmp_path, FOLDER)
    (src / "shared").mkdir()
    (src / "shared" / "voice.ogg").write_bytes(b"voice")
    (src / "files" / "voices").symlink_to("../shared")
    (src / "files" / "b.txt").symlink_to("sub/a.txt")
    if through_a_link:
        (tmp_path / "patches" / "linked").symlink_to(src)
        data["patch_source_dir"] = str(tmp_path / "patches" / "linked")
    game = make_game(tmp_path)
    assert apply(tmp_path, game, data) is True
    assert (game / "voices" / "voice.ogg").read_bytes() == b"voice"
    assert (game / "b.txt").read_bytes() == b"a"
    assert not any(path.is_symlink() for path in game.rglob("*"))


@pytest.mark.parametrize("target", [".", "..", "../sub"])
def test_a_link_to_a_folder_above_it_is_refused(tmp_path, target):
    data, src = patch_with(tmp_path, FOLDER)
    (src / "files" / "sub" / "round").symlink_to(target)
    assert_refused(tmp_path, data, PatchSecurityError, "leads back to its own folder")


def test_a_dead_link_is_reported(tmp_path):
    data, src = patch_with(tmp_path, FOLDER)
    (src / "files" / "dead").symlink_to("gone.txt")
    assert_refused(tmp_path, data, PatchExtractionError, "link to something that is not there: files/dead")
