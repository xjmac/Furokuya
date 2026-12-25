"""A ``patch.json`` with a mistake is named to the user, and never ends the scan."""

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from vnpatchmanager.patch_execution import PatchExecutionEngine
from vnpatchmanager.patch_manifest import MAX_MANIFEST_BYTES, ManifestError, parse_manifest
from vnpatchmanager.patch_repository import PatchRepository

SCANNER = "vnpatchmanager.steam_scanner.SteamScanner."


def raw(**data) -> bytes:
    return json.dumps(data).encode()


STEP = {"type": "copy_file", "source": "a", "destination": "{game_dir}/"}


@pytest.mark.parametrize("content", [
    raw(steam_app_id=900001, actions=[STEP]),
    b"\xef\xbb\xbf" + raw(steam_app_id=900001, actions=[STEP]),
    raw(steam_app_id=900001, actions=[STEP]).decode().encode("utf-16"),
    raw(steam_app_id=900001, actions=[STEP], title=None, extra={"kept": [1]}),
    raw(steam_app_id=900001, actions=[{**STEP, "type": "run_proton_executable", "args": ["/S"]}]),
])
def test_a_good_file(content):
    data = parse_manifest(content)
    assert data["steam_app_id"] == 900001 and data["actions"][0]["source"] == "a"


def test_an_id_as_text_loses_its_spaces():
    assert parse_manifest(raw(steam_app_id=" 900001 "))["steam_app_id"] == "900001"


NO_GAME = [
    (b"", "not valid JSON"),
    (b"{ corrupt", "not valid JSON"),
    (b"[1]", "not a JSON object"),
    (b'"text"', "not a JSON object"),
    (b"null", "not a JSON object"),
    ('{"steam_app_id": 900001, "title": "物語"}'.encode("cp932"), "not saved as UTF-8"),
    (b"[" * 200_000, "nested too deeply"),
    (b'{"steam_app_id": 1' + b" " * MAX_MANIFEST_BYTES + b"}", "larger than 1 MB"),
    (raw(title="No id"), "no steam_app_id"),
    *((raw(steam_app_id=wrong), "positive whole number")
      for wrong in (0, -5, 1.5, True, "", "abc", "²", "1" * 5000, 2**33, [1], {"a": 1})),
]
BAD_STEPS = [
    (raw(steam_app_id=1, actions=None), "actions are not a list"),
    (raw(steam_app_id=1, actions={"a": 1}), "actions are not a list"),
    (raw(steam_app_id=1, actions=["copy it"]), "step 1 is not an object"),
    (raw(steam_app_id=1, actions=[STEP, {**STEP, "source": None}]), 'step 2 has a "source" that is not text'),
    (raw(steam_app_id=1, actions=[{**STEP, "destination": 5}]), "destination"),
    (raw(steam_app_id=1, actions=[{**STEP, "source": "\ud800"}]), "source"),
    (raw(steam_app_id=1, actions=[{**STEP, "args": "/S"}]), "args"),
    (raw(steam_app_id=1, actions=[{**STEP, "args": [1]}]), "args"),
    (raw(steam_app_id=1, game_name=["x"]), "game_name is not text"),
]


@pytest.mark.parametrize("content, why, guess", [(*c, True) for c in NO_GAME] + [(*c, False) for c in BAD_STEPS])
def test_what_is_wrong_is_named(content, why, guess):
    with pytest.raises(ManifestError) as error:
        parse_manifest(content)
    assert why in str(error.value)
    assert error.value.guess is guess


# ------------------------------------------------ in a scan


@pytest.fixture(autouse=True)
def installed():
    games = {"900001": {"name": "Sample VN", "is_installed": True}}
    with patch(SCANNER + "get_installed_games", side_effect=lambda: {k: dict(v) for k, v in games.items()}), \
            patch(SCANNER + "get_owned_games", return_value={}):
        yield


def scan(root):
    repo = PatchRepository(SimpleNamespace(config={"mode": "local", "local_path": str(root)}))
    repo.refresh_patches()
    return repo


@pytest.mark.parametrize("content", [c for c, _why in NO_GAME + BAD_STEPS])
def test_a_bad_file_does_not_hide_the_other_patches(tmp_path, content):
    for folder, text in (("aa", content), ("bb", raw(steam_app_id=900002, actions=[STEP]))):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "patch.json").write_bytes(text)
    repo = scan(tmp_path)
    assert set(repo.available_patches) == {"900002"}
    warning, = repo.scan_warnings
    assert str(tmp_path / "aa") in warning


@pytest.mark.parametrize("content, offered", [(raw(title="No id"), True), (raw(steam_app_id=900001, actions=[7]), False)])
def test_steps_are_made_up_only_when_the_file_names_no_game(tmp_path, content, offered):
    folder = tmp_path / "Sample VN"
    folder.mkdir()
    (folder / "patch.json").write_bytes(content)
    (folder / "adult.xp3").write_bytes(b"x")
    assert ("900001" in scan(tmp_path).available_patches) is offered


# ------------------------------------------------ the state of a game


@pytest.mark.parametrize("actions", [None, "x", ["x"], [{"type": "copy_file", "source": None}],
                                     [{"type": "copy_file", "source": "a", "destination": 5}]])
def test_the_state_of_a_game_survives_a_bad_step(tmp_path, actions):
    good = [{"type": "copy_file", "source": "extra.rpa", "destination": "{game_dir}/"}]
    (tmp_path / "game").mkdir()
    (tmp_path / "game" / "extra.rpa").write_text("x")
    data = {"patch_source_dir": str(tmp_path / "gone"), "actions": actions}
    assert PatchExecutionEngine.get_patch_status(tmp_path / "game", data) is False
    if isinstance(actions, list):
        data["actions"] = actions + good
        assert PatchExecutionEngine.get_patch_status(tmp_path / "game", data) is True
