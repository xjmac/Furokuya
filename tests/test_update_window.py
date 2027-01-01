"""The small Tk window that stands in for Furokuya during an update."""

import tkinter

import pytest
from PIL import Image

from furokuya import update_window


@pytest.mark.parametrize("broken", [False, True])
def test_the_window_shows_the_picture_or_its_own_words(tmp_path, monkeypatch, broken):
    file = tmp_path / "update.png"
    if broken:
        file.write_bytes(b"no picture")
    else:
        Image.new("RGB", (300, 200), "#123456").save(file)
    labels = []
    make = tkinter.Label
    monkeypatch.setattr(tkinter, "Label", lambda *args, **look: labels.append(look) or make(*args, **look))
    update_window.show_until(lambda: True, "9.9.9", "300x200+0+0", str(file), [10, 180, 100])
    assert ["image" in look for look in labels] == ([False, False] if broken else [True])
