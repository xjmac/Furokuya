"""The pictures Furokuya keeps in memory are used by download threads and the window thread."""

import threading
import time

from furokuya import cover_art_manager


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
