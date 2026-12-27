"""What the buttons are called on what the user holds: a keyboard, an Xbox pad or Steam Deck, or a DualSense.

The window names its actions after the buttons of an Xbox pad.
"""

from typing import Dict

from ..controller_manager import PLAYSTATION

KEYS = "keys"

_NAMES: Dict[str, Dict[str, str]] = {
    KEYS: {
        "A": "Enter", "B": "Esc", "X": "F3", "Y": "F4", "L1 R1": "F1 F2", "Menu": "F5",
        "L2 R2": "PgUp PgDn", "R-stick": "PgUp PgDn",
    },
    PLAYSTATION: {"A": "Cross", "B": "Circle", "X": "Square", "Y": "Triangle", "Menu": "Options"},
}
# These have a sign on them and no letter.
SIGNS = {"Cross": "close", "Circle": "circle", "Square": "square", "Triangle": "triangle"}


def button_name(button: str, held: str) -> str:
    return _NAMES.get(held, {}).get(button, button)
