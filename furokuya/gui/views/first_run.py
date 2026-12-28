"""The page shown until a patch folder is chosen."""

import tkinter
from pathlib import Path
from typing import Any, Callable, List, NamedTuple, Optional, Tuple

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps, ImageTk

from ..clear_button import ClearButton
from ..focus import Control
from ..icons import icon
from ..library_layout import is_compact
from ..look import FONT_FOLDER, text_width, wrapped
from ..stage import Backdrop
from ..theme import COLOR_HINT_BAR, COLOR_TEXT_PRIMARY, MIN_TOUCH_TARGET, PRIMARY_BUTTON

PICTURES = Path(__file__).resolve().parent.parent / "pictures"
LAKE, HER = PICTURES / "furoko" / "first-run.jpg", PICTURES / "furoko" / "first-run-her.webp"
LOGO = PICTURES / "logo.png"

TAGLINE = "Your visual novels, patched and ready to play"
QUESTION = "Where do you keep your patches?"
HELP = "Pick the folder your downloaded patches are in. Choosing it changes nothing in your games."
LEGAL = (
    "Furokuya is free and open source. It doesn't sell, host or include any games or patches, "
    "and isn't affiliated with any game maker or with Steam."
)
_LEAST_TEXT = 420  # her place is further to the right when the texts need the room
_DRAW_DELAY_MS = 30


class _Text(NamedTuple):
    lines: List[str]
    size: int
    bold: bool
    x: float
    y: float
    step: float  # from one line to the next


class FirstRunPage(ctk.CTkFrame):
    """Asks for the patch folder, and offers the other ways to start. Everything lies on one picture."""

    def __init__(
        self,
        parent: Any,
        *,
        choose: Callable[[], Any],
        use_share: Callable[[], Any],
        add_game: Callable[[], Any],
        open_settings: Callable[[], Any],
    ):
        super().__init__(parent, fg_color=COLOR_HINT_BAR, corner_radius=0)
        self._drawn = (0, 0)
        self._draw_job: Optional[str] = None
        self._texts: List[_Text] = []
        self._her: Tuple[int, int, int] = (0, 0, 0)  # left, top and width
        self._logo: Tuple[int, int, int] = (0, 0, 0)  # left, top and height

        self.btn_settings = ClearButton(
            self, text="Settings", image=icon("sliders"), font=ctk.CTkFont(size=16, weight="bold"), command=open_settings
        )
        self.btn_choose = ClearButton(self, solid=True, text="Choose folder", command=choose, **PRIMARY_BUTTON)
        self.btn_share = ClearButton(self, underlined=True, text="Use a network share", command=use_share)
        self.btn_add = ClearButton(self, underlined=True, text="Add a game that is not from Steam", command=add_game)
        self._backdrop = Backdrop(self, [])
        for button in (self.btn_settings, self.btn_choose, self.btn_share, self.btn_add):
            self._backdrop.add_button(button)
        self.bind("<Configure>", self._resized, add="+")

        def control(name: str, button: ClearButton) -> Control:
            return Control(name, button, button.invoke, (4, 0))

        self.rows: List[List[Control]] = [
            [control("settings", self.btn_settings)],
            [control("choose folder", self.btn_choose), control("network share", self.btn_share)],
            [control("add", self.btn_add)],
        ]

    def is_drawn(self) -> bool:
        return self._drawn != (0, 0) and self._draw_job is None

    def _resized(self, _event: Any) -> None:
        scale = self._get_widget_scaling()
        size = round(self.winfo_width() / scale), round(self.winfo_height() / scale)
        if min(size) <= 1 or size == self._drawn:
            return
        self._drawn = size
        self._arrange(*size)
        self._backdrop.show(self.winfo_height())
        tkinter.Misc.lower(self._canvas)  # customtkinter paints the frame on it, and the picture goes above that
        if self._draw_job is not None:
            self.after_cancel(self._draw_job)
        self._draw_job = self.after(_DRAW_DELAY_MS, self._draw_picture)

    # ------------------------------------------------------------ the places, before scaling

    def _arrange(self, width: int, height: int) -> None:
        compact = is_compact(width)

        def big(large: int, small: int) -> int:
            return small if compact else large

        margin, below = big(48, 32), big(24, 14)
        her = round(min(height * 0.735, width * 0.46))
        left = max(width - her - big(56, 37), margin + _LEAST_TEXT)
        # In a narrow window the settings are above her, not beside her.
        self._her = (left, max(6 if width >= 900 else 14 + MIN_TOUCH_TARGET, height - round(her * 1.539)), her)
        room = min(left - margin - 8, big(560, 480))

        self._texts = []
        self._logo = (margin, big(56, 28), big(104, 76))
        under_logo = self._logo[1] + self._logo[2] + big(18, 10)
        under_logo = self._say(TAGLINE, big(20, 17), True, margin, under_logo, room)

        question, words = big(34, 27), big(18, 16)
        y: float = max(round(height * big(487, 417) / 1000), under_logo + 12)
        y = self._say(QUESTION, question, True, margin, y, room, 1.2) + big(12, 8)
        y = self._say(HELP, words, False, margin, y, room) + below

        for button, size in ((self.btn_choose, big(19, 17)), (self.btn_share, big(18, 17)), (self.btn_add, big(18, 17))):
            font = ctk.CTkFont(size=size, weight="bold")
            button.configure(
                font=font, width=text_width(font, button.cget("text")) + (2 * big(36, 26) if button.solid else 16),
                height=big(56, 48) if button.solid else MIN_TOUCH_TARGET,
            )
        choose = self.btn_choose
        self.btn_settings.configure(width=124, height=MIN_TOUCH_TARGET)
        self.btn_settings.place(x=width - 24, y=14, anchor="ne")
        choose.place(x=margin, y=y)
        high, wide = choose.cget("height"), choose.cget("width")
        self.btn_share.place(x=margin + wide + 20, y=y + (high - MIN_TOUCH_TARGET) / 2)
        y += high + 8
        self.btn_add.place(x=margin - 8, y=y)
        y += MIN_TOUCH_TARGET

        lines = wrapped(ctk.CTkFont(size=14), LEGAL, room)
        top = height - big(20, 12) - len(lines) * 20
        if top >= y + 6:
            self._say(LEGAL, 14, False, margin, top, room, 20 / 14)

    def _say(
        self, text: str, size: int, bold: bool, x: float, y: float, room: int, step: float = 1.45
    ) -> float:
        """Put a paragraph there. Returns where the next one can start."""
        lines = wrapped(ctk.CTkFont(size=size, weight="bold" if bold else "normal"), text, room)
        self._texts.append(_Text(lines, size, bold, x, y, size * step))
        return y + len(lines) * size * step

    # ------------------------------------------------------------ the picture

    def _draw_picture(self) -> None:
        self._draw_job = None
        scale = self._get_widget_scaling()
        size = self.winfo_width(), self.winfo_height()
        with Image.open(LAKE) as lake:
            picture = ImageOps.fit(lake.convert("RGB"), size, Image.Resampling.BICUBIC, centering=(0.5, 1))
        left, top, wide = (round(part * scale) for part in self._her)
        with Image.open(HER) as opened:
            her = opened.convert("RGBa").resize((wide, round(wide * opened.height / opened.width)), Image.Resampling.LANCZOS)
        picture.paste(her.convert("RGBA"), (left, top), her.getchannel("a"))

        written = Image.new("RGBA", size, COLOR_TEXT_PRIMARY + "00")
        left, top, high = (round(part * scale) for part in self._logo)
        with Image.open(LOGO) as logo:
            shown = logo.convert("RGBA").resize((round(logo.width * high / logo.height), high), Image.Resampling.LANCZOS)
        written.paste(shown, (left, top))
        draw = ImageDraw.Draw(written)
        for text in self._texts:
            file = FONT_FOLDER / f"ZenKakuGothicNew-{'Bold' if text.bold else 'Medium'}.ttf"
            font = ImageFont.truetype(str(file), round(text.size * scale))
            for number, line in enumerate(text.lines):
                middle = (text.y + (number + 0.5) * text.step) * scale
                draw.text((text.x * scale, middle), line, COLOR_TEXT_PRIMARY, font, anchor="lm")
        # A dark edge around the letters: the picture is light in places.
        around = written.getchannel("A").filter(ImageFilter.GaussianBlur(5 * scale))
        picture.paste(COLOR_HINT_BAR, (0, 0), around.point([min(230, round(value * 1.8)) for value in range(256)]))
        picture.paste(written, (0, 0), written)
        self._backdrop.align()  # a button that moved without another size told nobody
        self._backdrop.paint(ImageTk.PhotoImage(picture, master=self), COLOR_HINT_BAR)
