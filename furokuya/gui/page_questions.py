"""Questions that the page of a game asks in its strip, instead of in a dialog over the window."""

from typing import Any, Callable, List, Optional, Sequence, Tuple

import customtkinter as ctk

from ..controller_manager import ACTION_BACK, ACTION_SCROLL_DOWN, ACTION_SCROLL_UP, ACTION_SELECT
from .focus import MOVES, in_rows, step
from .library_layout import RING_SPACE, RING_WIDTH
from .look import first_lines
from .page_layout import PageLayout
from .page_parts import DANGER, OUTLINE, PageStrip, StripButton
from .parts import Hint
from .scroll_focus import FittedScrollFrame, scroll_into_view
from .theme import (
    COLOR_BORDER_FOCUSED,
    COLOR_ELEVATION_2,
    COLOR_TEXT_DISABLED,
    COLOR_TEXT_PRIMARY,
    COLOR_TEXT_SECONDARY,
    STRIP_NOTICE,
)
from .touch import bind_tap_recursive


class PageQuestion:
    """Like a dialog it gets every press of the pad and answers once, with ``None`` when it is cancelled."""

    def __init__(self, app: Any, strip: PageStrip, on_result: Callable[[Any], None]):
        self.app, self.strip, self.on_result = app, strip, on_result
        self.closed = False
        self.focus_index = 0
        push = getattr(app, "push_modal_controller_handler", None)
        if push is not None:
            push(self.handle_action)

    def rows(self) -> List[Sequence[Any]]:
        """The answers as they stand on the page."""
        raise NotImplementedError

    def paint(self) -> None:
        raise NotImplementedError

    def hints(self) -> List[Hint]:
        raise NotImplementedError

    def press_focused(self) -> None:
        raise NotImplementedError

    def scroll(self, steps: int) -> None:
        """Nothing is out of sight."""

    def choose(self, value: Any) -> None:
        if not self.closed:
            self.close()
            self.on_result(value)

    def close(self) -> None:
        """Without an answer."""
        if self.closed:
            return
        self.closed = True
        pop = getattr(self.app, "pop_modal_controller_handler", None)
        if pop is not None:
            pop(self.handle_action)

    def handle_action(self, action: str) -> None:
        if action == ACTION_BACK:
            self.choose(None)
        elif action == ACTION_SELECT:
            self.press_focused()
        elif action in (ACTION_SCROLL_UP, ACTION_SCROLL_DOWN):
            self.scroll(-3 if action == ACTION_SCROLL_UP else 3)
        elif action in MOVES:
            target = step(self.rows(), self.focus_index, action)
            if target is not None:
                self.focus_index = target
                self.paint()


class StripQuestion(PageQuestion):
    """Yes or no in the strip. The focus starts on no."""

    def __init__(
        self,
        app: Any,
        strip: PageStrip,
        word: str,
        lines: Sequence[str],
        no: str,
        yes: str,
        on_result: Callable[[Any], None],
    ):
        super().__init__(app, strip, on_result)
        self._texts = (no, yes)
        strip.show(
            STRIP_NOTICE,
            word,
            lines,
            (
                StripButton("no", no, lambda: self.choose(None), OUTLINE),
                StripButton("yes", yes, lambda: self.choose(True), DANGER),
            ),
        )
        self.paint()

    def rows(self) -> List[Sequence[Any]]:
        return [self.strip.buttons]

    def paint(self) -> None:
        self.strip.paint(self.strip.buttons[self.focus_index])

    def press_focused(self) -> None:
        self.choose(True if self.focus_index else None)

    def hints(self) -> List[Hint]:
        return [("A", self._texts[self.focus_index]), ("B", "Cancel")]


class CoverChoice(PageQuestion):
    """A row of covers below the strip, with a last card for none of them."""

    def __init__(
        self,
        app: Any,
        parent: Any,
        strip: PageStrip,
        layout: PageLayout,
        word: str,
        lines: Sequence[str],
        options: Sequence[Tuple[str, str]],
        focused: str,
        notes: Callable[[str], str],
        on_result: Callable[[Optional[str]], None],
    ):
        super().__init__(app, strip, on_result)
        strip.show(STRIP_NOTICE, word, lines, (StripButton("cancel", "Cancel", lambda: self.choose(None), OUTLINE),))
        self.frame = FittedScrollFrame(parent)
        self.values = [value for _name, value in options]
        self.names = [name for name, _value in options]
        self.cards: List[Any] = []
        self._layout = layout
        gap = layout.sized(28, 24)
        self._columns = max(1, (layout.width - 2 * layout.margin + gap) // (layout.cover[0] + gap))
        for index, (name, value) in enumerate(options):
            self._add_card(index, name, value, notes(value), gap)
        self.focus_index = 1 + (self.values.index(focused) if focused in self.values else 0)

    def _add_card(self, index: int, name: str, value: str, note: str, gap: int) -> None:
        width, height = self._layout.cover
        row, column = divmod(index, self._columns)
        big = self._layout.sized
        card = ctk.CTkFrame(self.frame, fg_color="transparent")
        # The ring sticks out of the cover, so the cards stand that much closer to each other.
        left = self._layout.margin - RING_SPACE if column == 0 else gap - 2 * RING_SPACE
        card.grid(row=row, column=column, sticky="nw", padx=(left, 0), pady=(big(44, 26) - RING_SPACE if row == 0 else 12, 8))
        ring = ctk.CTkFrame(card, fg_color="transparent", corner_radius=0, border_color=COLOR_BORDER_FOCUSED, border_width=0)
        ring.pack(anchor="w")
        image = self._cover(value, name) if value else None
        if image is not None:
            cover = ctk.CTkLabel(ring, text="", image=image, corner_radius=0)
        else:
            cover = ctk.CTkLabel(
                ring, text="×", font=ctk.CTkFont(size=96), text_color=COLOR_TEXT_DISABLED, width=width, height=height,
                fg_color=COLOR_ELEVATION_2, corner_radius=0,
            )
        cover.pack(padx=RING_SPACE, pady=RING_SPACE)
        font = ctk.CTkFont(size=big(17, 16), weight="bold")
        for text, look, color, size in (
            (first_lines(font, name, width, 3), font, COLOR_TEXT_PRIMARY, 22),
            (note, ctk.CTkFont(size=14), COLOR_TEXT_SECONDARY, 20),
        ):
            ctk.CTkLabel(
                card, text=text, font=look, text_color=color, height=size, wraplength=width, justify="left", anchor="w"
            ).pack(anchor="w", padx=RING_SPACE)
        card._focus_ring = ring
        bind_tap_recursive(card, lambda: self.choose(value), self.frame._parent_canvas)
        self.cards.append(card)

    def _cover(self, app_id: str, name: str) -> Any:
        manager = getattr(self.app, "cover_manager", None)
        image = manager.get_cover_image(app_id, title=name, size=self._layout.cover) if manager is not None else None
        return image if isinstance(image, ctk.CTkImage) else None

    def rows(self) -> List[Sequence[Any]]:
        return [self.strip.buttons, *in_rows(self.cards, self._columns)]

    def paint(self) -> None:
        self.strip.paint(self.strip.buttons[0] if self.focus_index == 0 else None)
        for index, card in enumerate(self.cards, 1):
            card._focus_ring.configure(border_width=RING_WIDTH if index == self.focus_index else 0)
        if self.focus_index:
            scroll_into_view(self.frame, self.cards[self.focus_index - 1])

    def press_focused(self) -> None:
        self.choose(self.values[self.focus_index - 1] if self.focus_index else None)

    def scroll(self, steps: int) -> None:
        self.frame.scroll(steps)

    def hints(self) -> List[Hint]:
        return [("A", "Choose" if self.focus_index else "Cancel"), ("B", "Cancel")]

    def close(self) -> None:
        super().close()
        if self.frame.winfo_exists():
            self.frame.destroy()
