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
DEFAULTS = dict(format="sbs", ext=".jpg", model="small", strength=3.0, popout=50, quality=95, out_dir="",
                swap=False)
DROP_HINT = "Drop 2D pictures or folders here\n\nor click to choose"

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
        self.last_out = None
        root.title("Image2D3D - 2D to 3D pictures")
        root.minsize(460, 0)
        try:
            root.iconbitmap(os.path.join(HERE, "app.ico"))
        except tk.TclError:
            pass

        pad = dict(padx=10, pady=4)
        # drop area; shows the 2D picture being converted (and the last one when done)
        scale = float(root.tk.call("tk", "scaling")) / 1.333  # 1.0 at 100% display scale
        box = tk.Frame(root, height=int(240 * scale), relief="groove", bd=2, cursor="hand2")
        box.pack(fill="x", padx=10, pady=(10, 6))
        box.pack_propagate(False)
        self.drop = tk.Label(box, text=DROP_HINT, font=("Segoe UI", 11), compound="top", cursor="hand2")
        self.drop.pack(fill="both", expand=True)
        # width=1: the caption takes the box's width instead of widening the window
        self.caption = tk.Label(box, text="", font=("Segoe UI", 9), fg="#555", cursor="hand2", width=1)
        self.thumb = None  # the PhotoImage on show; Tk drops images nothing refers to
        self.thumb_box = (int(600 * scale), int(200 * scale))  # read by the worker to size thumbnails
        self.drop.bind("<Configure>", lambda e: setattr(
            self, "thumb_box", (max(40, e.width - 8), max(40, e.height - 8))))
        for w in (box, self.drop, self.caption):
            w.bind("<Button-1>", lambda e: self.choose())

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
        self.swap = tk.BooleanVar(value=bool(self.s["swap"]))
        self.swap_btn = ttk.Checkbutton(f, variable=self.swap, command=self._changed)
        rows = [("3D format", self.fmt), ("Swap eyes", self.swap_btn), ("Save as", self.ext),
                ("Depth model", self.model)]
        for r, (label, w) in enumerate(rows):
            ttk.Label(f, text=label).grid(row=r, column=0, sticky="w", pady=3)
            w.grid(row=r, column=1, columnspan=2, sticky="ew", pady=3)
        self._slider(f, 4, "3D strength", self.strength, 0.5, 8.0, lambda v: "%.1f" % v)
        self._slider(f, 5, "Pop-out", self.popout, 0, 100, lambda v: "%d%%" % v)
        ttk.Label(f, text="Save to").grid(row=6, column=0, sticky="w", pady=3)
        self.out_label = ttk.Label(f, text="")
        self.out_label.grid(row=6, column=1, sticky="ew")
        ttk.Button(f, text="Change…", command=self.choose_out).grid(row=6, column=2, sticky="e")
        self._show_out()
        self.fmt.bind("<<ComboboxSelected>>", lambda e: self._changed())
        self.ext.bind("<<ComboboxSelected>>", lambda e: self._changed())
        self.model.bind("<<ComboboxSelected>>", lambda e: self._model_changed())

        import status
        self.panel = status.StatusPanel(root, self.open_folder)
        self.panel.pack(fill="x", padx=10, pady=(6, 10))

        self._changed()
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.dropped = queue.Queue()
        root.after(50, lambda: accept_drops(root, self.dropped))
        root.after(60, lambda: self.panel.attach_taskbar(int(root.wm_frame(), 16)))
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
        s["swap"] = bool(self.swap.get())
        # an MPO holds the left and right pictures themselves: no layout to choose
        self.fmt.config(state="disabled" if s["ext"] == ".mpo" else "readonly")
        # the swap switch, worded for the layout it changes
        if s["ext"] == ".mpo":
            text = "Left ↔ right (store the right view first)"
        elif s["format"] in ("tb", "htb"):
            text = "Top ↔ bottom (right view on top)"
        elif s["format"] == "anaglyph":
            text = "Left ↔ right (for cyan-red glasses)"
        elif s["format"] == "rgbd":
            text = "Not used by image | depth map"
        elif s["format"] == "sbs_rl":
            text = "Left ↔ right (gives L | R)"
        else:
            text = "Left ↔ right (right view on the left)"
        self.swap_btn.config(text=text, state="disabled" if s["format"] == "rgbd" and s["ext"] != ".mpo"
                             else "normal")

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
            self.panel.download_queued()
            self.jobs.put(("download", key))
        else:
            self.model.set(self.depth.MODELS[prev][0])
            self._changed()

    def _show_out(self):
        d = self.s["out_dir"]
        if d and len(d) > 48:  # keep the window narrow: drive … last folders
            d = d[:3] + "…" + d[-44:]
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
            if not self.panel.pending:
                self.panel.head.config(text="No pictures in what was dropped")
            return
        self._changed()
        opts = dict(self.s)
        self.panel.queued(len(files))  # before the jobs, so the worker's events find the counts
        for p in files:
            self.jobs.put(("convert", p, opts))

    # worker thread
    def estimator(self, key):
        if key not in self.estimators:
            path = self.depth.model_path(key, MODEL_DIRS)
            if not path:
                raise RuntimeError("The %s depth model is missing." % self.depth.MODELS[key][0])
            self.ui.put(("loading", self.depth.MODELS[key][0].split(" (")[0]))
            self.estimators.clear()  # one model in memory at a time
            self.estimators[key] = self.depth.DepthEstimator(path)
        return self.estimators[key]

    def thumbnail(self, rgb):
        """The 2D picture scaled to fit the drop area (a PIL image; Tk images are made on the UI thread)."""
        from PIL import Image
        w, h = self.thumb_box
        h -= 24  # room for the caption
        im = Image.fromarray(rgb)
        im.thumbnail((max(w, 1), max(h, 1)), Image.LANCZOS)
        return im

    def show_picture(self, path, im, size):
        from PIL import ImageTk
        self.thumb = ImageTk.PhotoImage(im)
        self.drop.config(image=self.thumb, text="")
        self.caption.config(text="%s   %d × %d   -   drop more pictures or click to choose"
                            % (os.path.basename(path), size[0], size[1]))
        if not self.caption.winfo_ismapped():
            self.caption.pack(side="bottom", fill="x", before=self.drop)

    def worker(self):
        while True:
            job = self.jobs.get()
            try:
                if job[0] == "download":
                    self.depth.download(job[1], os.path.join(USER_DIR, "models"),
                                        lambda a, b: self.ui.put(("download", a, b)))
                    self.ui.put(("download_done",))
                else:
                    _, path, o = job
                    est = self.estimator(o["model"])
                    t = time.time()
                    self.ui.put(("start", path, o["model"]))
                    out = self.stereo.convert(path, est, o["format"], o["ext"],
                                              strength=o["strength"], focus=1.0 - o["popout"] / 100.0,
                                              quality=o["quality"], out_dir=o["out_dir"] or None,
                                              swap=o["swap"],
                                              stage=lambda s, mp: self.ui.put(("stage", s, mp, time.time())),
                                              picture=lambda rgb, p=path: self.ui.put(
                                                  ("picture", p, self.thumbnail(rgb), (rgb.shape[1], rgb.shape[0]))))
                    self.ui.put(("saved", out, time.time() - t))
            except Exception as e:  # keep going with the next picture
                traceback.print_exc()
                if job[0] == "download":
                    self.ui.put(("download_failed", str(e)))
                else:
                    name = os.path.basename(job[1])
                    msg = str(e).replace(job[1], name).replace(os.path.normpath(job[1]), name)
                    self.ui.put(("error", "%s: %s" % (name, msg)))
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
                p = self.panel
                if m[0] == "loading":
                    p.loading(m[1])
                elif m[0] == "start":
                    p.start(m[1], m[2])
                elif m[0] == "picture":
                    self.show_picture(m[1], m[2], m[3])
                elif m[0] == "stage":
                    p.stage(m[1], m[2], m[3])
                elif m[0] == "saved":
                    self.last_out = m[1]
                    p.saved(m[1], m[2])
                elif m[0] == "error":  # shown in the panel; a batch goes on without dialogs
                    p.error(m[1])
                elif m[0] == "download":
                    p.download(m[1], m[2])
                elif m[0] == "download_done":
                    p.download_done()
                elif m[0] == "download_failed":
                    p.error("Model download failed: " + m[1])
                    messagebox.showerror(APP, "The model download failed:\n" + m[1], parent=self.root)
                elif m[0] == "finished":
                    p.finished()
        except queue.Empty:
            pass
        self.panel.tick()
        self.root.after(100, self.poll)

    def open_folder(self):
        if self.last_out and os.path.exists(self.last_out):
            subprocess.Popen(["explorer", "/select,", os.path.normpath(self.last_out)])

    def close(self):
        self._changed()
        save_settings(self.s)
        if self.panel.pending and not messagebox.askyesno(APP, "Pictures are still being converted. Quit anyway?",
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
