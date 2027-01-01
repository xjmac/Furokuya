"""The question before the first patch of a game: which backup to save first?"""

from typing import Any, Callable, Dict, List

from .. import backup_choice
from ..controller_manager import ACTION_DOWN, ACTION_LEFT, ACTION_RIGHT, ACTION_SELECT, ACTION_UP
from ..types import BACKUP_FULL, BACKUP_LIGHT, BACKUP_NONE
from .dialogs import STYLE_NORMAL, STYLE_PRIMARY, ButtonDialog, open_dialog
from .theme import COLOR_WARNING

_HEIGHT, _ABOVE, _RING = 64, 14, 5
_ANSWERS = (("No backup", BACKUP_NONE), ("Light backup", BACKUP_LIGHT), ("Full backup", BACKUP_FULL))


class BackupQuestion(ButtonDialog):
    """The buttons answer with one of ``BACKUP_KINDS``, or None for Cancel. The switch above them is one press up."""

    def __init__(self, app: Any, text: str, non_steam: bool, on_result: Callable[[Any], None]):
        self.remember = False
        self.on_switch = False
        self.non_steam = non_steam
        suggested = backup_choice.suggested(non_steam)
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
        self.toggle_block = _ABOVE + _HEIGHT + 2 * _RING

    def toggle_value(self) -> Any:
        return {
            "name": "Don't ask again",
            "below": "For games not from Steam" if self.non_steam else "For games from Steam",
            "on": self.remember,
            "focused": self.on_switch and self._top(),
        }

    def toggle(self) -> None:
        self.remember = not self.remember
        self._refresh()

    def _buttons(self) -> List[dict]:
        rows = super()._buttons()
        if self.on_switch:
            for row in rows:
                row["focused"] = False
        return rows

    def sync_hints(self) -> None:
        super().sync_hints()
        if self.on_switch:
            self._hint_rows = [("A", "Turn on or off"), ("B", "Cancel")]

    def on_action(self, action: str) -> None:
        if action in (ACTION_UP, ACTION_DOWN):  # a long text is read first
            if not self._scroll_text(action):
                self.on_switch = action == ACTION_UP
                self.sync_hints()
                self._refresh()
        elif not self.on_switch:
            super().on_action(action)
        elif action == ACTION_SELECT:
            self.toggle()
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
    open_dialog(app, dialog)
