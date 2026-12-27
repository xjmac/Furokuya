"""The stage above the covers: the selected game with its picture, its title, its status and a button."""

import tkinter
from collections import OrderedDict
from typing import Any, Callable, List, NamedTuple, Optional, Tuple

import customtkinter as ctk
from PIL import Image, ImageTk

from .library_layout import STAGE_STRIP, is_compact, stage_height
from .look import first_lines, stage_ground, stage_picture, text_width, wrapped
from .theme import COLOR_CANVAS, COLOR_TEXT_PRIMARY, MIN_TOUCH_TARGET, SELECTED_BUTTON, STRIP_BUTTON

_KEPT = 12  # pictures, so that going back and forth is quick
_SETTLE_MS = 80  # a held direction runs over many games: the stage waits until it stops


class Scene(NamedTuple):
    """What the stage says about one game."""

    app_id: str
    title: str
    facts: str
    strip: Tuple[str, str]  # its colour, and the one of the text on it
    word: str
    line: str
    button: str
    light_button: bool  # for a dark strip


class Backdrop:
    """One picture behind several frames.

    Tk has no see-through frames, so every frame shows the part of the picture that is behind it.
    """

    def __init__(self, window: Any, frames: List[Any]):
        self._window = window
        self._photo: Any = None
        self._parts: List[Tuple[Any, tkinter.Canvas, int]] = []
        for frame in (window, *frames):
            canvas = tkinter.Canvas(frame, highlightthickness=0, borderwidth=0, background=COLOR_CANVAS)
            self._parts.append((frame, canvas, canvas.create_image(0, 0, anchor="nw")))
            frame.bind("<Configure>", lambda _event: self.align(), add="+")
        self._shown = False

    def canvas_of(self, frame: Any) -> tkinter.Canvas:
        return next(canvas for one, canvas, _item in self._parts if one is frame)

    def show(self, height: int) -> None:
        """Behind the upper part of the window, down to ``height`` pixels."""
        for frame, canvas, _item in self._parts:
            if frame is self._window:
                canvas.place(x=0, y=0, relwidth=1, height=height)
                tkinter.Misc.lower(canvas)  # type: ignore[arg-type]
            elif not self._shown:
                canvas.place(x=0, y=0, relwidth=1, relheight=1)
                # Above the canvas on which customtkinter paints the frame, and below everything in it.
                tkinter.Misc.lower(canvas)  # type: ignore[arg-type]
                tkinter.Misc.lower(frame._canvas)
        self._shown = True
        self.align()

    def hide(self) -> None:
        if self._shown:
            for _frame, canvas, _item in self._parts:
                canvas.place_forget()
        self._shown = False

    def paint(self, photo: Any, ground: str) -> None:
        for _frame, canvas, item in self._parts:
            canvas.configure(background=ground)
            canvas.itemconfigure(item, image=photo)
        self._photo = photo  # Tk forgets a picture nobody holds

    def align(self) -> None:
        if not self._shown:
            return
        try:
            left, top = self._window.winfo_rootx(), self._window.winfo_rooty()
            for frame, canvas, item in self._parts:
                canvas.coords(item, left - frame.winfo_rootx(), top - frame.winfo_rooty())
        except tkinter.TclError:  # the window is closing, and its frames go one by one
            self._shown = False


class Stage(ctk.CTkFrame):
    """The lower part of the stage. Its picture goes on behind the bar of the library, up to the edge of the window."""

    def __init__(
        self,
        parent: Any,
        window: Any,
        frames: List[Any],  # the ones above the stage that the picture goes behind
        *,
        picture_of: Callable[[str, str, Tuple[int, int]], Tuple[Any, Callable[[], Image.Image]]],
        on_ground: Callable[[str], None],
        press: Callable[[str], Any],
    ):
        super().__init__(parent, fg_color=COLOR_CANVAS, corner_radius=0)
        self._parent = parent
        self._window, self._picture_of, self._on_ground, self._press = window, picture_of, on_ground, press
        self._backdrop = Backdrop(window, [*frames, self])
        self._canvas_area = self._backdrop.canvas_of(self)
        self._title = self._canvas_area.create_text(0, 0, anchor="sw", justify="left", fill=COLOR_TEXT_PRIMARY)
        self._facts = self._canvas_area.create_text(0, 0, anchor="sw", justify="left", fill=COLOR_TEXT_PRIMARY)
        self.strip = ctk.CTkFrame(self, corner_radius=0)
        self.strip.grid_propagate(False)
        self.strip.grid_rowconfigure(0, weight=1)
        self.strip.grid_columnconfigure(0, weight=1)
        texts = self._texts = ctk.CTkFrame(self.strip, fg_color="transparent")
        texts.grid(row=0, column=0, sticky="w")
        self.word = ctk.CTkLabel(texts, text="", height=26, anchor="w")
        self.word.pack(anchor="w")
        self.line = ctk.CTkLabel(texts, text="", height=20, anchor="w")
        self.line.pack(anchor="w")
        self.button = ctk.CTkButton(self.strip, text="", command=self._pressed)
        self.button.grid(row=0, column=1, padx=12)
        self.scene: Optional[Scene] = None
        self.ground = COLOR_CANVAS
        self._size = (0, 0)  # of the whole picture, before scaling
        self._painted: Any = None
        self._known: "OrderedDict[Any, Tuple[Any, str]]" = OrderedDict()
        self._job: Any = None
        self._wanted: Optional[Callable[[], Optional[Scene]]] = None

    # ------------------------------------------------------------ its place

    @property
    def shown(self) -> bool:
        return bool(self.grid_info())

    def set_shown(self, shown: bool) -> None:
        """``grid`` the stage or take it away, with the picture behind the bar."""
        if shown:
            self.grid(row=0, column=0, sticky="ew")
            self.fit()
        elif self.shown:
            self.grid_remove()
            self._backdrop.hide()

    def fit(self) -> None:
        """The window has another size, or something above the stage came or went. Its lower end stays where it is."""
        if not self.shown:
            return
        scale = self._get_widget_scaling()
        width, height = self._window.winfo_width() / scale, self._window.winfo_height() / scale
        lower_end = stage_height(width, height)
        above = (self._parent.winfo_rooty() - self._window.winfo_rooty()) / scale
        room = max(round(lower_end - above), 1)
        size = (round(width), lower_end)
        if room != self._desired_height or size != self._size:
            self.configure(height=room)
            self._size = size
            self._backdrop.show(round(lower_end * scale))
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
        compact = is_compact(self._size[0])
        margin, gap, across = (24, 16, 560) if compact else (32, 22, 648)
        strip_height = STAGE_STRIP[compact]
        ground, ink = scene.strip
        word_font = ctk.CTkFont(size=20 if compact else 24, weight="bold")
        line_font = ctk.CTkFont(size=14 if compact else 15)
        self.strip.configure(fg_color=ground)
        self.word.configure(text=scene.word, text_color=ink, font=word_font)
        self.line.configure(text=scene.line, text_color=ink, font=line_font)
        button_font = ctk.CTkFont(size=16 if compact else 18, weight="bold")
        button_width = text_width(button_font, scene.button) + 52
        self.button.configure(
            text=scene.button, font=button_font, width=button_width, height=MIN_TOUCH_TARGET if compact else 48,
            **(SELECTED_BUTTON if scene.light_button else STRIP_BUTTON),
        )
        self._texts.grid(padx=(margin, 0))
        words = max(text_width(word_font, scene.word), text_width(line_font, scene.line))
        across = min(max(across, margin + words + button_width + 48), self._size[0])
        height = self._desired_height
        top = max(height - (12 if compact else 24) - strip_height, 0)
        self.strip.configure(width=across, height=strip_height)
        self.strip.place(x=0, y=top)

        room = across - margin
        large = ctk.CTkFont(size=34 if compact else 52, weight="bold")
        lines = wrapped(large, scene.title, room)
        if len(lines) > 1:
            large = ctk.CTkFont(size=26 if compact else 36, weight="bold")
            lines = wrapped(large, first_lines(large, scene.title, room, 2), room)
        small = ctk.CTkFont(size=15 if compact else 17, weight="bold")
        under = top - gap
        self._put(self._facts, scene.facts, small, margin, under)
        self._put(self._title, "\n".join(lines), large, margin, under - (28 if compact else 34) * bool(scene.facts))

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
            found = ImageTk.PhotoImage(stage_picture(art, ground), master=self), ground
        self._known[key] = found
        while len(self._known) > _KEPT:
            self._known.popitem(last=False)
        self._painted = key
        self._backdrop.paint(*found)
        if found[1] != self.ground:
            self.ground = found[1]
            self._on_ground(self.ground)

    def _pressed(self) -> None:
        if self.scene is not None:
            self._press(self.scene.app_id)
