"""Small error window for the installed launcher.

The launcher runs this file directly (``python -I launch_notice.py MESSAGE
[LOG]``) when VNPM cannot start, for example when its Python environment
needs a repair and the device is offline. In Game Mode there is no terminal,
so without a window the failure would only be in the log. Standard library
only: the VNPM packages may be the thing that is missing.

Exit status 0 means the window was shown and closed; anything else means no
window could be shown and the launcher should try another way.
"""

from __future__ import annotations

import sys
from typing import List, Optional


def build_text(message: str, log_path: Optional[str] = None) -> str:
    text = message.strip() or "VNPM could not start."
    if log_path and log_path not in text:
        text += f"\n\nDetails are in {log_path}"
    return text


def show(text: str) -> int:
    try:
        import tkinter as tk
    except Exception:
        return 2
    try:
        root = tk.Tk(className="VNPatchManager")
    except Exception:
        return 3
    root.title("VN Patch Manager")
    root.configure(bg="#141a24", padx=28, pady=24)
    label = tk.Label(
        root,
        text=text,
        justify="left",
        wraplength=560,
        bg="#141a24",
        fg="#e2e8f0",
        font=("TkDefaultFont", 14),
    )
    label.pack(anchor="w")
    button = tk.Button(root, text="Close", command=root.destroy, font=("TkDefaultFont", 14), padx=24, pady=8)
    button.pack(anchor="e", pady=(20, 0))
    # A pad in Game Mode sends Return/Escape/space through Steam Input.
    for key in ("<Return>", "<KP_Enter>", "<Escape>", "<space>"):
        root.bind(key, lambda _event: root.destroy())
    button.focus_set()
    root.lift()
    root.attributes("-topmost", True)
    root.mainloop()
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    message = args[0] if args else ""
    log_path = args[1] if len(args) > 1 else None
    text = build_text(message, log_path)
    print(text, file=sys.stderr)
    return show(text)


if __name__ == "__main__":
    sys.exit(main())
