"""docs/PATCH_JSON.md is all the author of a patch has: its examples work, and nothing is left out."""

import json
import re
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from vnpatchmanager import patch_manifest
from vnpatchmanager.patch_execution import PatchExecutionEngine
from vnpatchmanager.patch_repository import PatchRepository

ROOT = Path(__file__).resolve().parents[1]
DOCUMENT = (ROOT / "docs" / "PATCH_JSON.md").read_text(encoding="utf-8")
EXAMPLES = [json.loads(text) for text in re.findall(r"^```json\n(.*?)^```", DOCUMENT, re.M | re.S)]
WHOLE = [example for example in EXAMPLES if "actions" in example]
STEPS = [example for example in EXAMPLES if "type" in example]
TYPES = {"copy_file", "extract_archive", "extract_inno_setup", "run_proton_executable"}


def _parsed(steps):
    raw = json.dumps({"steam_app_id": 900001, "actions": steps}).encode()
    return patch_manifest.parse_manifest(raw)["actions"]


def test_the_whole_example_is_a_good_file():
    example, = WHOLE
    assert patch_manifest.parse_manifest(json.dumps(example).encode()) == example


def test_every_action_has_its_own_part_and_an_example():
    assert _parsed(STEPS) == STEPS
    assert {step["type"] for step in STEPS} == TYPES
    assert set(re.findall(r"^### `(\w+)`", DOCUMENT, re.M)) == TYPES
    engine = Path(PatchExecutionEngine.apply_patch.__code__.co_filename).read_text(encoding="utf-8")
    assert set(re.findall(r"if action_type == '(\w+)'", engine)) == TYPES


@pytest.mark.parametrize("step", STEPS, ids=lambda step: step["type"])
def test_every_path_of_an_example_stays_in_its_folder(step, tmp_path):
    PatchExecutionEngine._resolve_action_source(step["source"], tmp_path)
    PatchExecutionEngine._resolve_action_destination(step.get("destination"), tmp_path)


def test_no_example_puts_quotes_around_the_folder():
    args = [arg for step in STEPS for arg in step.get("args", [])]
    assert "/DIR={game_dir_win}" in args
    assert not any('"' in arg or "'" in arg for arg in args)


def test_every_key_the_parser_checks_is_explained():
    for key in ("steam_app_id", "game_name", "title", "actions", "type", "source", "destination", "args"):
        assert f"`{key}`" in DOCUMENT


def _apply(tmp_path, monkeypatch, steps):
    """Find the patch in its folder and apply it, as the window does. Returns the names in the game folder."""
    monkeypatch.setattr("vnpatchmanager.patch_execution.PATCH_SOURCE_ROOT", tmp_path / "cache")
    patches, game = tmp_path / "patches", tmp_path / "game"
    (patches / "a" / "extra").mkdir(parents=True)
    (game / "game").mkdir(parents=True)
    (game / "Sample.exe").write_bytes(b"MZ")
    (patches / "a" / "adult.xp3").write_bytes(b"adult")
    (patches / "a" / "extra" / "adult.rpa").write_bytes(b"rpa")
    with zipfile.ZipFile(patches / "a" / "Sample VN Patch.zip", "w") as archive:
        archive.writestr("data/new.bin", b"new")
    (patches / "a" / "patch.json").write_text(json.dumps({"steam_app_id": 900001, "actions": steps}), encoding="utf-8")
    config = SimpleNamespace(config={"mode": "local", "local_path": str(patches)})
    repo = PatchRepository(config)
    repo.refresh_patches()
    record = {"name": "Sample VN", "path": str(game), "steam_app_id": "900001", "is_installed": True}
    assert PatchExecutionEngine.apply_patch(record, repo.available_patches["900001"], config, lambda _line: None)
    return {
        path.relative_to(game).as_posix() for path in game.rglob("*")
        if path.is_file() and not path.relative_to(game).parts[0].startswith(".")
    } - {"Sample.exe"}


def test_the_examples_put_the_files_where_the_text_says(tmp_path, monkeypatch):
    copies = [step for step in STEPS if step["type"] in ("copy_file", "extract_archive")]
    assert _apply(tmp_path, monkeypatch, WHOLE[0]["actions"] + copies) == {
        "data/new.bin", "game/adult.rpa", "adult.xp3", "patch2.xp3",
    }


@pytest.mark.parametrize("destination, place", [
    (None, "adult.xp3"), ("game/", "game/adult.xp3"), ("{game_dir}/game", "game/adult.xp3"),
    ("GAME\\", "game/adult.xp3"), ("new.xp3", "new.xp3"),
])
def test_what_the_text_says_about_a_destination(tmp_path, monkeypatch, destination, place):
    step = {"type": "copy_file", "source": "ADULT.xp3"}
    if destination is not None:
        step["destination"] = destination
    assert _apply(tmp_path, monkeypatch, [step]) == {place}
