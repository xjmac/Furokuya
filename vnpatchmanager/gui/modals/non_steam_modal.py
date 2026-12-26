"""
Modal dialog for registering non-Steam visual novels into Steam with VNDB artwork.
"""

import logging
from pathlib import Path
from typing import Any, Optional
import customtkinter as ctk

from ...controller_manager import (
    ACTION_UP,
    ACTION_DOWN,
    ACTION_LEFT,
    ACTION_RIGHT,
    ACTION_SELECT,
    ACTION_BACK,
    ACTION_QUICK_ACTION,
    ACTION_SCROLL_UP,
    ACTION_SCROLL_DOWN,
)
from ...shortcuts_vdf import ShortcutRef
from ...steamos_helper import SteamOSHelper
from ..constants import COLOR_SURFACE_DARK, COLOR_SURFACE_BORDER, COLOR_TEXT_WHITE
from .. import closing, dialogs, jobs
from ..outcomes import tell
from ..scroll_focus import FittedScrollFrame, scroll_into_view
from ..steam_gate import finish_steam_change, gate_steam_write, queued_message, write_in_order
from ..theme import (
    COLOR_BORDER_FOCUSED,
    COLOR_ELEVATION_2,
    COLOR_ELEVATION_3,
    COLOR_ERROR,
    COLOR_PRIMARY,
    COLOR_SUCCESS,
    COLOR_TEXT_MUTED,
    COLOR_TEXT_PRIMARY,
    MIN_TOUCH_TARGET,
    PRIMARY_BUTTON,
    focus_color,
)
from ..touch import open_keyboard_on_tap

logger = logging.getLogger(__name__)

# Smallest text in the modals (readable at arm's length on a 7-inch screen).
MODAL_FONT = 14

EXECUTABLE_PATTERNS = ("*.exe", "*.sh", "*.bin", "*.x86_64")


def show_add_non_steam_modal(app: Any):
    """Opens a modal dialog to select and register a non-Steam visual novel into Steam."""
    # An in-window overlay (not a separate window): the pad, touch and mouse all
    # work on it, and nothing behind it can be reached while it is open.
    # ``modal`` is the full-window scrim (what callers hold); ``body`` is the card.
    modal, body = dialogs.open_panel(app, width=640, height=600, fg_color=COLOR_SURFACE_DARK)
    modal.update_idletasks()

    ctk.CTkLabel(
        body,
        text="➕ Register Non-Steam Visual Novel",
        font=ctk.CTkFont(size=18, weight="bold"),
        text_color=COLOR_TEXT_WHITE,
    ).pack(pady=(16, 6), padx=20, anchor="w")

    # The buttons are packed first: they stay in sight, and the rest scrolls when the window is low.
    btn_actions_frame = ctk.CTkFrame(body, fg_color="transparent")
    btn_actions_frame.pack(side="bottom", fill="x", padx=20, pady=(0, 16))
    fields = FittedScrollFrame(body)
    fields.pack(fill="both", expand=True, padx=2)

    intro = ctk.CTkLabel(
        fields,
        text="Select a game folder or executable from DLsite, JAST, MangaGamer, or your SD card.\nVNPM will match it with VNDB, create a Steam shortcut, and deploy 5-slot grid artwork.",
        font=ctk.CTkFont(size=MODAL_FONT),
        text_color=COLOR_TEXT_MUTED,
        justify="left",
        wraplength=580,
    )
    intro.pack(pady=(0, 10), padx=20, anchor="w")
    dialogs.wrap_to_parent(intro, padding=40)

    # 1. Path Entry & Browse
    path_label = ctk.CTkLabel(
        fields, text="Game Path (Folder or Executable):", font=ctk.CTkFont(size=MODAL_FONT, weight="bold"), text_color=COLOR_TEXT_WHITE
    )
    path_label.pack(anchor="w", padx=20, pady=(0, 2))

    path_frame = ctk.CTkFrame(
        fields, fg_color=COLOR_ELEVATION_2, border_width=1, border_color=COLOR_SURFACE_BORDER, corner_radius=8
    )
    path_frame.pack(fill="x", padx=20, pady=(0, 10))
    path_frame.grid_columnconfigure(0, weight=1)

    entry_path = ctk.CTkEntry(
        path_frame,
        placeholder_text="Select game directory or executable...",
        fg_color="transparent",
        border_width=0,
        text_color=COLOR_TEXT_WHITE,
        height=MIN_TOUCH_TARGET,
        font=ctk.CTkFont(size=MODAL_FONT),
    )
    entry_path.grid(row=0, column=0, padx=8, pady=6, sticky="ew")

    # 2. Editable Title Entry
    title_label = ctk.CTkLabel(
        fields, text="Game Title (Editable / Live Match):", font=ctk.CTkFont(size=MODAL_FONT, weight="bold"), text_color=COLOR_TEXT_WHITE
    )
    title_label.pack(anchor="w", padx=20, pady=(0, 2))

    title_frame = ctk.CTkFrame(
        fields, fg_color=COLOR_ELEVATION_2, border_width=1, border_color=COLOR_SURFACE_BORDER, corner_radius=8
    )
    title_frame.pack(fill="x", padx=20, pady=(0, 10))
    title_frame.grid_columnconfigure(0, weight=1)

    entry_title = ctk.CTkEntry(
        title_frame,
        placeholder_text="Type or edit visual novel title...",
        fg_color="transparent",
        border_width=0,
        text_color=COLOR_TEXT_WHITE,
        height=MIN_TOUCH_TARGET,
        font=ctk.CTkFont(size=MODAL_FONT),
    )
    entry_title.grid(row=0, column=0, padx=8, pady=6, sticky="ew")

    # 3. Match Info Card
    preview_card = ctk.CTkFrame(
        fields, fg_color=COLOR_ELEVATION_2, border_width=1, border_color=COLOR_SURFACE_BORDER, corner_radius=8
    )
    preview_card.pack(fill="both", expand=True, padx=20, pady=(0, 12))
    preview_card.grid_columnconfigure(0, weight=1)

    lbl_matched_meta = ctk.CTkLabel(
        preview_card,
        text="VNDB Database: Waiting for game selection...",
        font=ctk.CTkFont(size=MODAL_FONT),
        text_color=COLOR_TEXT_MUTED,
        justify="left",
        wraplength=560,
    )
    lbl_matched_meta.pack(anchor="w", padx=12, pady=12)
    dialogs.wrap_to_parent(lbl_matched_meta, padding=24)
    lbl_matched_meta.bind("<Configure>", fields.stretch, add="+")

    matched_state = {"vndb_id": None}

    def _update_match_for_title(title_text):
        if not title_text.strip():
            lbl_matched_meta.configure(text="VNDB Database: (No title entered)", text_color=COLOR_TEXT_MUTED)
            matched_state["vndb_id"] = None
            return
        meta = app.non_steam_manager.match_vn_metadata(title_text)
        matched_state["vndb_id"] = meta["vndb_id"]
        if meta.get("vndb_id"):
            rating_str = f"★ {meta['rating']:.1f}" if meta.get("rating") else "No rating"
            lbl_matched_meta.configure(
                text=f"✅ Matched: {meta['title']}\nVNDB ID: {meta['vndb_id']} ({rating_str})\nArtwork & metadata will be configured automatically.",
                text_color=COLOR_SUCCESS,
            )
        else:
            lbl_matched_meta.configure(
                text=f"ℹ️ Custom Title: {meta['title']}\nVNDB: Not found in database (will use default artwork).",
                text_color=COLOR_TEXT_MUTED,
            )

    def _on_title_typed(*args):
        _update_match_for_title(entry_title.get())

    entry_title.bind("<KeyRelease>", _on_title_typed)

    def _on_browse():
        # One pad-driven picker for a folder or its executable. Cancelling it
        # (or its optional system picker) never opens a second dialog.
        dialogs.pick_path(
            app,
            _on_picked,
            title="Choose the game folder or its executable",
            mode=dialogs.PICK_FOLDER_OR_FILE,
            patterns=EXECUTABLE_PATTERNS,
            host=modal,
        )

    def _on_picked(chosen):
        if chosen and modal.winfo_exists():
            p = Path(chosen)
            entry_path.delete(0, "end")
            entry_path.insert(0, str(p))
            folder_name = p.name if p.is_dir() else p.parent.name
            meta = app.non_steam_manager.match_vn_metadata(folder_name, p.name)
            entry_title.delete(0, "end")
            entry_title.insert(0, meta["title"])
            _update_match_for_title(meta["title"])

    btn_browse = ctk.CTkButton(
        path_frame,
        text="📂 Browse",
        width=110,
        height=MIN_TOUCH_TARGET,
        font=ctk.CTkFont(size=MODAL_FONT),
        fg_color=COLOR_SURFACE_BORDER,
        hover_color=COLOR_ELEVATION_3,
        command=_on_browse,
    )
    btn_browse.grid(row=0, column=1, padx=6, pady=6)

    def _on_executable_chosen(chosen):
        if not modal.winfo_exists():
            return
        if not chosen:
            lbl_matched_meta.configure(
                text="Nothing was added: several files could start this game, and none was chosen.",
                text_color=COLOR_ERROR,
            )
            return
        entry_path.delete(0, "end")
        entry_path.insert(0, str(chosen))
        _on_register()

    def _on_register():
        _try_to_register()
        if modal.winfo_exists():
            # What it says is at the end, which is out of sight in a low window.
            modal.update_idletasks()
            fields.stretch()
            scroll_into_view(fields, lbl_matched_meta)

    def _try_to_register():
        path_str = entry_path.get().strip()
        title_str = entry_title.get().strip()
        if not path_str or not title_str:
            lbl_matched_meta.configure(text="❌ Error: Please provide both a game path and title.", text_color=COLOR_ERROR)
            return

        game_path = Path(path_str)
        if not game_path.exists():
            lbl_matched_meta.configure(text=f"❌ Error: Path does not exist:\n{path_str}", text_color=COLOR_ERROR)
            return

        # Said now: in the queue the game would only be dropped later.
        try:
            executable = app.non_steam_manager.find_game_executable(game_path)
        except OSError as exc:
            lbl_matched_meta.configure(text=f"❌ Error: VNPM cannot read {path_str}: {exc.strerror}", text_color=COLOR_ERROR)
            return
        if executable is None:
            lbl_matched_meta.configure(
                text=f"❌ Error: VNPM found nothing that starts a game in:\n{path_str}\n"
                "Choose the game's own folder or its executable (.exe or .sh).",
                text_color=COLOR_ERROR,
            )
            return

        if jobs.busy(app) or jobs.closing(app) or getattr(app, "_rescan_pending", False):
            lbl_matched_meta.configure(
                text="Another change is still running. Try again when it has finished.", text_color=COLOR_ERROR
            )
            return

        # The path goes into the queue too, so the answer holds when the game is added later.
        equals = app.non_steam_manager.equal_executables(game_path)
        if equals:
            lbl_matched_meta.configure(
                text="Several files could start this game. Choose the right one.", text_color=COLOR_TEXT_PRIMARY
            )
            dialogs.pick_path(
                app,
                _on_executable_chosen,
                title="Which file starts the game?",
                mode=dialogs.PICK_FILE,
                patterns=EXECUTABLE_PATTERNS,
                initial=equals[0].parent,
                host=modal,
            )
            return

        # A different shortcut with the same name is never replaced without asking.
        try:
            conflicts = app.non_steam_manager.find_same_name_shortcuts(game_path, title_str)
        except Exception as exc:
            logger.warning("Could not check for same-name shortcuts: %s", exc)
            conflicts = []
        if not conflicts:
            _register(game_path, title_str)
            return

        def _replace_answer(replace: bool) -> None:
            if not modal.winfo_exists():
                return
            if not replace:
                lbl_matched_meta.configure(
                    text=f"Nothing changed: a different shortcut is already named '{title_str}'.",
                    text_color=COLOR_ERROR,
                )
                return
            _register(game_path, title_str, replaces=shown["ref"])

        # Only the one that would be replaced; the others stay.
        shown = conflicts[0]
        others = "\nOther shortcuts with this name stay as they are." if len(conflicts) > 1 else ""
        dialogs.confirm(
            app,
            "Replace existing shortcut?",
            f"Steam already has a shortcut named '{shown['AppName']}' that starts:\n"
            f"  • {shown['Exe'] or '(no executable)'}\n\n"
            f"Replace: it now starts this game; its launch options, play time, art and Proton prefix are kept.\n"
            f"Keep it: nothing is changed (you can pick another title).{others}",
            _replace_answer,
            yes_text="Replace",
            no_text="Keep it",
            danger=True,
            host=modal,
        )

    def _register(game_path: Path, title_str: str, *, replaces: Optional[ShortcutRef] = None) -> None:
        change = {
            "kind": "add_shortcut",
            "game_path": str(game_path),
            "app_name": title_str,
            "replace_same_name": replaces is not None,
            "replace_exe": replaces.exe if replaces is not None else None,
            "replace_appid_32": replaces.appid_32 if replaces is not None else None,
        }

        def _worker():
            success, msg = False, ""

            def _add() -> bool:
                nonlocal success, msg
                # A yes counts only for the shortcut the question named.
                success, msg, _ = app.non_steam_manager.register_non_steam_game(
                    game_path=game_path, app_name=title_str,
                    replace_same_name=replaces is not None, replace_target=replaces,
                )
                return success

            try:
                write_in_order(app, change, _add)
            except Exception as e:
                logger.error(f"Error registering non-steam game: {e}", exc_info=True)
                success, msg = False, str(e)
            app.run_on_main_thread(lambda: _show_added(success, msg))

        def _show_added(success: bool, msg: str) -> None:
            """The user may have closed this window meanwhile."""
            try:
                if success:
                    tell(app, lbl_matched_meta, "Add to Steam", msg, worked=True)
                    _close_add_modal()
                    # Game actions wait for the rescan that shows the new shortcut.
                    jobs.expect_rescan(app, (f"✅ {msg}", COLOR_SUCCESS))
                    app.refresh_data()
                else:
                    closing.keep_open(app)
                    tell(app, lbl_matched_meta, "Add to Steam", f"Registration Failed: {msg}", worked=False)
            finally:
                finish_steam_change(app)

        def _start():
            if not modal.winfo_exists():
                # Closed while VNPM waited for Steam to exit: nothing is added.
                return
            if jobs.busy(app) or getattr(app, "_rescan_pending", False):
                lbl_matched_meta.configure(
                    text="Another change is still running. Try again when it has finished.", text_color=COLOR_ERROR
                )
                return
            lbl_matched_meta.configure(text="Registering shortcut and deploying artwork...", text_color=COLOR_TEXT_PRIMARY)
            modal.update_idletasks()
            # Through the app's mutation guard: one Steam write at a time, a second click is ignored.
            app._job_text = f"Adding '{title_str}' to Steam…"
            app._start_mutation(_worker)

        def _queued(entry):
            if modal.winfo_exists():
                _close_add_modal()
            app.lbl_status.configure(text=queued_message(entry), text_color=COLOR_SUCCESS)

        gate_steam_write(
            app,
            change,
            _start,
            action="Adding this shortcut",
            on_queued=_queued,
            on_cancel=_not_added,
            host=modal,
        )

    def _not_added():
        if modal.winfo_exists():
            lbl_matched_meta.configure(text="Steam is running, so the shortcut was not added.", text_color=COLOR_ERROR)

    # 4. Action Buttons (their frame is made above)

    btn_create = ctk.CTkButton(
        btn_actions_frame,
        text="✨ Add to Steam",
        font=ctk.CTkFont(size=15, weight="bold"),
        height=MIN_TOUCH_TARGET,
        **PRIMARY_BUTTON,
        command=_on_register,
    )
    btn_create.pack(side="left", fill="x", expand=True, padx=(0, 6))

    btn_cancel = ctk.CTkButton(
        btn_actions_frame,
        text="Cancel",
        font=ctk.CTkFont(size=15, weight="bold"),
        height=MIN_TOUCH_TARGET,
        fg_color=COLOR_SURFACE_BORDER,
        hover_color=COLOR_ELEVATION_3,
        command=lambda: _close_add_modal(),
    )
    btn_cancel.pack(side="right", fill="x", expand=True, padx=(6, 0))

    # Modal Controller Navigation
    # Focus order: path field, Browse, title field, Add to Steam, Cancel.
    # The keyboard opens when A is pressed on a field, not while passing it.
    FOCUS_PATH, FOCUS_BROWSE, FOCUS_TITLE, FOCUS_CREATE, FOCUS_CANCEL = range(5)
    add_focus_state = {"index": FOCUS_BROWSE}

    def _apply_add_modal_focus():
        if not modal.winfo_exists():
            return
        idx = add_focus_state["index"]
        path_frame.configure(
            border_color=COLOR_BORDER_FOCUSED if idx == FOCUS_PATH else COLOR_SURFACE_BORDER,
            border_width=2 if idx == FOCUS_PATH else 1,
        )
        btn_browse.configure(
            border_color=COLOR_BORDER_FOCUSED if idx == FOCUS_BROWSE else COLOR_SURFACE_BORDER,
            border_width=2 if idx == FOCUS_BROWSE else 0,
        )
        title_frame.configure(
            border_color=COLOR_BORDER_FOCUSED if idx == FOCUS_TITLE else COLOR_SURFACE_BORDER,
            border_width=2 if idx == FOCUS_TITLE else 1,
        )
        btn_create.configure(
            border_color=focus_color(btn_create) if idx == FOCUS_CREATE else COLOR_PRIMARY,
            border_width=2 if idx == FOCUS_CREATE else 0,
        )
        btn_cancel.configure(
            border_color=COLOR_BORDER_FOCUSED if idx == FOCUS_CANCEL else COLOR_SURFACE_BORDER,
            border_width=2 if idx == FOCUS_CANCEL else 0,
        )

        # The two buttons are always in sight; with them comes the message about the last press.
        scroll_into_view(fields, {FOCUS_PATH: path_frame, FOCUS_BROWSE: path_frame, FOCUS_TITLE: title_frame}.get(idx, preview_card))

        if idx == FOCUS_PATH:
            entry_path.focus_set()
        elif idx == FOCUS_TITLE:
            entry_title.focus_set()
        else:
            body.focus_set()
        if idx not in (FOCUS_PATH, FOCUS_TITLE):
            # Only a keyboard VNPM opened is closed.
            SteamOSHelper.hide_onscreen_keyboard()

    def _move_add_focus(index: int):
        if index != add_focus_state["index"]:
            SteamOSHelper.hide_onscreen_keyboard()
        add_focus_state["index"] = index
        _apply_add_modal_focus()

    # Enter on the keyboard acts on the pad focus, so that goes along with the tap.
    open_keyboard_on_tap(entry_path, lambda: _move_add_focus(FOCUS_PATH))
    open_keyboard_on_tap(entry_title, lambda: _move_add_focus(FOCUS_TITLE))

    def _handle_add_modal_controller(action: str):
        curr_i = add_focus_state["index"]
        if action == ACTION_BACK:
            _close_add_modal()
            return

        if action == ACTION_UP:
            _move_add_focus(max(0, curr_i - 1))
        elif action == ACTION_DOWN:
            _move_add_focus(min(FOCUS_CANCEL, curr_i + 1))
        elif action == ACTION_LEFT:
            if curr_i == FOCUS_BROWSE:
                _move_add_focus(FOCUS_PATH)
            elif curr_i == FOCUS_CANCEL:
                _move_add_focus(FOCUS_CREATE)
        elif action == ACTION_RIGHT:
            if curr_i == FOCUS_PATH:
                _move_add_focus(FOCUS_BROWSE)
            elif curr_i == FOCUS_CREATE:
                _move_add_focus(FOCUS_CANCEL)
        elif action in (ACTION_SCROLL_UP, ACTION_SCROLL_DOWN):
            fields.scroll(-3 if action == ACTION_SCROLL_UP else 3)
        elif action in (ACTION_SELECT, ACTION_QUICK_ACTION):
            if curr_i == FOCUS_PATH:
                entry_path.focus_set()
                SteamOSHelper.show_onscreen_keyboard()
            elif curr_i == FOCUS_BROWSE:
                _on_browse()
            elif curr_i == FOCUS_TITLE:
                entry_title.focus_set()
                SteamOSHelper.show_onscreen_keyboard()
            elif curr_i == FOCUS_CREATE:
                _on_register()
            elif curr_i == FOCUS_CANCEL:
                _close_add_modal()

    app.push_modal_controller_handler(_handle_add_modal_controller)

    # Keys reach the app's own key bindings, which go through its controller
    # stack, so a dialog open over this modal (picker, replace confirm) gets
    # them first. No separate window means no separate bindings are needed.

    def _close_add_modal():
        """Safe to call again: a job that ends later also closes the window."""
        if not modal.winfo_exists():
            return
        app.pop_modal_controller_handler(_handle_add_modal_controller)
        SteamOSHelper.hide_onscreen_keyboard()
        dialogs.close_panel(app, modal)
        app._apply_focus_visuals()

    _apply_add_modal_focus()

    modal._entry_path = entry_path
    modal._entry_title = entry_title
    modal._lbl_matched_meta = lbl_matched_meta
    modal._update_match_for_title = _update_match_for_title
    modal._btn_browse = btn_browse
    modal._btn_create = btn_create
    modal._btn_cancel = btn_cancel
    modal._on_browse = _on_browse
    modal._on_register = _on_register
    modal._close_add_modal = _close_add_modal
    modal._controller_handler = _handle_add_modal_controller
    modal._focus_state = add_focus_state
    modal._focus_names = {
        "path": FOCUS_PATH, "browse": FOCUS_BROWSE, "title": FOCUS_TITLE,
        "create": FOCUS_CREATE, "cancel": FOCUS_CANCEL,
    }
    modal._path_frame = path_frame

    return modal
