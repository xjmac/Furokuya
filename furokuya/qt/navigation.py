"""The rows of one screen, and which control has the focus.

A page replaces the rows. This object walks them. The page does not decide where a press goes.
"""

from typing import Dict, List, Optional

from ..controller_manager import ACTION_DOWN, ACTION_RIGHT, ACTION_UP
from .focus import MOVES, Control, Section, ends_row, step

# A key or a click this soon after a pad press is Steam Input repeating that press.
PAD_ECHO_S = 0.5
# FocusIn and FocusOut arrive as a pair when focus only moved inside the window.
PAD_FOCUS_SETTLE_MS = 100
# The pointer has to rest this long on a card before that card is selected.
POINT_MS = 120
# L2, R2, the right stick and the wheel move the list by this many units.
SCROLL_STEPS = 3
# One notch of the wheel goes this many units, and past at least this much of a row of covers.
WHEEL_STEPS = 2.5
WHEEL_ROW = 0.5
# Notches this close together make each one go further, up to this many times as far.
WHEEL_WINDOW_S = 0.25
WHEEL_FASTEST = 2.75


class Screen:
    """The sections that are showing, and the index each one remembers."""

    def __init__(self) -> None:
        self.sections: List[Section] = []
        self.zone = "LIBRARY"
        self.memory: Dict[str, int] = {}

    def shown(self) -> List[Section]:
        return [section for section in self.sections if section.shown and section.controls]

    def section_for(self, zone: str = "") -> Optional[Section]:
        wanted = zone or self.zone
        for section in self.shown():
            if section.zone == wanted:
                return section
        return None

    def index_in(self, section: Section) -> int:
        if not section.remembers:
            return 0
        return int(self.memory.get(section.remembers, 0))

    def focused(self) -> Optional[Control]:
        section = self.section_for()
        if section is None:
            return None
        controls = section.controls
        index = self.index_in(section)
        if 0 <= index < len(controls):
            return controls[index]
        return None

    def focus_on(self, name: str) -> bool:
        """Give the focus to the control with this name. False when the screen has none."""
        for section in self.shown():
            for index, control in enumerate(section.controls):
                if control.name == name:
                    self.zone = section.zone
                    if section.remembers:
                        self.memory[section.remembers] = index
                    return True
        return False

    def control_named(self, widget: str) -> Optional[Control]:
        for section in self.shown():
            for control in section.controls:
                if control.widget == widget:
                    return control
        return None

    def move(self, action: str) -> str:
        """Walk one press. ``moved`` when the focused control changed, ``beside`` when Right
        entered the section beside the row, ``stay`` when the press had nowhere to go.
        """
        if action not in MOVES:
            return "stay"
        sections = self.shown()
        if not sections:
            return "stay"
        section = self.section_for()
        if section is None:
            # Nothing on this screen has the focus yet: every direction takes the first control.
            section = sections[0]
            self.zone = section.zone
            if section.remembers:
                self.memory[section.remembers] = 0
            return "moved"
        index = self.index_in(section)
        if index < 0:
            if section.remembers:
                self.memory[section.remembers] = 0
            return "moved"
        if action == ACTION_RIGHT and section.beside and ends_row(section.rows, index) and section.beside():
            return "beside"
        before = (self.zone, self.index_in(section), id(section))
        target = step(section.rows, index, action)
        if target is None and action in (ACTION_UP, ACTION_DOWN):
            nxt = sections.index(section) + (1 if action == ACTION_DOWN else -1)
            if 0 <= nxt < len(sections):
                section = sections[nxt]
                self.zone = section.zone
                landed = section.lands_on.get(action)
                if landed is None:
                    target = self.index_in(section)
                    if target < 0 or target >= len(section.controls):
                        target = 0
                else:
                    target = min(landed, len(section.controls) - 1)
            elif action == ACTION_DOWN and section.controls:
                target = len(section.controls) - 1
        if target is not None and section.remembers:
            self.memory[section.remembers] = target
        after = (self.zone, self.index_in(section), id(section))
        if target is None or after == before:
            return "stay"
        return "moved"

    def select(self) -> bool:
        """Press the focused control. False when nothing has the focus."""
        control = self.focused()
        if control is None:
            return False
        control.press()
        return True
