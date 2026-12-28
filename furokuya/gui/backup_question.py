"""The question before the first patch of a game: which backup to save first?"""

from typing import Any, Callable, Dict

from .. import backup_choice
from ..controller_manager import ACTION_DOWN, ACTION_LEFT, ACTION_RIGHT, ACTION_SELECT, ACTION_UP
from ..types import BACKUP_FULL, BACKUP_LIGHT, BACKUP_NONE
from .dialogs import STYLE_NORMAL, STYLE_PRIMARY, ButtonDialog
from .picker_parts import ToggleRow
from .theme import COLOR_ELEVATION_1, COLOR_ELEVATION_2, COLOR_TEXT_PRIMARY, COLOR_TEXT_SECONDARY, COLOR_WARNING

_WIDTH, _HEIGHT = 330, 64
_ANSWERS = (("No backup", BACKUP_NONE), ("Light backup", BACKUP_LIGHT), ("Full backup", BACKUP_FULL))


class BackupQuestion(ButtonDialog):
    """The buttons answer with one of ``BACKUP_KINDS``, or None for Cancel. The switch above them is one press up."""

    def __init__(self, app: Any, text: str, non_steam: bool, on_result: Callable[[Any], None]):
        self.remember = False
        suggested = backup_choice.suggested(non_steam)
        self._on_switch = False
        self.switch_row: Any = None
        super().__init__(
            app,
            "Save a backup first?",
            text,
            [
                ("Cancel", None, STYLE_NORMAL),
                *((text, kind, STYLE_PRIMARY if kind == suggested else STYLE_NORMAL) for text, kind in _ANSWERS),
            ],
            on_result,
            focus_index=1 + [kind for _text, kind in _ANSWERS].index(suggested),
            level="question",
        )
        self.switch_row = ToggleRow(
            self.content, "Don't ask again", False, self._switched, width=_WIDTH, height=_HEIGHT, size=16,
            below="For games not from Steam" if non_steam else "For games from Steam",
            look=(COLOR_ELEVATION_2, COLOR_ELEVATION_2, COLOR_TEXT_PRIMARY, COLOR_TEXT_SECONDARY),
        )
        self.switch_row.configure(fg_color=COLOR_ELEVATION_1)
        self.switch_row.pack(anchor="w", pady=(14, 0))
        self.fit()
        self.paint()

    def _switched(self, on: bool) -> None:
        self.remember = on

    def paint(self) -> None:
        super().paint()
        if self.switch_row is not None:
            self.switch_row.paint(self._on_switch)
            if self._on_switch:
                self._parts[self.focus_index].paint(False)

    def sync_hints(self) -> None:
        super().sync_hints()
        if self._on_switch:
            self.hints.show([("A", "Turn on or off"), ("B", "Cancel")])

    def on_action(self, action: str) -> None:
        if action in (ACTION_UP, ACTION_DOWN):  # a long text is read first
            if not self._scroll_text(action):
                self._on_switch = action == ACTION_UP
                self.paint()
        elif not self._on_switch:
            super().on_action(action)
        elif action == ACTION_SELECT:
            self.switch_row.toggle()
        elif action not in (ACTION_LEFT, ACTION_RIGHT):
            super().on_action(action)


def ask(app: Any, result: Dict[str, Any], name: str, retry: Callable[..., None]) -> None:
    """Main thread: ask, remember the answer if the user wants that, and start the patch again with it."""
    non_steam = bool(result.get("is_non_steam"))
    app.lbl_status.configure(text=f"Save a backup of {name} first?", text_color=COLOR_WARNING)

    def _answered(answer: Any) -> None:
        if answer is None:
            app.lbl_status.configure(text=f"{name}: nothing was changed.", text_color=COLOR_WARNING)
            return
        if dialog.remember:
            app._save_settings({backup_choice.setting_key(non_steam): answer})
        retry(backup=answer)

    dialog = BackupQuestion(app, str(result.get("error") or ""), non_steam, _answered)
