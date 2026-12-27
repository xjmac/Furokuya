"""How far the patch is that Furokuya applies right now, in the words of the window."""

from dataclasses import dataclass

from ..types import Progress

STEPS = (
    "Get the patch ready",
    "Apply it to a copy of the game",
    "Save a backup of the original game",
    "Put the patched game in place",
)
_NOW = ("Getting the patch ready", "Applying the patch", "Saving a backup", "Putting the game in place")
_APPLYING = 2


@dataclass
class PatchRun:
    """``step`` counts from 1. ``total`` is 0 while nobody knows how much there is to do."""

    app_id: str
    name: str
    has_installer: bool = False  # a Windows program of the patch, which says nothing about its progress
    step: int = 1
    done: int = 0
    total: int = 0
    ended: bool = False  # Furokuya looks at the result

    def hear(self, line: Progress) -> None:
        if line.step:
            self.step = line.step
        self.done, self.total = line.done, line.total

    @property
    def share(self) -> float:
        """From 0 to 1, or -1 when it is not known."""
        if self.ended:
            return 1.0
        return self.done / self.total if self.total else -1.0

    @property
    def percent(self) -> str:
        return f"{int(self.share * 100)}%" if self.share >= 0 else ""

    @property
    def step_text(self) -> str:
        return "All 4 steps are done" if self.ended else f"Step {self.step} of {len(STEPS)}"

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

    def in_one_line(self) -> str:
        """For the footer, while something else is on the screen."""
        files = f", {self.done:,} of {self.total:,} files" if self.total and not self.ended else ""
        return f"Patching {self.name}: {self.step_text[0].lower()}{self.step_text[1:]}{files}."
