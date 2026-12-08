"""
Image2D3D: drop 2D pictures on the window (or on the exe), get 3D pictures next to them.

Depth comes from Depth Anything V2 on the CPU; the two eye views are synthesized from it and
saved in the chosen layout as JPG, PNG or BMP, or as an MPO stereo photo.
"""

import ctypes
import ctypes.wintypes as wt
import json
import os
import queue
import subprocess
import sys
import threading
import time
import traceback
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

APP = "Image2D3D"
HERE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
EXE_DIR = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
USER_DIR = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), APP)
MODEL_DIRS = [os.path.join(HERE, "models"), os.path.join(EXE_DIR, "models"), os.path.join(USER_DIR, "models")]
SETTINGS = os.path.join(USER_DIR, "settings.json")
DEFAULTS = dict(format="sbs", ext=".jpg", model="small", strength=3.0, popout=50, quality=95, out_dir="")

# ---- Windows drag and drop onto a Tk window ---------------------------------------------
user32, shell32 = ctypes.windll.user32, ctypes.windll.shell32
WM_DROPFILES, GWLP_WNDPROC = 0x0233, -4
LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
user32.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_void_p]
user32.SetWindowLongPtrW.restype = ctypes.c_void_p
user32.CallWindowProcW.argtypes = [ctypes.c_void_p, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.CallWindowProcW.restype = LRESULT
shell32.DragAcceptFiles.argtypes = [wt.HWND, wt.BOOL]
shell32.DragQueryFileW.argtypes = [wt.HANDLE, wt.UINT, wt.LPWSTR, wt.UINT]
shell32.DragQueryFileW.restype = wt.UINT
shell32.DragFinish.argtypes = [wt.HANDLE]


def accept_drops(root, dropped):
    """Files dropped on the window go into the queue `dropped`. The window procedure runs inside
    Tk's own event dispatch, where calling back into Tk crashes Python, so it touches only the
    queue; the window's timer picks the paths up."""
    hwnd = int(root.wm_frame(), 16)
    old = None

    def proc(h, msg, wp, lp):
        if msg == WM_DROPFILES:
            n = shell32.DragQueryFileW(wp, 0xFFFFFFFF, None, 0)
            paths = []
            for i in range(n):
                buf = ctypes.create_unicode_buffer(32768)
                shell32.DragQueryFileW(wp, i, buf, 32768)
                paths.append(buf.value)
            shell32.DragFinish(wp)
            dropped.put(paths)
            return 0
        return user32.CallWindowProcW(old, h, msg, wp, lp)

    root._drop_proc = WNDPROC(proc)  # keep the callback alive
    old = user32.SetWindowLongPtrW(hwnd, GWLP_WNDPROC, ctypes.cast(root._drop_proc, ctypes.c_void_p))
    shell32.DragAcceptFiles(hwnd, True)


# ---- settings --------------------------------------------------------------------------
def load_settings():
    s = dict(DEFAULTS)
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            s.update({k: v for k, v in json.load(f).items() if k in DEFAULTS})
    except (OSError, ValueError):
        pass
    return s


def save_settings(s):
    try:
        os.makedirs(USER_DIR, exist_ok=True)
        with open(SETTINGS, "w", encoding="utf-8") as f:
            json.dump(s, f, indent=1)
    except OSError:
        pass


def expand(paths):
    """Dropped files and folders -> the pictures to convert (folders: their pictures, not
    files this app wrote)."""
    import stereo
    tags = tuple(t.lower() for t in list(stereo.FORMAT_TAGS.values()) + ["_3D"])
    out = []
    for p in paths:
        if os.path.isdir(p):
            for n in sorted(os.listdir(p), key=str.lower):
                f = os.path.join(p, n)
                stem, ext = os.path.splitext(n)
                if os.path.isfile(f) and ext.lower() in stereo.IN_EXT and not stem.lower().endswith(tags):
                    out.append(f)
        elif os.path.isfile(p):
            out.append(p)
    return out


# ---- window ----------------------------------------------------------------------------
class App:
    def __init__(self, root, files):
        import depth
        import stereo
        self.depth, self.stereo = depth, stereo
        self.root = root
        self.s = load_settings()
        self.jobs = queue.Queue()
        self.ui = queue.Queue()
        self.estimators = {}
        self.pending = self.total = self.count = 0  # jobs left; this run's jobs and finished ones
        self.last_out = None
        root.title("Image2D3D - 2D to 3D pictures")
        root.minsize(460, 0)
        try:
            root.iconbitmap(os.path.join(HERE, "app.ico"))
        except tk.TclError:
            pass

        pad = dict(padx=10, pady=4)
        self.drop = tk.Label(root, text="Drop 2D pictures or folders here\n\nor click to choose",
                             relief="groove", bd=2, height=7, cursor="hand2", font=("Segoe UI", 11))
        self.drop.pack(fill="x", padx=10, pady=(10, 6))
        self.drop.bind("<Button-1>", lambda e: self.choose())

        f = ttk.Frame(root)
        f.pack(fill="x", **pad)
        f.columnconfigure(1, weight=1)
        fmt_names = [n for _, n, _ in stereo.FORMATS]
        self.fmt = ttk.Combobox(f, state="readonly", values=fmt_names)
        self.fmt.set(stereo.FORMAT_NAMES.get(self.s["format"], fmt_names[0]))
        self.ext = ttk.Combobox(f, state="readonly", values=[n for _, n in stereo.FILE_TYPES])
        self.ext.set(dict(stereo.FILE_TYPES).get(self.s["ext"], "JPG"))
        self.model = ttk.Combobox(f, state="readonly", values=[m[0] for m in depth.MODELS.values()])
        self.model.set(depth.MODELS.get(self.s["model"], depth.MODELS["small"])[0])
        self.strength = tk.DoubleVar(value=self.s["strength"])
        self.popout = tk.IntVar(value=self.s["popout"])
        rows = [("3D format", self.fmt), ("Save as", self.ext), ("Depth model", self.model)]
        for r, (label, w) in enumerate(rows):
            ttk.Label(f, text=label).grid(row=r, column=0, sticky="w", pady=3)
            w.grid(row=r, column=1, columnspan=2, sticky="ew", pady=3)
        self._slider(f, 3, "3D strength", self.strength, 0.5, 8.0, lambda v: "%.1f" % v)
        self._slider(f, 4, "Pop-out", self.popout, 0, 100, lambda v: "%d%%" % v)
        ttk.Label(f, text="Save to").grid(row=5, column=0, sticky="w", pady=3)
        self.out_label = ttk.Label(f, text="")
        self.out_label.grid(row=5, column=1, sticky="ew")
        ttk.Button(f, text="Change…", command=self.choose_out).grid(row=5, column=2, sticky="e")
        self._show_out()
        self.fmt.bind("<<ComboboxSelected>>", lambda e: self._changed())
        self.ext.bind("<<ComboboxSelected>>", lambda e: self._changed())
        self.model.bind("<<ComboboxSelected>>", lambda e: self._model_changed())

        b = ttk.Frame(root)
        b.pack(fill="x", padx=10, pady=(6, 10))
        self.bar = ttk.Progressbar(b, mode="determinate")
        self.bar.pack(fill="x")
        row = ttk.Frame(b)
        row.pack(fill="x", pady=(4, 0))
        self.status = ttk.Label(row, text="Ready.", anchor="w")
        self.status.pack(side="left", fill="x", expand=True)
        self.open_btn = ttk.Button(row, text="Open folder", command=self.open_folder, state="disabled")
        self.open_btn.pack(side="right")

        self._changed()
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.dropped = queue.Queue()
        root.after(50, lambda: accept_drops(root, self.dropped))
        threading.Thread(target=self.worker, daemon=True).start()
        root.after(100, self.poll)
        if files:
            root.after(200, self.add, files)

    def _slider(self, f, r, label, var, lo, hi, fmt):
        ttk.Label(f, text=label).grid(row=r, column=0, sticky="w", pady=3)
        val = ttk.Label(f, text=fmt(var.get()), width=5)
        sc = ttk.Scale(f, from_=lo, to=hi, variable=var,
                       command=lambda v: (val.config(text=fmt(float(v))), self._changed()))
        sc.grid(row=r, column=1, sticky="ew", pady=3)
        val.grid(row=r, column=2, sticky="e")

    # settings from the controls
    def _key(self, combo, pairs):
        return next(k for k, n in pairs if n == combo.get())

    def _changed(self):
        st = self.stereo
        s = self.s
        s["format"] = self._key(self.fmt, [(k, n) for k, n, _ in st.FORMATS])
        s["ext"] = self._key(self.ext, st.FILE_TYPES)
        s["model"] = self._key(self.model, [(k, m[0]) for k, m in self.depth.MODELS.items()])
        s["strength"] = round(float(self.strength.get()), 1)
        s["popout"] = int(round(float(self.popout.get())))
        # an MPO holds the left and right pictures themselves: no layout to choose
        self.fmt.config(state="disabled" if s["ext"] == ".mpo" else "readonly")

    def _model_changed(self):
        prev = self.s["model"]
        self._changed()
        key = self.s["model"]
        if self.depth.model_path(key, MODEL_DIRS):
            return
        name, _, _, size, _ = self.depth.MODELS[key]
        lic = ("\n\nDepth Anything V2 Large is licensed CC-BY-NC-4.0: non-commercial use only."
               if key == "large" else "")
        if messagebox.askyesno(APP, "The %s model is not on this PC yet.\nDownload it now (%.1f GB from "
                               "Hugging Face)?%s" % (name, size / 1e9, lic), parent=self.root):
            self.jobs.put(("download", key))
            self.pending += 1
            self.total += 1
        else:
            self.model.set(self.depth.MODELS[prev][0])
            self._changed()

    def _show_out(self):
        d = self.s["out_dir"]
        self.out_label.config(text=d if d else "Same folder as each picture")

    def choose_out(self):
        d = filedialog.askdirectory(parent=self.root, title="Save 3D pictures to",
                                    initialdir=self.s["out_dir"] or None)
        if d:
            self.s["out_dir"] = os.path.normpath(d)
        elif self.s["out_dir"] and messagebox.askyesno(APP, "Save next to each picture again?", parent=self.root):
            self.s["out_dir"] = ""
        self._show_out()

    def choose(self):
        exts = " ".join("*" + e for e in sorted(self.stereo.IN_EXT))
        files = filedialog.askopenfilenames(parent=self.root, title="Choose 2D pictures",
                                            filetypes=[("Pictures", exts), ("All files", "*.*")])
        if files:
            self.add(list(files))

    def add(self, paths):
        files = expand(paths)
        if not files:
            self.status.config(text="No pictures in what was dropped.")
            return
        self._changed()
        opts = dict(self.s)
        for p in files:
            self.jobs.put(("convert", p, opts))
        self.pending += len(files)
        self.total += len(files)
        self.bar.config(maximum=self.total, value=self.count)
        self.status.config(text="Queued %d picture(s)…" % len(files))

    # worker thread
    def estimator(self, key):
        if key not in self.estimators:
            path = self.depth.model_path(key, MODEL_DIRS)
            if not path:
                raise RuntimeError("The %s depth model is missing." % self.depth.MODELS[key][0])
            self.ui.put(("status", "Loading the %s depth model…" % self.depth.MODELS[key][0].split(" (")[0]))
            self.estimators.clear()  # one model in memory at a time
            self.estimators[key] = self.depth.DepthEstimator(path)
        return self.estimators[key]

    def worker(self):
        done = 0
        while True:
            job = self.jobs.get()
            try:
                if job[0] == "download":
                    def prog(a, b):
                        self.ui.put(("progress", a, b, "Downloading model… %d / %d MB" % (a >> 20, b >> 20)))
                    self.depth.download(job[1], os.path.join(USER_DIR, "models"), prog)
                    self.ui.put(("status", "Model downloaded."))
                else:
                    _, path, o = job
                    self.ui.put(("status", "Converting %s…" % os.path.basename(path)))
                    t = time.time()
                    out = self.stereo.convert(path, self.estimator(o["model"]), o["format"], o["ext"],
                                              strength=o["strength"], focus=1.0 - o["popout"] / 100.0,
                                              quality=o["quality"], out_dir=o["out_dir"] or None)
                    done += 1
                    self.ui.put(("saved", out, time.time() - t))
            except Exception as e:  # keep going with the next picture
                traceback.print_exc()
                name = os.path.basename(job[1]) if job[0] == "convert" else "model download"
                self.ui.put(("error", "%s: %s" % (name, e)))
            self.ui.put(("finished",))

    def poll(self):
        try:
            while True:
                self.add(self.dropped.get_nowait())
        except queue.Empty:
            pass
        try:
            while True:
                m = self.ui.get_nowait()
                if m[0] == "status":
                    self.status.config(text=m[1])
                elif m[0] == "progress":
                    self.bar.config(maximum=m[2], value=m[1])
                    self.status.config(text=m[3])
                elif m[0] == "saved":
                    self.last_out = m[1]
                    self.open_btn.config(state="normal")
                    self.status.config(text="Saved %s (%.1f s)" % (os.path.basename(m[1]), m[2]))
                elif m[0] == "error":
                    self.status.config(text="Failed - " + m[1])
                    messagebox.showerror(APP, m[1], parent=self.root)
                elif m[0] == "finished":
                    self.pending = max(0, self.pending - 1)
                    self.count += 1
                    self.bar.config(maximum=max(self.total, 1), value=self.count)
                    if not self.pending:
                        self.total = self.count = 0
                        if not str(self.status.cget("text")).startswith("Failed"):
                            self.status.config(text=self.status.cget("text") + "  -  all done.")
        except queue.Empty:
            pass
        self.root.after(100, self.poll)

    def open_folder(self):
        if self.last_out and os.path.exists(self.last_out):
            subprocess.Popen(["explorer", "/select,", os.path.normpath(self.last_out)])

    def close(self):
        self._changed()
        save_settings(self.s)
        if self.pending and not messagebox.askyesno(APP, "Pictures are still being converted. Quit anyway?",
                                                    parent=self.root):
            return
        self.root.destroy()


def main():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass
    root = tk.Tk()
    try:
        App(root, sys.argv[1:])
    except Exception as e:
        messagebox.showerror(APP, "Could not start: %s" % e)
        raise
    root.mainloop()


if __name__ == "__main__":
    main()
