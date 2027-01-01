"""Settings of LunaTranslator that a removal kept can be deleted later, with a question of their own."""

import pytest

from furokuya import luna


@pytest.fixture
def install():
    """An installed LunaTranslator with settings."""
    exe = luna.luna_exe_path()
    for path in (exe, exe.parent / "userconfig" / "history.db", exe.parent / "cache" / "model.bin"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
    return luna.luna_install_dir()


def test_what_counts_as_kept(install):
    assert not luna.has_kept_settings()  # still installed
    luna.remove_luna()
    assert luna.has_kept_settings()
    luna.remove_luna(wipe_userconfig=True)
    assert not luna.has_kept_settings()


@pytest.mark.parametrize("name", ["lunatranslator-userconfig.furokuya-keep", "lunatranslator-settings.furokuya-found"])
def test_settings_beside_the_install_folder_count(name):
    folder = luna.luna_install_dir().parent / name
    folder.mkdir(parents=True)
    assert luna.has_kept_settings()
    luna.remove_luna(wipe_userconfig=True)
    assert not folder.exists() and not luna.has_kept_settings()
