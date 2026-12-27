"""A clock for the tests of time limits. How fast the computer is does not matter to it."""

import threading
import time


class Clock:
    """Stands in for the module ``time`` in one module of Furokuya. ``monotonic`` moves only with ``advance``.

    The thread that keeps a limit looks at the clock when it begins to wait, and again and again
    after that. The methods below are for the thread it waits for.
    """

    def __init__(self):
        self.now = 1000.0
        self._looks = 0
        self._looked = threading.Condition()

    def __getattr__(self, name):
        return getattr(time, name)

    def monotonic(self):
        with self._looked:
            self._looks += 1
            self._looked.notify_all()
            return self.now

    def advance(self, seconds, looks=2):
        """Let time pass, and wait until it was looked at.

        The first look may be the one that begins the wait, or belong to what was before. The
        second one counts.
        """
        with self._looked:
            self.now += seconds
            enough = self._looks + looks
            assert self._looked.wait_for(lambda: self._looks >= enough, 20), "nobody looks at the clock"

    def pass_limit(self, limit):
        """Let a little more than ``limit`` seconds pass while nothing happens."""
        self.advance(0)
        self.advance(limit * 0.9)
        self.advance(limit * 0.2, looks=1)  # the one that ends the wait
