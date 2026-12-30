"""The stage above the covers or beside the list: the selected game with its picture, its title, its status and a button."""

import time
import tkinter
from collections import OrderedDict
from typing import Any, Callable, List, NamedTuple, Optional, Tuple

import customtkinter as ctk
from PIL import Image, ImageTk

from .clear_button import ClearButton
from .kept_fonts import line_height
from .library_layout import STAGE_STATUS, is_compact, stage_height
from .look import beside_picture, first_lines, stage_ground, stage_picture, text_width, wrapped
from .theme import COLOR_CANVAS, COLOR_ON_PRIMARY, COLOR_SELECTED_HOVER, COLOR_TEXT_PRIMARY, MIN_TOUCH_TARGET, mixed

_KEPT = 12  # pictures, so that going back and forth is quick
_SETTLE_MS = 80  # a held direction runs over many games: the stage waits until it stops
_FADE_S = 0.2  # from the picture of one game to the next. A slow computer shows fewer steps, not a longer fade
_FRAME_MS = 16
_FOLLOW_MS = 60  # between two pictures while the window is being resized: each one is drawn anew


class _Look(NamedTuple):
    """The picture of a game as the stage shows it, and the colour it ends in."""

    picture: Image.Image
    ground: str


class Scene(NamedTuple):
    """What the stage says about one game."""

    app_id: str
    title: str
    facts: str
    ink: str  # the colour of the status
    word: str
    line: str
    button: str


class Backdrop:
    """One picture behind several frames.

    Tk has no see-through frames, so every frame shows the part of the picture that is behind it.
    """

    def __init__(self, window: Any, frames: List[Any]):
        self._window = window
        self._photo: Any = None
        self._parts: List[Tuple[Any, tkinter.Canvas, int]] = []
        self._buttons: List[Any] = []
        for frame in (window, *frames):
            self.add_frame(frame)
        self._shown = False
        self._left = 0  # where the picture begins, in pixels
        self._align_job: Any = None

    @property
    def shown(self) -> bool:
        return self._shown

    def add_frame(self, frame: Any) -> None:
        canvas = tkinter.Canvas(frame, highlightthickness=0, borderwidth=0, background=COLOR_CANVAS)
        self._parts.append((frame, canvas, canvas.create_image(0, 0, anchor="nw")))
        frame.bind("<Configure>", self._moved, add="+")

    def add_button(self, button: Any) -> None:
        """A button that shows the picture behind it while there is one."""
        face = button.make_face()
        self._buttons.append(button)
        self._parts.append((button, face, face.behind))
        face.bind("<Configure>", self._moved, add="+")

    def canvas_of(self, frame: Any) -> tkinter.Canvas:
        return next(canvas for one, canvas, _item in self._parts if one is frame)

    def show(self, height: int, left: int = 0) -> None:
        """Behind the upper part of the window, down to ``height`` pixels, and from ``left`` to its right edge."""
        self._left = left
        for frame, canvas, _item in self._parts:
            if frame is self._window:
                canvas.place(x=0, y=0, relwidth=1, height=height)
                tkinter.Misc.lower(canvas)  # type: ignore[arg-type]
            elif self._shown:
                continue
            elif frame in self._buttons:
                frame.set_clear(True)
            else:
                canvas.place(x=0, y=0, relwidth=1, relheight=1)
                # Above the canvas on which customtkinter paints the frame, and below everything in it.
                tkinter.Misc.lower(canvas)  # type: ignore[arg-type]
                tkinter.Misc.lower(frame._canvas)
        self._shown = True
        self.align()

    def hide(self) -> None:
        if self._shown:
            for button in self._buttons:
                button.set_clear(False)
            for _frame, canvas, _item in self._parts:
                canvas.place_forget()
        self._shown = False

    def paint(self, photo: Any, ground: str) -> None:
        for _frame, canvas, item in self._parts:
            canvas.configure(background=ground)
            canvas.itemconfigure(item, image=photo)
        self._photo = photo  # Tk forgets a picture nobody holds

    def _moved(self, _event: Any) -> None:
        """Many frames move at once when the library is drawn. All of them are aligned together after that."""
        if self._align_job is None and not getattr(self._window._root(), "_destroyed", False):
            self._align_job = self._window.after_idle(self.align)

    def align(self) -> None:
        self._align_job = None
        if not self._shown:
            return
        try:
            left, top = self._window.winfo_rootx() + self._left, self._window.winfo_rooty()
            for frame, canvas, item in self._parts:
                canvas.coords(item, left - frame.winfo_rootx(), top - frame.winfo_rooty())
        except tkinter.TclError:  # the window is closing, and its frames go one by one
            self._shown = False


class Stage(ctk.CTkFrame):
    """The lower part of the stage. Its picture goes on behind the bar of the library, up to the edge of the window.

    It has two places in the library: above the covers, or right of the list and as high as that.
    """

    def __init__(
        self,
        parent: Any,
        window: Any,
        frames: List[Any],  # the ones above the stage that the picture goes behind
        buttons: List[Any],  # the ones in them
        *,
        picture_of: Callable[[str, str, Tuple[int, int]], Tuple[Any, Callable[[], Image.Image]]],
        on_ground: Callable[[str, bool], None],
        press: Callable[[str], Any],
    ):
        super().__init__(parent, fg_color=COLOR_CANVAS, corner_radius=0)
        self._parent = parent
        self._window, self._picture_of, self._on_ground, self._press = window, picture_of, on_ground, press
        self.backdrop = Backdrop(window, [*frames, self])
        self._canvas_area = self.backdrop.canvas_of(self)
        self._title = self._canvas_area.create_text(0, 0, anchor="sw", justify="left", fill=COLOR_TEXT_PRIMARY)
        self._facts = self._canvas_area.create_text(0, 0, anchor="sw", justify="left", fill=COLOR_TEXT_PRIMARY)
        self._word = self._canvas_area.create_text(0, 0, anchor="sw", justify="left")
        self._line = self._canvas_area.create_text(0, 0, anchor="nw", justify="left", fill=COLOR_TEXT_PRIMARY)
        self.button = ClearButton(self, solid=True, text="", command=self._pressed)
        for button in (*buttons, self.button):
            self.backdrop.add_button(button)
        self.scene: Optional[Scene] = None
        self.ground = COLOR_CANVAS
        self._beside = 0  # the width of the list left of it, before scaling. 0 above the covers
        self._size = (0, 0)  # of the whole picture, before scaling
        self._room = (0, 0)  # of the stage itself
        self._painted: Any = None
        self._known: "OrderedDict[Any, _Look]" = OrderedDict()
        self._look: Optional[_Look] = None  # what is seen now, also between two games
        self._photo: Any = None
        self._fade_job: Any = None
        self._job: Any = None
        self._follow_job: Any = None
        self._fitted = 0.0  # when the size of the window was last followed
        self._wanted: Optional[Callable[[], Optional[Scene]]] = None

    # ------------------------------------------------------------ its place

    @property
    def shown(self) -> bool:
        return bool(self.grid_info())

    @property
    def beside(self) -> int:
        """The width of the list left of it. 0 above the covers, or while it is not shown."""
        return self._beside

    def set_shown(self, shown: bool, beside: int = 0) -> None:
        """``grid`` the stage or take it away, with the picture behind the bar. ``beside`` is the width of the list, if there is one."""
        self._beside = beside if shown else 0
        self._parent.grid_columnconfigure(0, weight=0 if self._beside else 1, minsize=round(self._beside * self._get_widget_scaling()))
        self._parent.grid_columnconfigure(1, weight=1 if self._beside else 0)
        if self._beside:
            self.grid(row=0, column=1, rowspan=2, sticky="nsew")
        elif shown:
            self.grid(row=0, column=0, rowspan=1, sticky="ew")
        elif self.shown:
            self.grid_remove()
            self._stop_fade()
            self.backdrop.hide()
            self._painted = None  # another page may paint the backdrop meanwhile
        self.fit()

    def follow_window(self) -> None:
        """``fit``, but not for each of the many sizes a window goes through while its edge is dragged."""
        if self._follow_job is not None:
            return
        passed = (time.monotonic() - self._fitted) * 1000
        if passed >= _FOLLOW_MS:
            self.fit()
            self._fitted = time.monotonic()
        else:
            self._follow_job = self.after(max(round(_FOLLOW_MS - passed), 1), self._follow_again)

    def _follow_again(self) -> None:
        self._follow_job = None
        self.fit()
        self._fitted = time.monotonic()

    def destroy(self) -> None:
        if self._follow_job is not None:
            self.after_cancel(self._follow_job)
            self._follow_job = None
        super().destroy()

    def fit(self) -> None:
        """The window has another size, or something above the stage came or went. Its lower end stays where it is."""
        if not self.shown:
            return
        scale = self._get_widget_scaling()
        width, height = self._window.winfo_width() / scale, self._window.winfo_height() / scale
        above = (self._parent.winfo_rooty() - self._window.winfo_rooty()) / scale
        lower_end = round(above + self._parent.winfo_height() / scale) if self._beside else stage_height(width, height)
        room = (round(width) - self._beside, max(round(lower_end - above), 1))
        size = (room[0], lower_end)
        if room != self._room or size != self._size or not self.backdrop.shown:
            if not self._beside:
                self.configure(height=room[1])
            self._size, self._room = size, room
            self.backdrop.show(round(lower_end * scale), round(self._beside * scale))
            if self.scene is not None:
                self._set_texts(self.scene)
                self._paint(self.scene)

    # ------------------------------------------------------------ what it shows

    def follow(self, scene: Callable[[], Optional[Scene]]) -> None:
        """Another game may be selected now. ``scene`` is asked once the selection rests."""
        self._wanted = scene
        if self._job is not None:
            self.after_cancel(self._job)
            self._job = None
        if self.scene is None:
            self._settle()
        else:
            self._job = self.after(_SETTLE_MS, self._settle)

    def _settle(self) -> None:
        self._job = None
        scene = self._wanted() if self._wanted is not None and self.shown else None
        if scene is None:
            return
        if scene != self.scene:
            self.scene = scene
            self._set_texts(scene)
        self._paint(scene)

    def _set_texts(self, scene: Scene) -> None:
        compact = is_compact(self._size[0] + self._beside)
        margin, gap, across = (24, 16, 560) if compact else (32, 22, 648)
        largest, smaller, most_lines, lowest = (34, 26, 2, 12) if compact else (52, 36, 2, 24)
        if self._beside:
            across = self._size[0] - margin
            largest, smaller, most_lines, lowest = (30, 26, 3, 20) if compact else (46, 36, 3, 32)
        status_height = STAGE_STATUS[compact]
        button_font = ctk.CTkFont(size=16 if compact else 18, weight="bold")
        button_width, button_height = text_width(button_font, scene.button) + 52, MIN_TOUCH_TARGET if compact else 48
        self.button.configure(
            text=scene.button, font=button_font, width=button_width, height=button_height, fg_color=scene.ink,
            hover_color=mixed(scene.ink, COLOR_SELECTED_HOVER, 0.4), text_color=COLOR_ON_PRIMARY,
        )
        # Seen for a moment where the button has just become wider. customtkinter leaves it as it was at the start.
        tkinter.Misc.configure(self.button, background=self.ground)  # type: ignore[arg-type]
        across = min(across, self._size[0])
        height = self._room[1]
        top = max(height - lowest - status_height, 0)
        self.button.place(x=margin, y=top + (status_height - button_height) // 2)
        beside, middle = margin + button_width + 20, top + status_height / 2
        self._canvas_area.itemconfigure(self._word, fill=scene.ink)
        self._put(self._word, scene.word, ctk.CTkFont(size=20 if compact else 24, weight="bold"), beside, middle + 5)
        self._put(self._line, scene.line, ctk.CTkFont(size=14 if compact else 15), beside, middle + 5)
        self._canvas_area.itemconfigure(self._line, width=max(round((across - beside) * self._get_widget_scaling()), 1))

        room = across - margin
        large = ctk.CTkFont(size=largest, weight="bold")
        lines = wrapped(large, scene.title, room)
        if len(lines) > 1:
            large = ctk.CTkFont(size=smaller, weight="bold")
            lines = wrapped(large, first_lines(large, scene.title, room, most_lines), room)
        small = ctk.CTkFont(size=15 if compact else 17, weight="bold")
        under = top - gap
        made, above_facts = scene.facts, 28 if compact else 34
        if made and under - above_facts < len(lines) * line_height(large):
            made = ""  # with two rows and the search above there is only room for the title
        if not made and under < len(lines) * line_height(large):
            large = ctk.CTkFont(size=22, weight="bold")
            lines = [first_lines(large, scene.title, room, 1)]
        self._put(self._facts, made, small, margin, under)
        self._put(self._title, "\n".join(lines), large, margin, under - above_facts * bool(made))

    def _put(self, item: int, text: str, font: Any, x: float, y: float) -> None:
        scale, canvas = self._get_widget_scaling(), self._canvas_area
        look = (font.cget("family"), -round(font.cget("size") * scale), font.cget("weight"))
        canvas.itemconfigure(item, text=text, font=look)
        canvas.coords(item, round(x * scale), round(y * scale))

    def _paint(self, scene: Scene) -> None:
        scale = self._get_widget_scaling()
        size = (max(round(self._size[0] * scale), 1), max(round(self._size[1] * scale), 1))
        state, picture = self._picture_of(scene.app_id, scene.title, size)
        key = (scene.app_id, size, state)
        if key == self._painted:
            return
        found = self._known.pop(key, None)
        if found is None:
            art = picture()
            ground = stage_ground(art)
            shown = beside_picture(art, ground) if self._beside else stage_picture(art, ground)
            found = _Look(shown, ground)
        self._known[key] = found
        while len(self._known) > _KEPT:
            self._known.popitem(last=False)
        before = self._look if self._painted is not None else None
        self._painted = key
        self._stop_fade()
        if before is None or before.picture.size != found.picture.size:
            self._show(found)
        else:
            self._fade_job = self.after(_FRAME_MS, self._fade, before, found, time.monotonic())

    def _fade(self, before: _Look, after: _Look, start: float) -> None:
        """One step from the look of one game to the next. Everything that has their colours changes together.

        Tk paints its widgets one by one. At once, the old colour around the covers would be seen beside the new picture.
        """
        self._fade_job = None
        share = (time.monotonic() - start) / _FADE_S
        if share >= 1:
            self._show(after)
            return
        share = share * share * (3 - 2 * share)
        between = _Look(Image.blend(before.picture, after.picture, share), mixed(before.ground, after.ground, share))
        self._show(between, settled=False)
        self._fade_job = self.after(_FRAME_MS, self._fade, before, after, start)

    def _stop_fade(self) -> None:
        if self._fade_job is not None:
            self.after_cancel(self._fade_job)
            self._fade_job = None

    def _show(self, look: _Look, settled: bool = True) -> None:
        if self._look is None or self._look.picture.size != look.picture.size:
            self._photo = ImageTk.PhotoImage(look.picture, master=self)
        else:
            self._photo.paste(look.picture)
        self._look, self.ground = look, look.ground
        self.backdrop.paint(self._photo, look.ground)
        self._on_ground(look.ground, settled)

    def _pressed(self) -> None:
        if self.scene is not None:
            self._press(self.scene.app_id)
