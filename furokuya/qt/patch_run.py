"""How far the patch is that Furokuya applies right now, in the words of the window."""

from dataclasses import dataclass
from typing import Optional, Tuple

from ..types import PATCH_BACK_UP, Progress

STEPS = (
    "Get the patch ready",
    "Apply it to a copy of the game",
    "Save a backup of the original game",
    "Put the patched game in place",
)
_NOW = ("Getting the patch ready", "Applying the patch", "Saving a backup", "Putting the game in place")
_APPLYING, _PUTTING_IN_PLACE = 2, 4
_LONGEST_REASON = 90  # on the strip; the whole one is a press away


class Counted:
    """Something that goes on step by step, with files to count in some of the steps."""

    word: str  # on the strip
    step: int  # counts from 1
    done: int
    total: int  # 0 while nobody knows how much there is to do
    ended: bool

    @property
    def steps(self) -> Tuple[Tuple[int, str], ...]:
        raise NotImplementedError

    @property
    def step_text(self) -> str:
        raise NotImplementedError

    @property
    def now(self) -> str:
        raise NotImplementedError

    @property
    def count(self) -> str:
        raise NotImplementedError

    @property
    def share(self) -> float:
        """From 0 to 1, or -1 when it is not known."""
        if self.ended:
            return 1.0
        return self.done / self.total if self.total else -1.0

    @property
    def percent(self) -> str:
        return f"{int(self.share * 100)}%" if self.share >= 0 else ""


@dataclass
class PatchRun(Counted):
    """``step`` counts from 1. ``total`` is 0 while nobody knows how much there is to do."""

    app_id: str
    name: str
    saves_backup: bool = True  # or uses the one that is there
    has_installer: bool = False  # a Windows program of the patch, which says nothing about its progress
    step: int = 1
    done: int = 0
    total: int = 0
    ended: bool = False  # Furokuya looks at the result
    files: int = 0  # the most it counted in one step
    worked: Optional[bool] = None  # the result, once there is one
    problem: str = ""  # why it did not work
    more: str = ""  # and where there is more about it

    word = "Patching"

    def hear(self, line: Progress) -> None:
        if line.step:
            self.step = line.step
        self.done, self.total = line.done, line.total
        self.files = max(self.files, line.total)

    @property
    def steps(self) -> Tuple[Tuple[int, str], ...]:
        """The steps of this patch, each with the number ``step`` has for it."""
        return tuple(
            (number, text) for number, text in enumerate(STEPS, 1) if self.saves_backup or number != PATCH_BACK_UP
        )

    @property
    def step_text(self) -> str:
        if self.ended:
            return f"All {len(self.steps)} steps are done"
        return f"Step {sum(number <= self.step for number, _text in self.steps)} of {len(self.steps)}"

    @property
    def now(self) -> str:
        return "Checking the game" if self.ended else _NOW[self.step - 1]

    @property
    def count(self) -> str:
        if self.ended:
            return "Done"
        if self.total:
            return f"{self.done:,} of {self.total:,} files"
        if self.has_installer and self.step == _APPLYING:
            return "The installer doesn't say how far it is"
        return "This can take a while"

    def result_lines(self, has_backup: bool) -> Tuple[str, str]:
        """What the page says once it is over."""
        if self.worked:
            files = f"{self.files:,} files done." if self.files else "The patch is in place."
            return files, "A backup is saved, so the patch can be undone." if has_backup else "There is no backup of the original game."
        # Until the last step only a copy of the game is worked on.
        kept = self.step < _PUTTING_IN_PLACE
        return self._reason(), "Your game's files were not changed." if kept else "The details say what happened to your game."

    def _reason(self) -> str:
        """The first sentence, or as much of it as fits."""
        line = " ".join(self.problem.strip().split("\n")[0].split())
        first, stop, _rest = line.partition(". ")
        text = first + stop.strip()
        if len(text) <= _LONGEST_REASON:
            return text
        return text[:_LONGEST_REASON].rsplit(" ", 1)[0].rstrip(" ,.:;") + "…"

    def in_one_line(self) -> str:
        """For the footer, while something else is on the screen."""
        files = f", {self.done:,} of {self.total:,} files" if self.total and not self.ended else ""
        return f"Patching {self.name}: {self.step_text[0].lower()}{self.step_text[1:]}{files}."
