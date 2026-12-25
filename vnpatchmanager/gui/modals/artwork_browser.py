"""
Interactive artwork browser modal dialog for selecting SteamGridDB and VNDB visual assets.
"""

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple
from PIL import Image, ImageSequence
import customtkinter as ctk

from ...cover_art_manager import DOWNLOAD_POOL_SIZE
from ...pictures import open_picture
from ...steamgriddb_client import find_game, is_video
from ...types import LibraryGame
from ...controller_manager import (
    ACTION_UP,
    ACTION_DOWN,
    ACTION_LEFT,
    ACTION_RIGHT,
    ACTION_SELECT,
    ACTION_BACK,
    ACTION_QUICK_ACTION,
    ACTION_SEARCH,
    ACTION_PREV_TAB,
    ACTION_NEXT_TAB,
    ACTION_SCROLL_UP,
    ACTION_SCROLL_DOWN,
)
from ..constants import (
    COLOR_MODAL_CANVAS,
    COLOR_SURFACE_DARK,
    COLOR_SURFACE_BORDER,
    COLOR_BORDER_FOCUSED,
    COLOR_PRIMARY_BLUE,
    COLOR_PRIMARY_HOVER,
    COLOR_STATUS_GREEN,
    COLOR_TEXT_WHITE,
    COLOR_TEXT_MUTED,
)

from .. import closing, dialogs, jobs
from ..outcomes import tell
from ..theme import MIN_TOUCH_TARGET
from .non_steam_modal import MODAL_FONT

logger = logging.getLogger(__name__)

IMAGE_PATTERNS = ("*.png", "*.jpg", "*.jpeg", "*.webp", "*.bmp")

# Preview downloads run on a small pool (DOWNLOAD_POOL_SIZE, shared with the
# library cover prefetch; the Deck's Wi-Fi and CPU are limited).
# Frames decoded for the one focused animated card.
MAX_ANIMATION_FRAMES = 120


def _thumb_size(asset_type: str) -> tuple:
    if asset_type == "capsule":
        return (180, 270)
    if asset_type == "hero":
        return (240, 78)
    if asset_type == "logo":
        return (200, 112)
    if asset_type == "icon":
        return (80, 80)
    return (230, 108)


def _grid_columns(asset_type: str) -> int:
    """Columns the thumbnail grid renders (also what pad Up/Down jump by)."""
    return 4 if asset_type == "icon" else 3


class _Picks:
    """Pictures the user chose, applied one after the other.

    A new choice for a slot (one game's capsule, hero, …) replaces the one that still
    waits for the same slot, so the last choice is the one that stays. The queue
    belongs to the main window: a pick made in a browser that was closed since counts too.
    """

    def __init__(self) -> None:
        self._running = False
        self._waiting: Dict[Tuple[str, str], Tuple[Callable[[], None], Callable[[], None]]] = {}

    @staticmethod
    def of(app: Any) -> "_Picks":
        picks = getattr(app, "_picture_picks", None)
        if picks is None:
            picks = app._picture_picks = _Picks()
        return picks

    def add(self, slot: Tuple[str, str], start: Callable[[], None], replaced: Callable[[], None]) -> bool:
        """Run ``start`` now, or when the others are done. Returns whether it runs now. Main thread, like all of this.

        ``start`` ends in a call of ``finished``. ``replaced`` is called instead when a later pick took its place.
        """
        if self._running:
            older = self._waiting.pop(slot, None)
            self._waiting[slot] = (start, replaced)
            if older is not None:
                older[1]()
            return False
        self._running = True
        start()
        return True

    def finished(self) -> None:
        if not self._waiting:
            self._running = False
            return
        start, _replaced = self._waiting.pop(next(iter(self._waiting)))
        start()


def _wrap_row(frame: Any, widgets: List[Any], *, last: Any) -> None:
    """Lay out children of ``frame`` from left to right, and on further lines when it is too narrow.

    ``last`` is at the right end of its line. The order stays the same, so the pad order does too.
    """
    gap = 10
    lines: List[Any] = []
    shown: List[List[Any]] = []

    def _layout(event: Any = None) -> None:
        width = event.width if event is not None else frame.winfo_width()
        wanted: List[List[Any]] = [[]]
        used = 0
        for widget in (*widgets, last):
            needs = widget.winfo_reqwidth() + round(gap * widget._get_widget_scaling())
            if wanted[-1] and used + needs > width:
                wanted.append([])
                used = 0
            wanted[-1].append(widget)
            used += needs
        if wanted == shown:
            return
        shown[:] = wanted
        while len(lines) < len(wanted):
            line = ctk.CTkFrame(frame, fg_color="transparent", height=0)
            line.lower()  # the widgets are its siblings and must stay above it
            lines.append(line)
        for line in lines:
            line.pack_forget()
        for line, members in zip(lines, wanted):
            line.pack(fill="x", pady=(0, 4))
            for widget in members:
                widget.pack_forget()
                widget.pack(in_=line, side="right" if widget is last else "left", padx=(0, 0 if widget is last else gap))

    frame.update_idletasks()
    _layout()
    frame.bind("<Configure>", _layout, add="+")


def show_artwork_browser_modal(app: Any, app_id: str, game_data: LibraryGame):
    """Opens an interactive artwork browser modal to choose Capsule, Wide Header, Hero, Logo, or Icon."""
    game_name = game_data.get("name", "")
    # An in-window overlay (not a separate window), filling most of the window.
    # ``modal`` is the full-window scrim (what callers hold); ``body`` is the card.
    modal, body = dialogs.open_panel(app, fg_color=COLOR_MODAL_CANVAS)
    modal.update_idletasks()

    # Modal Header Bar
    header_frame = ctk.CTkFrame(body, fg_color=COLOR_SURFACE_DARK, corner_radius=0, height=60)
    header_frame.pack(fill="x", padx=0, pady=(0, 10))
    header_frame.pack_propagate(False)

    # Packed before the title, so a long one never pushes it out.
    btn_close = ctk.CTkButton(
        header_frame,
        text="Close",
        width=90,
        height=MIN_TOUCH_TARGET,
        font=ctk.CTkFont(size=MODAL_FONT),
        fg_color=COLOR_SURFACE_BORDER,
        hover_color="#3f3f46",
        command=lambda: _close_modal(),
    )
    btn_close.pack(side="right", padx=16, pady=8)

    ctk.CTkLabel(
        header_frame,
        text=f"🎨 Artwork Browser: {game_name}",
        font=ctk.CTkFont(size=18, weight="bold"),
        text_color=COLOR_TEXT_WHITE,
        anchor="w",
    ).pack(side="left", fill="x", expand=True, padx=(16, 0), pady=12)

    # Asset Type Selector & Search Bar Frame
    control_frame = ctk.CTkFrame(body, fg_color="transparent")
    control_frame.pack(fill="x", padx=16, pady=(0, 8))

    tab_buttons = [
        ("Capsule (600x900)", "capsule"),
        ("Wide Header", "wide"),
        ("Hero Banner", "hero"),
        ("Logo (PNG)", "logo"),
        ("Icon", "icon"),
    ]

    seg_frame = ctk.CTkFrame(
        control_frame,
        fg_color="#18181b",
        border_color=COLOR_BORDER_FOCUSED,
        border_width=2,
        corner_radius=8,
    )

    seg_type = ctk.CTkSegmentedButton(
        seg_frame,
        values=[name for name, _ in tab_buttons],
        height=MIN_TOUCH_TARGET - 8,
        font=ctk.CTkFont(size=MODAL_FONT),
        command=lambda v: _on_category_changed(v),
        fg_color="#18181b",
        selected_color=COLOR_PRIMARY_BLUE,
        selected_hover_color=COLOR_PRIMARY_HOVER,
        unselected_hover_color=COLOR_SURFACE_BORDER,
        text_color=COLOR_TEXT_WHITE,
    )
    seg_type.set("Capsule (600x900)")
    seg_type.pack(padx=2, pady=2)

    # 18+ / NSFW Toggle in Modal
    switch_modal_nsfw = ctk.CTkSwitch(
        control_frame,
        text="🔞 18+ Art",
        font=ctk.CTkFont(size=MODAL_FONT),
        text_color=COLOR_TEXT_WHITE,
        progress_color="#ec4899",
        command=lambda: _fetch_and_render_assets(),
    )
    if app.config_manager.config.get("steamgriddb_nsfw", True):
        switch_modal_nsfw.select()
    else:
        switch_modal_nsfw.deselect()

    # Animated Art Toggle in Modal
    switch_modal_animated = ctk.CTkSwitch(
        control_frame,
        text="✨ Animated",
        font=ctk.CTkFont(size=MODAL_FONT),
        text_color=COLOR_TEXT_WHITE,
        progress_color="#a855f7",
        command=lambda: _fetch_and_render_assets(),
    )
    if app.config_manager.config.get("steamgriddb_animated", True):
        switch_modal_animated.select()
    else:
        switch_modal_animated.deselect()

    # Local File Upload Button
    btn_local_file = ctk.CTkButton(
        control_frame,
        text="📁 Local File...",
        width=130,
        height=MIN_TOUCH_TARGET,
        font=ctk.CTkFont(size=MODAL_FONT),
        fg_color=COLOR_SURFACE_BORDER,
        hover_color="#3f3f46",
        command=lambda: _on_local_file_upload(),
    )
    _wrap_row(control_frame, [seg_frame, switch_modal_nsfw, switch_modal_animated], last=btn_local_file)

    # Scrollable Thumbnail Grid
    scroll_grid = ctk.CTkScrollableFrame(
        body, fg_color="#000000", corner_radius=8, border_width=1, border_color=COLOR_SURFACE_BORDER
    )
    scroll_grid.pack(fill="both", expand=True, padx=16, pady=(0, 10))
    scroll_grid.grid_columnconfigure((0, 1, 2, 3), weight=1)

    # Status & Action Footer
    modal_footer = ctk.CTkFrame(body, fg_color=COLOR_SURFACE_DARK, corner_radius=0, height=45)
    modal_footer.pack(fill="x", side="bottom")
    modal_footer.pack_propagate(False)

    lbl_modal_status = ctk.CTkLabel(
        modal_footer,
        text="Loading visual assets from SteamGridDB & VNDB...",
        font=ctk.CTkFont(size=MODAL_FONT),
        text_color=COLOR_TEXT_MUTED,
    )
    lbl_modal_status.pack(side="left", padx=16, pady=10)

    # Controller Spatial Navigation for Artwork Browser Modal
    modal_card_widgets = []
    loaded_thumb_images = []
    # One pending timer per animated card (replaced on every frame), so the
    # table never grows while the browser stays open.
    active_animation_timers: dict = {}
    # Bumped on every tab or toggle change, and on closing; a slower earlier fetch sees a
    # different number and drops its result instead of filling the new grid.
    fetch_generation = {"n": 0}
    # Static previews per (tab, nsfw, animated): going back to a tab already
    # loaded in this browser costs no network.
    tab_cache: dict = {}
    # Only the focused card animates. ``token`` invalidates a running or
    # still-downloading animation when focus moves; ``idx`` is the card shown.
    anim_state: dict = {"token": 0, "idx": None}
    full_frames_cache: dict = {}

    def _stop_card_animation():
        anim_state["token"] += 1
        prev = anim_state["idx"]
        anim_state["idx"] = None
        _cancel_animations()
        if prev is not None and prev < len(modal_card_widgets):
            entry = modal_card_widgets[prev]
            try:
                if entry["label"].winfo_exists():
                    entry["label"].configure(image=entry["static"])
            except Exception:
                pass

    def _load_full_frames(url, size, mode):
        """Decode every frame of the full animated asset (focused card only)."""
        if url in full_frames_cache:
            return full_frames_cache[url]
        raw = app.steamgriddb_client.download_image_bytes(url, timeout=7)
        if not raw:
            return None
        pil_raw = open_picture(raw)
        frames, durations = [], []
        for frame in ImageSequence.Iterator(pil_raw):
            if len(frames) >= MAX_ANIMATION_FRAMES:
                break
            res = frame.convert(mode).resize(size, Image.Resampling.BICUBIC)
            frames.append(ctk.CTkImage(light_image=res, dark_image=res, size=size))
            durations.append(max(frame.info.get("duration", 100), 30))
        result = (frames, durations) if len(frames) > 1 else None
        # Keep at most one decoded animation; the next focus replaces it.
        full_frames_cache.clear()
        full_frames_cache[url] = result
        return result

    def _sync_card_animation():
        """Animate the focused card (if animated art is on); stop everything else."""
        if not modal.winfo_exists():
            return
        idx = modal_focus_state["card_idx"] if modal_focus_state["zone"] == "GRID" else None
        if idx is not None and not (0 <= idx < len(modal_card_widgets)):
            idx = None
        if idx is not None:
            entry = modal_card_widgets[idx]
            if not (entry["animated"] and switch_modal_animated.get()):
                idx = None
        if idx == anim_state["idx"]:
            return
        _stop_card_animation()
        if idx is None:
            return
        anim_state["idx"] = idx
        token = anim_state["token"]
        entry = modal_card_widgets[idx]

        def _download():
            try:
                loaded = _load_full_frames(entry["url"], entry["size"], entry["mode"])
            except Exception as ex:
                logger.warning("Could not load animation %s: %s", entry["url"], ex)
                return
            if not loaded:
                return
            frames, durations = loaded

            def _start():
                if token != anim_state["token"]:
                    return
                label = entry["label"]

                def _step(frame_i=0):
                    if token != anim_state["token"]:
                        return
                    try:
                        if label.winfo_exists():
                            label.configure(image=frames[frame_i])
                            nxt = (frame_i + 1) % len(frames)
                            active_animation_timers[str(label)] = modal.after(
                                durations[frame_i], lambda: _step(nxt)
                            )
                    except Exception:
                        pass

                _step(0)

            app.run_on_main_thread(_start)

        threading.Thread(target=_download, daemon=True).start()

    # Columns the grid currently shows, and the call-to-action button of the
    # empty (no API key) page when it is on screen.
    grid_state: dict = {"cols": 3}
    empty_state: dict = {"btn": None}
    modal_focus_state = {
        "zone": "GRID",
        "tab_idx": 0,
        "card_idx": 0,
        "control_idx": 0,
    }

    def _cancel_animations():
        for timer_id in list(active_animation_timers.values()):
            try:
                modal.after_cancel(timer_id)
            except Exception:
                pass
        active_animation_timers.clear()

    def _empty_button_alive() -> bool:
        btn = empty_state["btn"]
        try:
            return btn is not None and bool(btn.winfo_exists())
        except Exception:
            return False

    def _apply_modal_focus_visuals():
        if not modal.winfo_exists():
            return
        zone = modal_focus_state["zone"]
        if _empty_button_alive():
            empty_state["btn"].configure(
                border_width=3 if zone == "EMPTY" else 0, border_color=COLOR_BORDER_FOCUSED
            )
        c_idx = modal_focus_state["card_idx"]
        ctrl_idx = modal_focus_state["control_idx"]

        btn_close.configure(border_width=3 if zone == "CLOSE" else 0, border_color=COLOR_BORDER_FOCUSED)
        if seg_frame.winfo_exists():
            if zone == "TABS":
                seg_frame.configure(border_color=COLOR_BORDER_FOCUSED, border_width=2)
            else:
                seg_frame.configure(border_color=COLOR_SURFACE_BORDER, border_width=1)

        if zone == "CONTROLS":
            switch_modal_nsfw.configure(
                progress_color=COLOR_BORDER_FOCUSED if ctrl_idx == 0 else "#ec4899",
                text_color="#60a5fa" if ctrl_idx == 0 else COLOR_TEXT_WHITE,
            )
            switch_modal_animated.configure(
                progress_color=COLOR_BORDER_FOCUSED if ctrl_idx == 1 else "#a855f7",
                text_color="#60a5fa" if ctrl_idx == 1 else COLOR_TEXT_WHITE,
            )
            btn_local_file.configure(
                border_color=COLOR_BORDER_FOCUSED if ctrl_idx == 2 else "#3f3f46",
                border_width=2 if ctrl_idx == 2 else 0,
                text_color="#60a5fa" if ctrl_idx == 2 else COLOR_TEXT_WHITE,
            )
        else:
            switch_modal_nsfw.configure(progress_color="#ec4899", text_color=COLOR_TEXT_WHITE)
            switch_modal_animated.configure(progress_color="#a855f7", text_color=COLOR_TEXT_WHITE)
            btn_local_file.configure(border_color="#3f3f46", border_width=0, text_color=COLOR_TEXT_WHITE)

        for idx, item_w in enumerate(modal_card_widgets):
            card = item_w["card"]
            btn = item_w["btn"]
            if card.winfo_exists():
                if zone == "GRID" and idx == c_idx:
                    card.configure(border_color=COLOR_BORDER_FOCUSED, border_width=2, fg_color="#18181b")
                    btn.configure(fg_color=COLOR_PRIMARY_BLUE, hover_color=COLOR_PRIMARY_HOVER)
                    try:
                        card_y = card.winfo_y()
                        frame_h = scroll_grid.winfo_height()
                        if card_y and frame_h and hasattr(scroll_grid, "_parent_canvas"):
                            scroll_grid._parent_canvas.yview_moveto(
                                max(0.0, min(1.0, card_y / max(scroll_grid._parent_canvas.bbox("all")[3], 1)))
                            )
                    except Exception:
                        pass
                else:
                    card.configure(border_color=COLOR_SURFACE_BORDER, border_width=1, fg_color="#121212")
                    btn.configure(fg_color=COLOR_SURFACE_BORDER, hover_color="#3f3f46")
        _sync_card_animation()

    def _handle_modal_controller(action: str):
        num_cards = len(modal_card_widgets)
        curr_zone = modal_focus_state["zone"]

        if action == ACTION_PREV_TAB:
            t_names = [name for name, _ in tab_buttons]
            curr_t = seg_type.get()
            curr_i = t_names.index(curr_t) if curr_t in t_names else 0
            next_i = (curr_i - 1) % len(t_names)
            seg_type.set(t_names[next_i])
            modal_focus_state["tab_idx"] = next_i
            modal_focus_state["card_idx"] = 0
            _apply_modal_focus_visuals()
            _fetch_and_render_assets()
            return
        elif action == ACTION_NEXT_TAB:
            t_names = [name for name, _ in tab_buttons]
            curr_t = seg_type.get()
            curr_i = t_names.index(curr_t) if curr_t in t_names else 0
            next_i = (curr_i + 1) % len(t_names)
            seg_type.set(t_names[next_i])
            modal_focus_state["tab_idx"] = next_i
            modal_focus_state["card_idx"] = 0
            _apply_modal_focus_visuals()
            _fetch_and_render_assets()
            return

        if action == ACTION_SCROLL_UP:
            try:
                scroll_grid._parent_canvas.yview_scroll(-4, "units")
            except Exception:
                pass
            return
        elif action == ACTION_SCROLL_DOWN:
            try:
                scroll_grid._parent_canvas.yview_scroll(4, "units")
            except Exception:
                pass
            return

        if action == ACTION_BACK:
            _close_modal()
            return

        if action == ACTION_QUICK_ACTION:
            switch_modal_animated.toggle()  # its command fetches
            return

        if action == ACTION_SEARCH:
            _on_local_file_upload()
            return

        if curr_zone == "CLOSE":
            if action == ACTION_DOWN:
                modal_focus_state["zone"] = "TABS"
                _apply_modal_focus_visuals()
            elif action == ACTION_SELECT:
                _close_modal()
            return

        if curr_zone == "TABS":
            t_names = [name for name, _ in tab_buttons]
            curr_t = seg_type.get()
            curr_i = t_names.index(curr_t) if curr_t in t_names else 0

            if action == ACTION_LEFT:
                next_i = (curr_i - 1) % len(t_names)
                seg_type.set(t_names[next_i])
                modal_focus_state["tab_idx"] = next_i
                _apply_modal_focus_visuals()
                _fetch_and_render_assets()
            elif action == ACTION_RIGHT:
                if curr_i == len(t_names) - 1:
                    modal_focus_state["zone"] = "CONTROLS"
                    modal_focus_state["control_idx"] = 0
                    _apply_modal_focus_visuals()
                else:
                    next_i = (curr_i + 1) % len(t_names)
                    seg_type.set(t_names[next_i])
                    modal_focus_state["tab_idx"] = next_i
                    _apply_modal_focus_visuals()
                    _fetch_and_render_assets()
            elif action == ACTION_UP:
                modal_focus_state["zone"] = "CLOSE"
                _apply_modal_focus_visuals()
            elif action == ACTION_DOWN:
                if num_cards > 0:
                    modal_focus_state["zone"] = "GRID"
                    modal_focus_state["card_idx"] = 0
                elif _empty_button_alive():
                    modal_focus_state["zone"] = "EMPTY"
                else:
                    modal_focus_state["zone"] = "CONTROLS"
                    modal_focus_state["control_idx"] = 0
                _apply_modal_focus_visuals()
            elif action == ACTION_SELECT:
                if num_cards > 0:
                    modal_focus_state["zone"] = "GRID"
                    modal_focus_state["card_idx"] = 0
                    _apply_modal_focus_visuals()
            return

        if curr_zone == "CONTROLS":
            c_i = modal_focus_state["control_idx"]
            if action == ACTION_LEFT:
                if c_i == 0:
                    modal_focus_state["zone"] = "TABS"
                    _apply_modal_focus_visuals()
                else:
                    modal_focus_state["control_idx"] = c_i - 1
                    _apply_modal_focus_visuals()
            elif action == ACTION_RIGHT:
                if c_i < 2:
                    modal_focus_state["control_idx"] = c_i + 1
                    _apply_modal_focus_visuals()
            elif action == ACTION_DOWN:
                if num_cards > 0:
                    modal_focus_state["zone"] = "GRID"
                    modal_focus_state["card_idx"] = 0
                    _apply_modal_focus_visuals()
                elif _empty_button_alive():
                    modal_focus_state["zone"] = "EMPTY"
                    _apply_modal_focus_visuals()
            elif action == ACTION_UP:
                modal_focus_state["zone"] = "TABS"
                _apply_modal_focus_visuals()
            elif action == ACTION_SELECT:
                if c_i == 0:
                    switch_modal_nsfw.toggle()
                elif c_i == 1:
                    switch_modal_animated.toggle()
                elif c_i == 2:
                    _on_local_file_upload()
            return

        if curr_zone == "EMPTY":
            # The "Open settings" call-to-action shown when there is no API key.
            if not _empty_button_alive():
                modal_focus_state["zone"] = "TABS"
                _apply_modal_focus_visuals()
            elif action == ACTION_UP:
                modal_focus_state["zone"] = "CONTROLS"
                _apply_modal_focus_visuals()
            elif action == ACTION_SELECT:
                empty_state["btn"].invoke()
            return

        if curr_zone == "GRID":
            cols = max(1, grid_state["cols"])
            curr_card = modal_focus_state["card_idx"]
            if not num_cards and action != ACTION_UP:
                # Still loading, or nothing was found: no card to move to.
                if action == ACTION_DOWN and _empty_button_alive():
                    modal_focus_state["zone"] = "EMPTY"
                    _apply_modal_focus_visuals()
                return

            if action == ACTION_UP:
                if curr_card < cols:
                    modal_focus_state["zone"] = "TABS"
                    _apply_modal_focus_visuals()
                else:
                    modal_focus_state["card_idx"] = max(0, curr_card - cols)
                    _apply_modal_focus_visuals()
            elif action == ACTION_DOWN:
                if curr_card + cols < num_cards:
                    modal_focus_state["card_idx"] = curr_card + cols
                    _apply_modal_focus_visuals()
                else:
                    modal_focus_state["card_idx"] = min(num_cards - 1, curr_card + cols)
                    _apply_modal_focus_visuals()
            elif action == ACTION_LEFT:
                if curr_card > 0:
                    modal_focus_state["card_idx"] = curr_card - 1
                    _apply_modal_focus_visuals()
            elif action == ACTION_RIGHT:
                if curr_card < num_cards - 1:
                    modal_focus_state["card_idx"] = curr_card + 1
                    _apply_modal_focus_visuals()
            elif action == ACTION_SELECT:
                if 0 <= curr_card < num_cards:
                    modal_card_widgets[curr_card]["btn"].invoke()
            return

    app.push_modal_controller_handler(_handle_modal_controller)

    # Keys reach the app's own key bindings, which go through its controller
    # stack, so the file picker opened over this browser gets them first.
    body.focus_set()

    def _close_modal():
        """Safe to call again."""
        if not modal.winfo_exists():
            return
        app.pop_modal_controller_handler(_handle_modal_controller)
        modal.after_cancel(first_fetch)
        fetch_generation["n"] += 1  # a running fetch stops, and draws nothing any more
        anim_state["token"] += 1
        _cancel_animations()
        dialogs.close_panel(app, modal)
        app._apply_focus_visuals()

    def _get_type_key(tab_name: str) -> str:
        for display_name, key in tab_buttons:
            if display_name == tab_name:
                return key
        return "capsule"

    def _refresh_banners():
        for widget, name, size in app._banner_widgets.get(str(app_id), []):
            try:
                widget.configure(image=app.cover_manager.get_cover_image(str(app_id), title=name, size=size))
            except Exception as ex:
                logger.warning(f"Error updating widget image: {ex}")

    # Results: this browser may be closed by the time they arrive (``tell``).

    def _show_applied(text: str):
        _refresh_banners()
        tell(app, lbl_modal_status, "", text, worked=True)

    def _show_failed(text: str):
        closing.keep_open(app)
        tell(app, lbl_modal_status, f"Artwork for {game_name}", text, worked=False)

    def _show_not_applied(asset_type: str, otherwise: str):
        """Say why a picture did not reach Steam. VNPM may still have saved it for its own pages."""
        problem = app.cover_manager.asset_problem(str(app_id), asset_type)
        if problem:
            _refresh_banners()
        _show_failed(problem or otherwise)

    def _pick(asset_type: str, start: Callable[[Callable[[], None]], None]):
        """Apply a picture when its turn comes. ``start`` calls what it is given, on the main thread, when it is over."""
        if jobs.closing(app):
            lbl_modal_status.configure(text=jobs.CLOSING_MESSAGE, text_color="#fbbf24")
            return
        picks = _Picks.of(app)
        done = closing.start_side_job(app, f"Applying {asset_type} artwork for {game_name}…")

        def _over():
            picks.finished()  # first: closing waits for the next one too
            done()

        if not picks.add((str(app_id), asset_type), lambda: start(_over), done):
            lbl_modal_status.configure(
                text=f"Another picture is still being applied. This {asset_type} is next.", text_color="#fbbf24"
            )

    def _apply_selected_asset(asset_url: str, asset_type: str):
        def _start(over: Callable[[], None]):
            if lbl_modal_status.winfo_exists():
                lbl_modal_status.configure(text=f"Downloading and applying {asset_type}...", text_color="#fbbf24")

            def _apply_thread():
                try:
                    success = app.cover_manager.download_and_set_specific_asset(
                        app_id=str(app_id),
                        asset_type=asset_type,
                        url=asset_url,
                        steamgriddb_client=app.steamgriddb_client,
                    )
                    if success:
                        app.run_on_main_thread(lambda: _show_applied(f"Applied {asset_type} artwork to {game_name}."))
                    else:
                        app.run_on_main_thread(
                            lambda: _show_not_applied(asset_type, f"Failed to decode or save {asset_type}.")
                        )
                except Exception as e:
                    err_msg = str(e)
                    logger.error(f"Error applying asset: {err_msg}", exc_info=True)
                    app.run_on_main_thread(lambda: _show_failed(f"Error: {err_msg}"))
                finally:
                    app.run_on_main_thread(over)

            threading.Thread(target=_apply_thread, daemon=True).start()

        _pick(asset_type, _start)

    def _on_local_file_upload():
        # Pad-driven picker over this browser (Y or "Local File..."); B in it
        # goes up a folder or cancels, it never closes the browser.
        dialogs.pick_path(
            app,
            _apply_local_file,
            title=f"Choose a local image for {game_name}",
            mode=dialogs.PICK_FILE,
            patterns=IMAGE_PATTERNS,
            host=modal,
        )

    def _apply_local_file(chosen):
        if not chosen or not modal.winfo_exists():
            return
        chosen_p = Path(chosen)
        curr_type = _get_type_key(seg_type.get())

        def _start(over: Callable[[], None]):
            try:
                raw_bytes = chosen_p.read_bytes()
                success = app.cover_manager.set_specific_grid_asset(str(app_id), curr_type, raw_bytes)
                if success:
                    _show_applied(f"Applied local image as {curr_type} artwork to {game_name}.")
                else:
                    _show_not_applied(
                        curr_type,
                        f"Could not use {chosen_p.name} as {curr_type} artwork. Pick a PNG, JPEG, WebP or BMP image.",
                    )
            except Exception as e:
                logger.error("Local artwork upload failed: %s", e, exc_info=True)
                _show_failed(f"Error loading local file: {e}")
            finally:
                over()

        _pick(curr_type, _start)

    def _fetch_and_render_assets():
        _stop_card_animation()
        fetch_generation["n"] += 1
        generation = fetch_generation["n"]
        for widget in scroll_grid.winfo_children():
            widget.destroy()
        loaded_thumb_images.clear()
        modal_card_widgets.clear()
        modal_focus_state["card_idx"] = 0
        empty_state["btn"] = None
        if modal_focus_state["zone"] == "EMPTY":
            modal_focus_state["zone"] = "TABS"

        curr_type = _get_type_key(seg_type.get())
        is_nsfw = bool(switch_modal_nsfw.get())
        is_animated = bool(switch_modal_animated.get())
        lbl_modal_status.configure(text=f"Fetching {curr_type} artwork...", text_color=COLOR_TEXT_MUTED)

        cache_key = (curr_type, is_nsfw, is_animated)

        def _replaced() -> bool:
            """True when another tab or toggle was chosen since, or the browser was closed."""
            return generation != fetch_generation["n"]

        def _collect():
            found_assets = []
            problem = None

            # 1. Check SteamGridDB if API key present
            if app.steamgriddb_client.has_api_key():
                sgdb_game_id, others = find_game(app.steamgriddb_client, app_id, game_name)
                if not sgdb_game_id and others:
                    # The user sees what it is before choosing it.
                    sgdb_game_id = others[0].get("id")

                if sgdb_game_id and not _replaced():
                    found_assets = app.steamgriddb_client.get_assets(
                        sgdb_game_id, curr_type, nsfw=is_nsfw, animated=is_animated
                    )
                problem = app.steamgriddb_client.last_problem

            if _replaced():
                return [], problem

            # 2. Add fallback assets from VNDB and Steam CDN
            fallbacks = app.steamgriddb_client.get_fallback_assets(
                app_id=app_id,
                game_name=game_name,
                asset_type=curr_type,
                vndb_meta=game_data.get("vndb"),
                cover_manager=app.cover_manager,
                nsfw=is_nsfw,
            )
            found_assets.extend(fallbacks)

            thumb_size = _thumb_size(curr_type)

            def _load_preview(item):
                """Static preview from the small thumbnail only (never the full animated asset)."""
                if _replaced():
                    return None
                is_item_anim = bool(item.get("is_animated") or item.get("types") == "animated")
                t_url = item.get("thumb") or item.get("url")
                try:
                    if is_video(t_url):
                        # The picture itself may be large. It is loaded when the card gets the focus.
                        pil_raw = app.cover_manager.generate_fallback_image(game_name, thumb_size)
                    else:
                        raw_bytes = app.steamgriddb_client.download_image_bytes(t_url, timeout=7)
                        if not raw_bytes:
                            return None
                        pil_raw = open_picture(raw_bytes)
                    is_item_anim = is_item_anim or getattr(pil_raw, "is_animated", False)
                    mode = "RGBA" if curr_type == "logo" else "RGB"
                    pil_resized = pil_raw.convert(mode).resize(thumb_size, Image.Resampling.BICUBIC)
                    f_ctk = ctk.CTkImage(light_image=pil_resized, dark_image=pil_resized, size=thumb_size)
                    item["is_animated"] = is_item_anim
                    return (item, [f_ctk], [1000])
                except Exception as ex:
                    logger.warning(f"Error loading thumb from {t_url}: {ex}")
                    return None

            with ThreadPoolExecutor(max_workers=DOWNLOAD_POOL_SIZE) as pool:
                loaded = list(pool.map(_load_preview, found_assets[:36]))
            rendered_cards = [entry for entry in loaded if entry is not None]
            if not _replaced() and rendered_cards and not problem:
                tab_cache[cache_key] = rendered_cards
            return rendered_cards, problem

        def _worker():
            rendered_cards, problem = tab_cache.get(cache_key), None
            if rendered_cards is None:
                rendered_cards, problem = _collect()

            def _populate():
                if _replaced():
                    return
                if not rendered_cards:
                    if not app.steamgriddb_client.has_api_key():
                        no_key_frame = ctk.CTkFrame(scroll_grid, fg_color="transparent")
                        no_key_frame.pack(pady=40)
                        ctk.CTkLabel(
                            no_key_frame,
                            text="No artwork found for this category.\nTip: Add a free SteamGridDB API key in Settings to unlock thousands of community assets!",
                            font=ctk.CTkFont(size=MODAL_FONT),
                            text_color=COLOR_TEXT_MUTED,
                            justify="center",
                        ).pack(pady=(0, 10))
                        btn_open_settings = ctk.CTkButton(
                            no_key_frame,
                            text="Open settings",
                            height=MIN_TOUCH_TARGET,
                            font=ctk.CTkFont(size=15, weight="bold"),
                            fg_color=COLOR_PRIMARY_BLUE,
                            hover_color=COLOR_PRIMARY_HOVER,
                            command=lambda: (_close_modal(), app._open_settings()),
                        )
                        btn_open_settings.pack()
                        empty_state["btn"] = btn_open_settings
                    else:
                        ctk.CTkLabel(
                            scroll_grid,
                            text=problem.text if problem else "No artwork found on SteamGridDB for this category.",
                            font=ctk.CTkFont(size=MODAL_FONT),
                            text_color=COLOR_TEXT_MUTED,
                        ).pack(pady=40)
                    if problem:
                        lbl_modal_status.configure(text=problem.text, text_color="#fbbf24")
                    else:
                        lbl_modal_status.configure(text="No items found.", text_color=COLOR_TEXT_MUTED)
                    _apply_modal_focus_visuals()
                    return

                cols = _grid_columns(curr_type)
                grid_state["cols"] = cols
                for idx, (asset_data, frames, durations) in enumerate(rendered_cards):
                    for f in frames:
                        loaded_thumb_images.append(f)
                    row = idx // cols
                    col = idx % cols

                    card = ctk.CTkFrame(
                        scroll_grid,
                        fg_color="#121212",
                        border_width=1,
                        border_color=COLOR_SURFACE_BORDER,
                        corner_radius=8,
                    )
                    card.grid(row=row, column=col, padx=8, pady=8, sticky="nsew")

                    lbl_img = ctk.CTkLabel(card, text="", image=frames[0])
                    lbl_img.pack(padx=8, pady=(8, 4))

                    badge = " ✨ ANIMATED" if asset_data.get("is_animated") else ""
                    source_text = f"{asset_data.get('source', 'Community')} • {asset_data.get('author', 'Artist')}{badge}"
                    text_color = "#c084fc" if asset_data.get("is_animated") else "#71717a"
                    ctk.CTkLabel(card, text=source_text, font=ctk.CTkFont(size=MODAL_FONT - 1), text_color=text_color).pack(
                        padx=6, pady=(0, 4)
                    )

                    btn_pick = ctk.CTkButton(
                        card,
                        text="Apply This Art",
                        font=ctk.CTkFont(size=MODAL_FONT, weight="bold"),
                        height=MIN_TOUCH_TARGET,
                        fg_color=COLOR_PRIMARY_BLUE,
                        hover_color=COLOR_PRIMARY_HOVER,
                        command=lambda u=asset_data["url"], t=curr_type: _apply_selected_asset(u, t),
                    )
                    btn_pick.pack(fill="x", padx=8, pady=(0, 8))

                    modal_card_widgets.append(
                        {
                            "card": card,
                            "btn": btn_pick,
                            "url": asset_data["url"],
                            "label": lbl_img,
                            "static": frames[0],
                            "animated": bool(asset_data.get("is_animated")),
                            "size": _thumb_size(curr_type),
                            "mode": "RGBA" if curr_type == "logo" else "RGB",
                        }
                    )

                modal_focus_state["card_idx"] = max(0, min(modal_focus_state["card_idx"], len(modal_card_widgets) - 1))
                if problem:
                    lbl_modal_status.configure(
                        text=f"{problem.text} These are from Steam and VNDB.", text_color="#fbbf24"
                    )
                    _apply_modal_focus_visuals()
                    return
                lbl_modal_status.configure(
                    text=f"Found {len(rendered_cards)} artwork choices. Click 'Apply This Art' or press (A) to select.",
                    text_color=COLOR_STATUS_GREEN,
                )
                _apply_modal_focus_visuals()

            app.run_on_main_thread(_populate)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_category_changed(val):
        _fetch_and_render_assets()

    def _set_tab(val):
        seg_type.set(val)
        _fetch_and_render_assets()

    def _first_fetch():
        if fetch_generation["n"] == 0:  # else a tab or a toggle was quicker
            _fetch_and_render_assets()

    # Once the window is drawn.
    first_fetch = modal.after(10, _first_fetch)

    modal._controller_handler = _handle_modal_controller
    modal._close_modal = _close_modal
    modal._set_tab = _set_tab
    modal._apply_selected_asset = _apply_selected_asset
    modal._fetch_and_render_assets = _fetch_and_render_assets
    modal._on_local_file_upload = _on_local_file_upload
    modal._apply_local_file = _apply_local_file
    modal._card_widgets = modal_card_widgets
    modal._animation_timers = active_animation_timers
    modal._fetch_generation = fetch_generation
    modal._focus_state = modal_focus_state
    modal._grid_state = grid_state
    modal._empty_state = empty_state
    modal._body = body
    modal._btn_local_file = btn_local_file
    modal._btn_close = btn_close
    modal._lbl_status = lbl_modal_status

    return modal
