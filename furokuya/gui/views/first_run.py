"""The page shown until a patch folder is chosen."""

import logging
from pathlib import Path
from typing import Any, Callable, List, Optional

import customtkinter as ctk
from PIL import Image, ImageFilter, ImageOps

from ..focus import Control
from ..icons import icon
from ..library_layout import is_compact
from ..theme import (
    COLOR_CANVAS,
    COLOR_TEXT_PRIMARY,
    COLOR_TEXT_SECONDARY,
    MIN_TOUCH_TARGET,
    PLAIN_BUTTON,
    STRIP_BUTTON,
    STRIP_READY,
)

logger = logging.getLogger(__name__)

PICTURE = Path(__file__).resolve().parent.parent / "pictures" / "first_run.jpg"
LOGO = PICTURE.with_name("logo.png")
_LOGO_HEIGHT = 48
_BELOW_PICTURE = 390  # the strip, the text and the two buttons
_PICTURE_HEIGHTS = (90, 460)


class FirstRunPage(ctk.CTkFrame):
    """Asks for the patch folder, and offers the other ways to start."""

    def __init__(
        self,
        parent: Any,
        *,
        choose: Callable[[], Any],
        use_share: Callable[[], Any],
        add_game: Callable[[], Any],
        open_settings: Callable[[], Any],
    ):
        super().__init__(parent, fg_color=COLOR_CANVAS, corner_radius=0)
        self.grid_columnconfigure(0, weight=1)
        self._drawn = (0, 0)
        self._draw_job: Optional[str] = None
        self._picture, self._logo = self._open_picture(PICTURE, "RGB"), self._open_picture(LOGO, "RGBA")

        self._banner = ctk.CTkLabel(self, text="", corner_radius=0, fg_color=COLOR_CANVAS, height=_PICTURE_HEIGHTS[0])
        self._banner.grid(row=0, column=0, sticky="ew")
        # Square, because the picture behind it cannot show through at the corners.
        self.btn_settings = ctk.CTkButton(
            self,
            text="Settings",
            image=icon("sliders"),
            height=MIN_TOUCH_TARGET,
            width=124,
            corner_radius=0,
            fg_color=COLOR_CANVAS,
            hover_color=PLAIN_BUTTON["hover_color"],
            text_color=COLOR_TEXT_PRIMARY,
            font=ctk.CTkFont(size=16, weight="bold"),
            command=open_settings,
        )
        self.btn_settings.place(relx=1, x=-24, y=14, anchor="ne")

        fill, ink = STRIP_READY
        self._strip = ctk.CTkFrame(self, fg_color=fill, corner_radius=0)
        self._strip.grid(row=1, column=0, sticky="ew")
        self._strip.grid_columnconfigure(0, weight=1)
        self._heading = ctk.CTkLabel(
            self._strip,
            text="Where do you keep your patches?",
            text_color=ink,
            font=ctk.CTkFont(size=28, weight="bold"),
            anchor="w",
        )
        self._heading.grid(row=0, column=0, sticky="ew")
        self.btn_choose = ctk.CTkButton(
            self._strip,
            text="Choose folder",
            height=56,
            width=176,
            font=ctk.CTkFont(size=19, weight="bold"),
            **STRIP_BUTTON,
            command=choose,
        )
        self.btn_choose.grid(row=0, column=1, pady=12)

        self._below = ctk.CTkFrame(self, fg_color="transparent")
        self._below.grid(row=2, column=0, sticky="nsew")
        self._below.grid_columnconfigure((0, 1), weight=1, uniform="half")
        words = ctk.CTkFrame(self._below, fg_color="transparent")
        words.grid(row=0, column=0, sticky="new")
        self._texts = [
            ctk.CTkLabel(
                words, text=text, text_color=color, font=ctk.CTkFont(size=17), justify="left", anchor="w"
            )
            for text, color in (
                (
                    "Pick the folder your downloaded patches are in. Furokuya reads it and shows which of your "
                    "games each patch is for.",
                    COLOR_TEXT_PRIMARY,
                ),
                (
                    "Choosing a folder changes nothing in your games. A patch is only applied when you say so.",
                    COLOR_TEXT_SECONDARY,
                ),
            )
        ]
        for label in self._texts:
            label.pack(anchor="w", pady=(0, 14))
        others = ctk.CTkFrame(self._below, fg_color="transparent")
        others.grid(row=0, column=1, sticky="new")
        self.btn_share, self.btn_add = (
            ctk.CTkButton(
                others,
                text=text,
                height=48,
                anchor="w",
                border_spacing=12,
                font=ctk.CTkFont(size=16, weight="bold"),
                **PLAIN_BUTTON,
                command=command,
            )
            for text, command in (
                ("Use a network share instead", use_share),
                ("Add a game that is not from Steam", add_game),
            )
        )
        for button in (self.btn_share, self.btn_add):
            button.pack(fill="x", pady=(0, 8))
        self.bind("<Configure>", self._resized, add="+")

        ring = (4, 0)
        self.rows: List[List[Control]] = [
            [Control(name, button, button.invoke, ring)]
            for name, button in (
                ("settings", self.btn_settings),
                ("choose folder", self.btn_choose),
                ("network share", self.btn_share),
                ("add", self.btn_add),
            )
        ]

    @staticmethod
    def _open_picture(path: Path, mode: str) -> Optional[Image.Image]:
        try:
            with Image.open(path) as picture:
                return picture.convert(mode)
        except OSError as exc:
            logger.warning("Could not open a picture of the first page: %s", exc)
            return None

    def _resized(self, event: Any) -> None:
        if event.widget is not self and event.widget is not getattr(self, "_canvas", None):
            return
        scaling = self._get_widget_scaling()
        width, height = round(event.width / scaling), round(event.height / scaling)
        if width <= 1 or (width, height) == self._drawn:
            return
        self._drawn = (width, height)
        compact = is_compact(width)
        margin = 24 if compact else 48
        self._heading.grid(padx=(margin, 16))
        self._heading.configure(font=ctk.CTkFont(size=24 if compact else 28, weight="bold"))
        self.btn_choose.grid(padx=(0, margin))
        self._below.grid(padx=margin, pady=(24 if compact else 36, 0))
        for label in self._texts:
            label.configure(wraplength=(width - 2 * margin) // 2 - 32)
        self._banner.configure(height=self._picture_height())
        if self._draw_job is not None:
            self.after_cancel(self._draw_job)
        self._draw_job = self.after(30, self._draw_picture)

    def _picture_height(self) -> int:
        low, high = _PICTURE_HEIGHTS
        return min(max(self._drawn[1] - _BELOW_PICTURE, low), high)

    def _draw_picture(self) -> None:
        self._draw_job = None
        if self._picture is None:
            return
        size = (self._drawn[0], self._picture_height())
        fitted = ImageOps.fit(self._picture, size, method=Image.Resampling.BICUBIC, centering=(0.5, 0.4))
        self._sign(fitted)
        self._banner.configure(image=ctk.CTkImage(light_image=fitted, dark_image=fitted, size=size))

    def _sign(self, picture: Image.Image) -> None:
        """Put the logo in the corner across from the Settings button, on a soft shadow."""
        if self._logo is None:
            return
        logo = self._logo.resize(
            (round(self._logo.width * _LOGO_HEIGHT / self._logo.height), _LOGO_HEIGHT), Image.Resampling.LANCZOS
        )
        place = (24 if is_compact(picture.width) else 48, 14)
        shadow = Image.new("L", picture.size)
        shadow.paste(logo.getchannel("A"), place)
        shadow = shadow.filter(ImageFilter.GaussianBlur(10)).point([min(230, value * 2) for value in range(256)])
        picture.paste(COLOR_CANVAS, (0, 0), shadow)
        picture.paste(logo, place, logo)
