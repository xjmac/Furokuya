"""The art of Furokuya's own Steam shortcut: a reinstall keeps what the user picked, an uninstall leaves nothing."""

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest
import vdf

from scripts import add_to_steam
from furokuya import steam_guard

LAUNCHER = Path("/home/user/furokuya/bin/furokuya")
SOURCES = {
    "steam_grid_portrait.jpg": "{}p.jpg", "steam_grid_landscape.jpg": "{}.jpg", "steam_hero.jpg": "{}_hero.jpg",
    "steam_logo.png": "{}_logo.png", "steam_icon.jpg": "{}_icon.jpg",
}


@pytest.fixture
def steam(tmp_path, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    user = tmp_path / "Steam" / "userdata" / "10001"
    grid = user / "config" / "grid"
    grid.mkdir(parents=True)
    assets = tmp_path / "assets"
    assets.mkdir()
    for name in SOURCES:
        (assets / name).write_bytes(b"made by Furokuya")
    app_id = add_to_steam.calculate_shortcut_appid(str(LAUNCHER), add_to_steam.APP_NAME)[1]
    return SimpleNamespace(user=user, grid=grid, assets=assets, app_id=app_id)


def _install(steam) -> None:
    assert add_to_steam.register_shortcut(LAUNCHER, steam.assets, [steam.user]) == 1


def _art(steam) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in steam.grid.iterdir()}


def test_a_first_install_fills_every_slot(steam):
    _install(steam)
    assert _art(steam) == {name.format(steam.app_id): b"made by Furokuya" for name in SOURCES.values()}


@pytest.mark.parametrize("ending", ["p.jpg", "p.png", ".webp", "_hero.png", "_logo.png", "_icon.ico"])
def test_a_reinstall_keeps_the_art_the_user_picked(steam, ending):
    _install(steam)
    slot = ending.split(".")[0]
    for path in steam.grid.glob(f"{steam.app_id}{slot}.*"):
        path.unlink()
    (steam.grid / f"{steam.app_id}{ending}").write_bytes(b"picked by the user")
    before = _art(steam)
    _install(steam)
    assert _art(steam) == before


def test_a_reinstall_fills_a_slot_that_is_empty(steam):
    _install(steam)
    (steam.grid / f"{steam.app_id}p.jpg").unlink()
    _install(steam)
    assert _art(steam)[f"{steam.app_id}p.jpg"] == b"made by Furokuya"


@pytest.fixture
def old_art(monkeypatch) -> bytes:
    """A picture that an earlier version put in Steam."""
    picture = b"made by an earlier Furokuya"
    monkeypatch.setattr(add_to_steam, "OLD_ART", {hashlib.sha256(picture).hexdigest()})
    return picture


def test_a_reinstall_replaces_furokuyas_own_old_pictures(steam, old_art):
    for name in SOURCES.values():
        (steam.grid / name.format(steam.app_id)).write_bytes(old_art)
    other_app = steam.grid / "4000000001p.jpg"
    other_app.write_bytes(old_art)
    _install(steam)
    assert _art(steam) == {
        **{name.format(steam.app_id): b"made by Furokuya" for name in SOURCES.values()}, other_app.name: old_art,
    }


def test_a_reinstall_keeps_an_old_picture_that_was_edited(steam, old_art):
    edited = steam.grid / f"{steam.app_id}_hero.jpg"
    edited.write_bytes(old_art + b".")
    _install(steam)
    assert edited.read_bytes() == old_art + b"."


def test_a_reinstall_leaves_a_slot_alone_when_a_picked_picture_is_beside_the_old_one(steam, old_art):
    ours, picked = steam.grid / f"{steam.app_id}p.jpg", steam.grid / f"{steam.app_id}p.png"
    ours.write_bytes(old_art)
    picked.write_bytes(b"picked by the user")
    _install(steam)
    assert (ours.read_bytes(), picked.read_bytes()) == (old_art, b"picked by the user")


def test_a_reinstall_leaves_a_link_to_a_picture_alone(steam, old_art, tmp_path):
    picture = tmp_path / "mine.jpg"
    picture.write_bytes(old_art)
    link = steam.grid / f"{steam.app_id}.jpg"
    link.symlink_to(picture)
    _install(steam)
    assert link.is_symlink() and picture.read_bytes() == old_art


def test_the_hash_of_every_replaced_steam_picture_is_kept():
    """Changed a Steam picture? Move its hash from here to OLD_ART, and put the new one here."""
    shipped = {
        "steam_grid_portrait.jpg": "eb71643a4d9b287b6766c608e546144a1b4863be5d43c01e6c7c9f27b04357c0",
        "steam_grid_landscape.jpg": "acfe32dd6c1205afa32801033f6cade51b3c9ee00e5aa8ca5885f1090d133087",
        "steam_hero.jpg": "4cdedc72dea90d8edb4a0d2ef85fc237bffa5bcd79f0f700bb049e80841f3090",
        "steam_logo.png": "26faac56847e62efb9ec6ddaaf167cd6eeb02eb10ac9df4da905321c0296a1cf",
        "steam_icon.jpg": "bd5e694e50f1c5a15d6d502325b550ad2efdaf0c46874833acc621cbd9c5d8be",
    }
    assets = Path(add_to_steam.__file__).resolve().parent.parent / "assets"
    assert {name: hashlib.sha256((assets / name).read_bytes()).hexdigest() for name in SOURCES} == shipped
    assert not add_to_steam.OLD_ART & set(shipped.values())


@pytest.mark.parametrize("remove", [
    lambda steam: add_to_steam.remove_shortcut(LAUNCHER, [steam.user]) == 1,
    lambda steam: add_to_steam.remove_own_shortcuts(LAUNCHER, [steam.user]) == (1, []),
])
def test_removing_deletes_every_format_and_no_other_art(steam, remove):
    _install(steam)
    (steam.grid / f"{steam.app_id}_hero.jpg").rename(steam.grid / f"{steam.app_id}_hero.png")
    (steam.grid / "900001p.png").write_bytes(b"another game")
    assert remove(steam)
    assert _art(steam) == {"900001p.png": b"another game"}


@pytest.mark.parametrize("remove", [
    lambda steam: add_to_steam.remove_shortcut(LAUNCHER, [steam.user]) == 1,
    lambda steam: add_to_steam.remove_own_shortcuts(LAUNCHER, [steam.user]) == (1, []),
])
def test_removing_keeps_art_that_another_shortcut_uses(steam, remove):
    shared = 0x80000001
    entries = [
        {"appid": shared - 0x100000000, "AppName": add_to_steam.APP_NAME, "Exe": f'"{LAUNCHER}"'},
        {"appid": shared - 0x100000000, "AppName": "Another", "Exe": '"/usr/bin/true"'},
    ]
    (steam.user / "config" / "shortcuts.vdf").write_bytes(
        vdf.binary_dumps({"shortcuts": {str(index): entry for index, entry in enumerate(entries)}})
    )
    for app_id in (shared, steam.app_id):
        (steam.grid / f"{app_id}p.jpg").write_bytes(b"art")
    assert remove(steam)
    assert _art(steam) == {f"{shared}p.jpg": b"art"}
