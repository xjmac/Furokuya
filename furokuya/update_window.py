"""Stands in for Furokuya's window while an update is put in place, then starts Furokuya again.

``updater.py`` replaces its own program with a copy of this file (``python -I update_window.py ORDER``),
so it is still the program that Steam started, and the installer is still its child. Standard library
only: Furokuya and its packages are what is being replaced.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from typing import Any, Callable, Dict, Optional, Sequence

_POLL_MS = 150


def ended(pid: int) -> Optional[int]:
    """The exit code of the installer, or None while it runs."""
    try:
        done, status = os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        return 1
    return os.waitstatus_to_exitcode(status) if done else None


def show_until(
    finished: Callable[[], bool], version: str, geometry: str, picture: str = "", bar_at: Sequence[int] = ()
) -> None:
    """Without a display this does nothing. ``picture`` has the words on it already, and ``bar_at`` is the bar's left, top and width."""
    try:
        import tkinter as tk
        from tkinter import ttk

        root = tk.Tk(className="Furokuya")
    except Exception as exc:
        print(f"No window for the update: {exc}", file=sys.stderr)
        return
    ground, ink, soft, line = "#241A2E", "#F6EFFA", "#D3C5DE", "#FFA9C9"  # as in gui/theme.py
    root.title("Furokuya")
    root.configure(bg=ground)
    root.geometry(geometry)
    root.protocol("WM_DELETE_WINDOW", root.withdraw)  # the update goes on
    shown = None
    if picture and len(bar_at) == 3:
        try:
            shown = tk.PhotoImage(master=root, file=picture)
        except tk.TclError as exc:
            print(f"No picture for the update: {exc}", file=sys.stderr)
    middle = tk.Frame(root, bg=ground)
    if shown is not None:
        tk.Label(root, image=shown, bg=ground, borderwidth=0).place(x=0, y=0)
    else:
        middle.place(relx=0.5, rely=0.5, anchor="center")
        tk.Label(middle, text=f"Updating to Furokuya {version}", bg=ground, fg=ink, font=("TkDefaultFont", 24, "bold")).pack()
        tk.Label(
            middle, text="This takes a moment. Furokuya opens again by itself.", bg=ground, fg=soft, font=("TkDefaultFont", 15)
        ).pack(pady=(10, 28))
    style = ttk.Style(root)
    style.theme_use("clam")
    track = "#3A2C48"
    style.configure(
        "Update.Horizontal.TProgressbar", background=line, lightcolor=line, darkcolor=line,
        troughcolor=track, bordercolor=track, borderwidth=0, thickness=6,
    )
    bar = ttk.Progressbar(
        root if shown is not None else middle, style="Update.Horizontal.TProgressbar", mode="indeterminate",
        length=bar_at[2] if shown is not None else 420,
    )
    if shown is not None:
        bar.place(x=bar_at[0], y=bar_at[1])
    else:
        bar.pack()
    bar.start(12)

    def look() -> None:
        if finished():
            root.destroy()
        else:
            root.after(_POLL_MS, look)

    look()
    root.mainloop()


def main(order: Dict[str, Any]) -> None:
    code: Optional[int] = None

    def finished() -> bool:
        nonlocal code
        if code is None:
            code = ended(order["pid"])
        return code is not None

    if order["start"]:
        try:
            show_until(finished, order["version"], order["geometry"], order.get("picture", ""), order.get("bar", ()))
        except Exception as exc:  # whatever happens to the window, Furokuya has to start again
            print(f"The window for the update failed: {exc}", file=sys.stderr)
    if code is None:
        try:
            code = os.waitstatus_to_exitcode(os.waitpid(order["pid"], 0)[1])
        except ChildProcessError:
            code = 1
    try:
        with open(order["result"], "w", encoding="utf-8") as result:
            json.dump({"version": order["version"], "code": code}, result)
    except OSError as exc:
        print(f"The result of the update could not be saved: {exc}", file=sys.stderr)
    shutil.rmtree(order["folder"], ignore_errors=True)
    if order["start"]:
        os.execv(order["start"][0], order["start"])


if __name__ == "__main__":
    main(json.loads(sys.argv[1]))
