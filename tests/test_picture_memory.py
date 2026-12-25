"""The pictures VNPM keeps in memory are used by download threads and the window thread."""

import threading
import time

import pytest
from PIL import Image

from vnpatchmanager import cover_art_manager
from vnpatchmanager.cover_art_manager import CoverArtManager


def test_the_memory_cache_can_be_used_by_several_threads():
    """Each step waits in the middle, so without a lock the threads get into each other's way every time."""
    cache = cover_art_manager._PerSizeLRU(lambda: 2)
    inside, most = [], []

    class Slow(cover_art_manager.OrderedDict):
        def move_to_end(self, key, last=True):
            inside.append(1)
            most.append(len(inside))
            time.sleep(0.01)
            super().move_to_end(key, last)
            inside.pop()

    size = (60, 90)
    cache._buckets[size] = Slow({("a", size): 1})
    errors = []

    def use(number):
        try:
            cache[(str(number), size)] = number
            cache.get(("a", size))
            cache.discard(("a", size))
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=use, args=(number,)) for number in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    assert not errors and max(most) == 1


def test_a_picture_that_is_dropped_between_two_looks_is_loaded_again(tmp_path):
    manager = CoverArtManager(cache_dir=tmp_path)
    Image.new("RGB", (600, 900)).save(manager.get_cached_path("900001"))
    manager.get_cover_image("900001", size=(60, 90))
    present = cover_art_manager._PerSizeLRU.__contains__

    def dropped(self, key):
        found = present(self, key)
        self.clear()  # another thread, right after this look
        return found

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(cover_art_manager._PerSizeLRU, "__contains__", dropped)
        assert manager.get_cover_image("900001", size=(60, 90)) is not None
