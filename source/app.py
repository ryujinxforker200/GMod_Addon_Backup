"""GMod Addon Backup: the window, and the starting point of the program."""
import ctypes
import logging
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import gmod_backup as core


class QueueHandler(logging.Handler):
    """Hands log lines to the window, which may only be touched by its own thread."""

    def __init__(self, lines):
        super().__init__()
        self.lines = lines

    def emit(self, record):
        self.lines.put(record.getMessage())


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(core.APP)
        self.iconbitmap(default=Path(__file__).with_name("icon.ico"))
        self.minsize(760, 560)
        self.lines = queue.Queue()
        self.results = queue.Queue()
        self.busy = False
        self.buttons = []
        self.state_seen = None

        intro = "Keeps your Workshop addons when they're deleted or hidden on Steam."
        ttk.Label(self, text=intro).pack(anchor="w", padx=12, pady=(12, 0))
        self.build_addons()
        self.build_folder()

        box = ttk.LabelFrame(self, text="Activity")
        box.pack(fill="x", padx=12, pady=6)
        self.activity = tk.Text(box, height=8, wrap="word", state="disabled", relief="flat",
                                font="TkDefaultFont")
        bar = ttk.Scrollbar(box, command=self.activity.yview)
        self.activity.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.activity.pack(fill="both", expand=True, padx=6, pady=6)

        bottom = ttk.Frame(self)
        bottom.pack(fill="x", padx=12, pady=(6, 12))
        self.service_text = ttk.Label(bottom)
        self.service_text.pack(side="left")
        self.service_button = ttk.Button(bottom, command=self.toggle_service)
        self.service_button.pack(side="right")
        self.progress = ttk.Progressbar(bottom, mode="indeterminate", length=140)

        self.protocol("WM_DELETE_WINDOW", self.close)
        self.refresh_folder()
        self.watch()
        self.tick()
        self.lines.put(f"{core.APP} {core.VERSION}")
        if self.read(core.STATE).get("removed") is None:
            self.lines.put("Click Scan to look for addons that were removed from Steam.")

    # ------------------------------------------------------------ layout

    def button(self, parent, text, command):
        b = ttk.Button(parent, text=text, command=command)
        self.buttons.append(b)
        return b

    def build_addons(self):
        page = ttk.LabelFrame(self, text="Addons removed from Steam", padding=10)
        page.pack(fill="both", expand=True, padx=12, pady=(12, 6))
        row = ttk.Frame(page)
        row.pack(side="bottom", fill="x", pady=(10, 0))
        self.button(row, "Scan", lambda: self.work(lambda: core.run("scan"))).pack(side="left")
        self.button(row, "Put back in game", self.put_back).pack(side="left", padx=6)
        self.summary = ttk.Label(row)
        self.summary.pack(side="right")

        columns = (("title", "Addon", 300), ("size", "Size", 80), ("status", "On Steam", 130),
                   ("copy", "On this PC", 120),
                   ("saved", "Saved", 70))
        self.table = ttk.Treeview(page, columns=[c[0] for c in columns], show="headings",
                                  selectmode="browse", height=8)
        for key, label, width in columns:
            self.table.heading(key, text=label, anchor="w")
            self.table.column(key, width=width, stretch=key == "title")
        bar = ttk.Scrollbar(page, command=self.table.yview)
        self.table.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.table.pack(fill="both", expand=True)

    def build_folder(self):
        box = ttk.LabelFrame(self, text="Removed addons are saved to", padding=10)
        box.pack(fill="x", padx=12, pady=6)
        self.button(box, "Change...", self.change_folder).pack(side="right")
        ttk.Button(box, text="Open", command=self.open_folder).pack(side="right", padx=6)
        self.folder_text = ttk.Label(box)
        self.folder_text.pack(side="left", fill="x", expand=True)

    # ------------------------------------------------------------ backup folder

    def folder(self):
        return core.backup_folder(self.read(core.CONFIG))

    def refresh_folder(self):
        self.folder_text["text"] = self.folder()

    def open_folder(self):
        try:
            self.folder().mkdir(parents=True, exist_ok=True)
            os.startfile(self.folder())
        except OSError as e:
            self.lines.put(f"Could not open the folder: {e}")

    def change_folder(self):
        path = filedialog.askdirectory(parent=self, title="Choose where to save removed addons")
        if path:
            self.set_folder(os.path.normpath(path))

    def set_folder(self, path):
        def save():
            config = core.load_json(core.CONFIG, {})
            core.save_json(core.CONFIG, {**config, "backup_folder": path})

        if core.guarded(save) == 0:
            self.refresh_folder()
            self.work(lambda: core.run("scan"))  # fill the new folder right away

    # ------------------------------------------------------------ addons & service

    def read(self, path):
        try:
            return core.load_json(path, {})
        except (core.Problem, OSError) as e:
            self.lines.put(str(e))
            return {}

    def refresh_addons(self):
        state = self.read(core.STATE)
        saved = state.get("saved", {}).get(str(self.folder()), {})
        chosen = self.table.selection()
        self.table.delete(*self.table.get_children())
        removed = state.get("removed")
        for a in removed or []:
            self.table.insert("", "end", iid=a["id"], values=(
                a["title"], f"{a['size'] / 1e6:.1f} MB" if a["size"] else "-",
                a["status"].capitalize(), a["copy"],
                "Yes" if a["id"] in saved else "No"))
        self.table.selection_set([i for i in chosen if self.table.exists(i)])
        self.summary["text"] = ("Not scanned yet." if removed is None else
                                f"{len(removed)} removed addon{'' if len(removed) == 1 else 's'}")

    def watch(self):
        """Keep the window current while the background service works."""
        seen = core.STATE.stat().st_mtime_ns if core.STATE.exists() else 0
        if seen != self.state_seen:
            self.state_seen = seen
            self.refresh_addons()
        self.refresh_service()
        self.after(2000, self.watch)

    def put_back(self):
        chosen = self.table.selection()
        if not chosen:
            self.lines.put("Select an addon in the list first.")
            return
        self.work(lambda: core.put_back(core.load_json(core.CONFIG, {}), chosen[0]))

    def service_on(self):
        return core.installed_command() == subprocess.list2cmdline(core.service_command())

    def refresh_service(self):
        on = self.service_on()
        self.service_text["text"] = ("Protection is on. You can close this window."
                                     if on else "Protection is off. Turn it on to keep addons safe.")
        self.service_button["text"] = "Turn off" if on else "Turn on"

    def toggle_service(self):
        core.guarded(core.uninstall if self.service_on() else core.install)
        self.refresh_service()

    # ------------------------------------------------------------ background work

    def work(self, action):
        """Run something slow without freezing the window."""
        if self.busy:
            return
        self.set_busy(True)
        threading.Thread(target=lambda: self.results.put(core.guarded(action)),
                         daemon=True).start()

    def set_busy(self, busy):
        self.busy = busy
        for b in self.buttons:
            b.state(["disabled" if busy else "!disabled"])
        if busy:
            self.progress.pack(side="right", padx=10)
            self.progress.start()
        else:
            self.progress.stop()
            self.progress.pack_forget()

    def tick(self):
        while not self.results.empty():
            self.results.get()
            self.set_busy(False)
            self.refresh_addons()
        if not self.lines.empty():
            self.activity["state"] = "normal"
            while not self.lines.empty():
                self.activity.insert("end", self.lines.get() + "\n")
            self.activity["state"] = "disabled"
            self.activity.see("end")
        self.after(150, self.tick)

    def close(self):
        if not self.busy or messagebox.askyesno(
                "Still working", "A task is still running. Close anyway?", parent=self):
            self.destroy()


def show_open_window():
    """Bring an already open window to the front, if there is one."""
    user32 = ctypes.WinDLL("user32")
    user32.FindWindowW.restype = ctypes.c_void_p
    window = ctypes.c_void_p(user32.FindWindowW("TkTopLevel", core.APP))
    if window:
        user32.ShowWindow(window, 9)  # 9 = restore if minimised
        user32.SetForegroundWindow(window)
    return bool(window)


def main():
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "service":  # started by Windows at sign-in, or by "Turn on"
        core.start_log("service.log")
        return core.guarded(core.start_service)
    core.start_log("app.log")
    if command in ("on", "off"):  # same as the button, for scripts
        return core.guarded(core.install if command == "on" else core.uninstall)
    if show_open_window():
        return 0
    ctypes.windll.shcore.SetProcessDpiAwareness(1)  # sharp text on scaled displays
    app = App()
    core.log.addHandler(QueueHandler(app.lines))
    app.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
