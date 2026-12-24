"""The approval window. Runs as its own program: reads what to show from stdin and prints yes after a click."""
import json
import sys
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import ttk


def create(ask, approved):
    root = tk.Tk()
    root.title(f"YouTube: {ask['action'].lower()}?")
    root.geometry(f"{root.winfo_fpixels('6.5i'):.0f}x{root.winfo_fpixels('7i'):.0f}")
    root.attributes("-topmost", True)
    frame = ttk.Frame(root, padding=20)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text=f"{ask['action']}?", font=("Segoe UI", 18, "bold")).pack(anchor="w")
    ttk.Label(frame, text=f"Channel: {ask['channel']}", font=("Segoe UI", 11)).pack(anchor="w", pady=(2, 12))

    buttons = ttk.Frame(frame)
    buttons.pack(side="bottom", fill="x", pady=(14, 0))

    def yes():
        approved()
        root.destroy()

    root.yes = ttk.Button(buttons, text=ask["action"], command=yes)
    root.yes.pack(side="right")
    no = ttk.Button(buttons, text="Cancel", command=root.destroy)
    no.pack(side="right", padx=8)
    no.focus_force()
    if ask["file"]:
        ttk.Button(buttons, text="Play video", command=lambda: webbrowser.open(Path(ask["file"]).as_uri())).pack(side="left")

    text = tk.Text(frame, wrap="word", font=("Segoe UI", 10), relief="flat", padx=12, pady=10)
    bar = ttk.Scrollbar(frame, command=text.yview)
    text.configure(yscrollcommand=bar.set)
    bar.pack(side="right", fill="y")
    text.pack(fill="both", expand=True)
    text.tag_configure("name", font=("Segoe UI", 10, "bold"), spacing1=6)
    for name, value in ask["fields"].items():
        value = str({True: "yes", False: "no", "": "empty"}.get(value, value))
        text.insert("end", name[0].upper() + name[1:].replace("_", " ") + ":", "name")
        text.insert("end", (" " if len(value) < 60 and "\n" not in value else "\n") + value + "\n")
    text.configure(state="disabled")
    return root


if __name__ == "__main__":
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # sharp text on high-resolution screens
    create(json.loads(sys.stdin.buffer.read()), lambda: print("yes", flush=True)).mainloop()
