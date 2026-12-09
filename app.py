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
                swap=False, subfolders=True, canvas=True,
                size=0, size_by="w", size_on=False, out_on=None)
DROP_HINT = "Drop 2D pictures or folders here\n\nor click to add pictures"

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
shell32.DragQueryPoint.argtypes = [wt.HANDLE, ctypes.POINTER(wt.POINT)]
user32.ClientToScreen.argtypes = [wt.HWND, ctypes.POINTER(wt.POINT)]


def accept_drops(root, dropped):
    """Files dropped on the window go into the queue `dropped`, as (paths, (x, y)) with the
    screen point they were dropped at. The window procedure runs inside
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
            pt = wt.POINT()
            shell32.DragQueryPoint(wp, ctypes.byref(pt))
            user32.ClientToScreen(h, ctypes.byref(pt))
            shell32.DragFinish(wp)
            dropped.put((paths, (pt.x, pt.y)))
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
    if s["out_on"] is None:  # settings from before the switch: on if a folder was chosen
        s["out_on"] = bool(s["out_dir"])
    return s


def save_settings(s):
    try:
        os.makedirs(USER_DIR, exist_ok=True)
        with open(SETTINGS, "w", encoding="utf-8") as f:
            json.dump(s, f, indent=1)
    except OSError:
        pass


class DepthCache:
    """Loaded pictures and their depth maps, most recent kept, up to `budget` bytes, so
    converting again with other settings skips reading and depth estimation."""

    def __init__(self, budget=1536 << 20):
        from collections import OrderedDict
        self.d, self.budget, self.size = OrderedDict(), budget, 0
        self.lock = threading.Lock()

    def get(self, key):
        with self.lock:
            v = self.d.get(key)
            if v is not None:
                self.d.move_to_end(key)
            return v

    def put(self, key, value):
        n = sum(a.nbytes for a in value)
        with self.lock:
            if key in self.d:
                self.size -= sum(a.nbytes for a in self.d.pop(key))
            self.d[key] = value
            self.size += n
            while self.size > self.budget and len(self.d) > 1:
                _, old = self.d.popitem(last=False)
                self.size -= sum(a.nbytes for a in old)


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
        self.cache = DepthCache()
        self.preview_token = 0
        self.preview_path = None  # the picture the preview shows, read again when the canvas switch changes
        self.preview_size = None  # its (width, height), for the output size box that follows
        self.preview_canvas = False  # whether it is shown on its 16:9 canvas
        self.last_out = None
        root.title("Image2D3D - 2D to 3D pictures")
        root.minsize(460, 0)
        try:
            root.iconbitmap(os.path.join(HERE, "app.ico"))
        except tk.TclError:
            pass

        pad = dict(padx=10, pady=4)
        # top: the drop area (previews the selected picture, then each one as it is converted)
        # beside the batch list
        scale = self.ui_scale = float(root.tk.call("tk", "scaling")) / 1.333  # 1.0 at 100% display scale
        top = ttk.Frame(root)
        top.pack(fill="both", expand=True, padx=10, pady=(10, 4))
        box = tk.Frame(top, width=int(300 * scale), height=int(220 * scale), relief="groove", bd=2,
                       cursor="hand2")
        box.pack(side="left", fill="y", padx=(0, 8))
        box.pack_propagate(False)
        self.drop = tk.Label(box, text=DROP_HINT, font=("Segoe UI", 10), compound="top", cursor="hand2",
                             wraplength=int(260 * scale))
        self.drop.pack(fill="both", expand=True)
        # width=1: the caption takes the box's width instead of widening the window
        self.caption = tk.Label(box, text="", font=("Segoe UI", 9), cursor="hand2", width=1,
                                justify="center")
        self.box = box
        self.thumb = None  # the PhotoImage on show; Tk drops images nothing refers to
        self.thumb_box = (int(290 * scale), int(210 * scale))  # read by the worker to size thumbnails
        self.drop.bind("<Configure>", lambda e: setattr(
            self, "thumb_box", (max(40, e.width - 8), max(40, e.height - 8))))
        for w in (box, self.drop, self.caption):
            w.bind("<Button-1>", lambda e: self.choose())

        import batch
        self.batch_mod = batch
        self.batch = batch.BatchList(top, self.choose, self.choose_folder, self.preview,
                                     self._list_changed, subfolders=bool(self.s["subfolders"]), rows=7)
        self.batch.pack(side="left", fill="both", expand=True)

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
        self.canvas = tk.BooleanVar(value=bool(self.s["canvas"]))
        canvas_btn = ttk.Checkbutton(f, variable=self.canvas, command=self._canvas_changed,
                                     text="Fit on a 16:9 canvas (black bars, nothing cropped)")
        size_row = self._size_boxes(f)
        rows = [("3D format", self.fmt), ("Swap eyes", self.swap_btn), ("Canvas", canvas_btn),
                ("Output size", size_row), ("Save as", self.ext), ("Depth model", self.model)]
        for r, (label, w) in enumerate(rows):
            ttk.Label(f, text=label).grid(row=r, column=0, sticky="w", pady=3)
            w.grid(row=r, column=1, columnspan=2, sticky="ew", pady=3)
        self._slider(f, 6, "3D strength", self.strength, 0.5, 8.0, lambda v: "%.1f" % v)
        self._slider(f, 7, "Pop-out", self.popout, 0, 100, lambda v: "%d%%" % v)
        ttk.Label(f, text="Save to").grid(row=8, column=0, sticky="w", pady=3)
        out_row = ttk.Frame(f)
        out_row.grid(row=8, column=1, sticky="ew")
        self.out_on = tk.BooleanVar(value=bool(self.s["out_on"]))
        ttk.Checkbutton(out_row, text="Output folder:", variable=self.out_on,
                        command=self._out_toggled).pack(side="left", padx=(0, 6))
        self.out_label = ttk.Label(out_row, text="")
        self.out_label.pack(side="left", fill="x", expand=True)
        ttk.Button(f, text="Change…", command=self.choose_out).grid(row=8, column=2, sticky="e")
        self._show_out()
        self.fmt.bind("<<ComboboxSelected>>", lambda e: self._changed())
        self.ext.bind("<<ComboboxSelected>>", lambda e: self._changed())
        self.model.bind("<<ComboboxSelected>>", lambda e: self._model_changed())

        self.convert_btn = ttk.Button(root, text="Convert", style="Convert.TButton", command=self.convert,
                                      state="disabled")
        self.convert_btn.pack(fill="x", padx=10, pady=(6, 2))
        root.bind("<Return>", lambda e: self.convert())

        import status
        self.panel = status.StatusPanel(root, self.open_folder)
        self.panel.pack(fill="x", padx=10, pady=(6, 10))

        import theme
        self.theme = theme
        self.theme_mode = None
        self.theme_check = 0
        self._follow_theme()

        self._changed()
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.dropped = queue.Queue()
        root.after(50, lambda: accept_drops(root, self.dropped))
        root.after(60, lambda: self.panel.attach_taskbar(int(root.wm_frame(), 16)))
        threading.Thread(target=self.worker, daemon=True).start()
        root.after(100, self.poll)
        if files:
            root.after(200, self.load, files)

    def _follow_theme(self):
        """Light or dark as Windows is set; checked again every second, so a change applies live."""
        mode = self.theme.system_mode()
        if mode == self.theme_mode:
            return
        self.theme_mode = mode
        c = self.theme.apply(self.root, mode)
        # styles belong to a ttk theme: set the app's own again after a switch
        ttk.Style(self.root).configure("Convert.TButton", font=("Segoe UI", 11, "bold"), padding=(10, 6))
        self.box.config(bg=c["bg"])
        self.drop.config(bg=c["bg"], fg=c["fg"])
        self.caption.config(bg=c["bg"], fg=c["muted"])
        self.batch.restyle(c)
        self.panel.restyle(c)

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
        s["canvas"] = bool(self.canvas.get())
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

    # output size: two linked boxes; the one typed in sets the size, the other follows the shape
    def _size_boxes(self, parent):
        row = ttk.Frame(parent)
        self.size_on = tk.BooleanVar(value=bool(self.s["size_on"]))
        ttk.Checkbutton(row, text="Resize to", variable=self.size_on,
                        command=self._size_toggled).pack(side="left", padx=(0, 6))
        self.size_entries = {}
        self.size_vars = {"w": tk.StringVar(), "h": tk.StringVar()}
        self.size_lock = False
        ok = (self.root.register(lambda v: v == "" or (v.isdigit() and len(v) <= 5)), "%P")
        for i, by in enumerate(("w", "h")):
            e = ttk.Entry(row, textvariable=self.size_vars[by], width=7, justify="right",
                          validate="key", validatecommand=ok)
            e.pack(side="left")
            self.size_entries[by] = e
            e.bind("<Return>", lambda ev: "break")  # Enter in a box doesn't start converting
            if not i:
                ttk.Label(row, text="×").pack(side="left", padx=4)
            self.size_vars[by].trace_add("write", lambda *a, b=by: self._size_typed(b))
        self.size_hint = ttk.Label(row, text="")
        self.size_hint.pack(side="left", padx=(8, 0))
        try:
            n = int(self.s["size"])
        except (TypeError, ValueError):
            n = 0
        self.s["size"] = n if 16 <= n <= self.stereo.MAX_SIDE else 0
        if self.s["size_by"] not in ("w", "h"):
            self.s["size_by"] = "w"
        self._show_size()
        return row

    def _size_toggled(self):
        self.s["size_on"] = bool(self.size_on.get())
        self._show_size()
        if self.s["size_on"]:
            e = self.size_entries[self.s["size_by"]]
            e.focus_set()
            e.select_range(0, "end")

    def _size_typed(self, by):
        if self.size_lock:
            return
        text = self.size_vars[by].get()
        self.s["size_by"] = by
        self.s["size"] = int(text) if text else 0
        self._show_size(typing=True)

    def size_option(self):
        """The output size for stereo.convert: ("w" or "h", pixels), or None for the picture's own
        (the Resize switch off, or no size typed)."""
        n = self.s["size"]
        return (self.s["size_by"], n) if self.s["size_on"] and 16 <= n <= self.stereo.MAX_SIDE else None

    def _show_size(self, typing=False):
        """Fill the box that follows: from 16:9 with the canvas on, else from the previewed picture."""
        by, n = self.s["size_by"], self.s["size"]
        other = "h" if by == "w" else "w"
        ref = (16, 9) if self.s["canvas"] else self.preview_size
        follow = ""
        if n >= 16 and ref:
            W, H = self.stereo.output_size(ref[0], ref[1], False, (by, n))
            if self.s["canvas"] and self.preview_size:  # the same numbers conversion will give
                W, H = self.stereo.output_size(*self.preview_size, True, (by, n))
            follow = str(H if by == "w" else W)
        self.size_lock = True
        try:
            if not typing:
                self.size_vars[by].set(str(n) if n else "")
            self.size_vars[other].set(follow)
        finally:
            self.size_lock = False
        on = self.s["size_on"]
        for e in self.size_entries.values():
            e.config(state="normal" if on else "disabled")
        if not on:
            hint = "off: each picture keeps its own size"
        elif not n:
            hint = "pixels; type the width or the height"
        elif n < 16:
            hint = "at least 16 pixels"
        elif self.s["canvas"]:
            hint = "16:9; the other side follows"
        elif by == "w":
            hint = "width; the height follows each picture's shape"
        else:
            hint = "height; the width follows each picture's shape"
        self.size_hint.config(text=hint)
        if self.preview_path and self.preview_size:
            self._caption()

    def _canvas_changed(self):
        self._changed()
        self._show_size()
        if self.preview_path and not self.panel.pending:
            self.preview(self.preview_path)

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
            self._update_convert()
        else:
            self.model.set(self.depth.MODELS[prev][0])
            self._changed()

    def out_dir(self):
        """The chosen output folder while its switch is on, else "" (next to the input pictures)."""
        return self.s["out_dir"] if self.s["out_on"] and self.s["out_dir"] else ""

    def _show_out(self):
        self.out_on.set(bool(self.out_dir()))
        d = self.out_dir()
        if d and len(d) > 48:  # keep the window narrow: drive … last folders
            d = d[:3] + "…" + d[-44:]
        self.out_label.config(text=d if d else "off: next to each input picture (folders: their 3D subfolder)",
                              style="TLabel" if d else "Muted.TLabel")

    def _out_toggled(self):
        """Ticked: save to the chosen folder (asks for one if none yet); unticked: next to the pictures.
        The folder is remembered either way."""
        if self.out_on.get() and not self.s["out_dir"]:
            self.choose_out()
            return
        self.s["out_on"] = bool(self.out_on.get())
        self._show_out()

    def choose_out(self):
        """Pick the output folder; picking one turns the switch on. Cancel changes nothing."""
        d = filedialog.askdirectory(parent=self.root, title="Save 3D pictures to",
                                    initialdir=self.s["out_dir"] or None)
        if d:
            self.s["out_dir"] = os.path.normpath(d)
            self.s["out_on"] = True
        self._show_out()

    def choose(self):
        exts = " ".join("*" + e for e in sorted(self.stereo.IN_EXT))
        files = filedialog.askopenfilenames(parent=self.root, title="Add 2D pictures",
                                            filetypes=[("Pictures", exts), ("All files", "*.*")])
        if files:
            self.load(list(files))

    def choose_folder(self):
        d = filedialog.askdirectory(parent=self.root, title="Add a folder of 2D pictures")
        if d:
            self.load([d])

    def load(self, paths):
        """Dropped or chosen pictures and folders join the batch list; nothing converts until Convert."""
        before = len(self.batch)
        n = self.batch.add(paths)
        if not n:
            if not self.panel.pending:
                if before:
                    self.panel.step.config(text="Those pictures are already in the list")
                else:
                    self.panel.head.config(text="No pictures in what was dropped")
            return
        self.preview(self.batch.paths()[before])  # the first one added

    def dropped_on(self, paths, point):
        """A drop on the preview starts the list over (after asking, if it has pictures in it);
        a drop anywhere else adds to the list."""
        b = self.box
        x, y = point[0] - b.winfo_rootx(), point[1] - b.winfo_rooty()
        on_preview = 0 <= x < b.winfo_width() and 0 <= y < b.winfo_height()
        n = len(self.batch)
        if on_preview and n and not self.panel.pending:
            ans = messagebox.askyesnocancel(
                APP, "Clear the conversion list (%d picture%s) and start over with what you dropped?\n\n"
                "Yes: clear the list, then add them\nNo: add them to the list\nCancel: do nothing"
                % (n, "" if n == 1 else "s"), parent=self.root)
            if ans is None:
                return
            if ans:
                self.batch.clear()
        self.load(paths)

    def _list_changed(self):
        if not self.panel.pending:
            self.panel.loaded(len(self.batch))
        self._update_convert()
        if not len(self.batch):
            self.preview_token += 1  # drop any preview on its way
            self.thumb = None
            self.preview_path = None
            self.preview_size = None
            self._show_size()
            self.drop.config(image="", text=DROP_HINT)
            self.caption.pack_forget()

    def preview(self, path):
        """Show a picture in the drop area, read off the UI thread."""
        self.preview_token += 1
        tok = self.preview_token
        canvas = self.s["canvas"]

        def read():
            try:
                rgb = self.stereo.read_image(path)
                self.ui.put(("preview", tok, path, self.thumbnail(rgb, canvas), (rgb.shape[1], rgb.shape[0]), canvas))
            except Exception as e:
                self.ui.put(("preview_failed", tok, path, str(e)))
        threading.Thread(target=read, daemon=True).start()

    def convert(self):
        """Convert every picture in the list with the current settings (again, if pressed again)."""
        jobs = self.batch.jobs()
        if not jobs or self.panel.pending:
            return
        self._changed()
        if not self.confirm_out(jobs):
            return
        opts = dict(self.s)
        opts["size_opt"] = self.size_option()
        self.panel.queued(len(jobs))  # before the jobs, so the worker's events find the counts
        for iid, path, root in jobs:
            self.batch.set_status(iid, "waiting", "Waiting")
            out_dir = self.batch_mod.out_dir_for(path, root, self.out_dir() or None)
            self.jobs.put(("convert", iid, path, opts, out_dir))
        self._update_convert()

    def confirm_out(self, jobs):
        """Ask before converting, naming where the 3D pictures will go; No picks another folder."""
        while True:
            od = self.out_dir()
            if od:
                where = [od]
            else:  # folders: their 3D subfolder; single pictures: their own folder
                where = []
                for _, path, root in jobs:
                    d = os.path.join(root, self.batch_mod.OUT_SUBDIR) if root else os.path.dirname(path)
                    if os.path.normcase(d) not in map(os.path.normcase, where):
                        where.append(os.path.normpath(d))
            shown = "\n".join(where[:6]) + ("\n… and %d more folders" % (len(where) - 6) if len(where) > 6 else "")
            n = len(jobs)
            sz = self.size_option()
            if not sz:
                size_line = "Size: as each picture" + (" (on its 16:9 canvas)" if self.s["canvas"] else "")
            elif self.s["canvas"]:
                W, H = self.stereo.output_size(16, 9, False, sz)
                size_line = "Size: %d × %d (16:9 canvas)" % (W, H)
            else:
                size_line = "Size: %d pixels %s, the %s following each picture" % (
                    sz[1], "wide" if sz[0] == "w" else "high", "height" if sz[0] == "w" else "width")
            ans = messagebox.askyesnocancel(
                APP, "Convert %d picture%s and save the 3D pictures to:\n\n%s\n\n%s\n\n"
                "Yes: convert\nNo: choose another output folder\nCancel: don't convert"
                % (n, "" if n == 1 else "s", shown, size_line), parent=self.root)
            if ans is None:
                return False
            if ans:
                return True
            self.choose_out()

    def _update_convert(self):
        n = len(self.batch)
        busy = bool(self.panel.pending)
        text = "Converting…" if busy else "Convert" if n < 2 else "Convert %d pictures" % n
        self.convert_btn.config(text=text, state="normal" if n and not busy else "disabled")
        self.batch.lock(busy)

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

    def thumbnail(self, rgb, canvas=False):
        """The 2D picture scaled to fit the drop area (a PIL image; Tk images are made on the UI thread).
        canvas: show it on its 16:9 canvas, as it will be converted, with a grey outline so the black
        bars show against a dark window too."""
        from PIL import Image, ImageDraw
        w, h = self.thumb_box
        h -= int(44 * self.ui_scale)  # room for the two-line caption
        if canvas:
            rgb, _ = self.stereo.fit_canvas(rgb)
        im = Image.fromarray(rgb)
        im.thumbnail((max(w, 1), max(h, 1)), Image.LANCZOS)
        if canvas:
            ImageDraw.Draw(im).rectangle((0, 0, im.width - 1, im.height - 1), outline=(128, 128, 128))
        return im

    def show_picture(self, path, im, size, canvas=False):
        from PIL import ImageTk
        self.preview_path, self.preview_size, self.preview_canvas = path, tuple(size), canvas
        self.thumb = ImageTk.PhotoImage(im)
        self.drop.config(image=self.thumb, text="")
        self._show_size()  # the box that follows, and the caption

    def _caption(self):
        """Name, place in the list, and the size the preview picture will be converted at."""
        path, size, canvas = self.preview_path, self.preview_size, self.preview_canvas
        paths = self.batch.paths()
        n = len(paths)
        which = " (%d of %d)" % (paths.index(path) + 1, n) if n > 1 and path in paths else ""
        cw, ch = self.stereo.canvas_size(*size)
        W, H = self.stereo.output_size(size[0], size[1], canvas, self.size_option())
        if canvas and (cw, ch) != tuple(size):
            line = "%d × %d  on a 16:9 canvas of %d × %d" % (size[0], size[1], W, H)
        elif (W, H) != tuple(size):
            line = "%d × %d  scaled to %d × %d" % (size[0], size[1], W, H)
        else:
            line = "%d × %d   -   click to add more" % size
        self.caption.config(text="%s%s\n%s" % (os.path.basename(path), which, line))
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
                    _, iid, path, o, out_dir = job
                    est = self.estimator(o["model"])
                    t = time.time()
                    self.ui.put(("start", iid, path, o["model"]))
                    if out_dir:
                        os.makedirs(out_dir, exist_ok=True)
                    out = self.stereo.convert(path, est, o["format"], o["ext"],
                                              strength=o["strength"], focus=1.0 - o["popout"] / 100.0,
                                              quality=o["quality"], out_dir=out_dir,
                                              swap=o["swap"], cache=self.cache, canvas=o["canvas"], size=o["size_opt"],
                                              stage=lambda s, mp: self.ui.put(("stage", s, mp, time.time())),
                                              picture=lambda rgb, p=path, c=o["canvas"]: self.ui.put(
                                                  ("picture", p, self.thumbnail(rgb, c), (rgb.shape[1], rgb.shape[0]), c)))
                    self.ui.put(("saved", iid, out, time.time() - t))
            except Exception as e:  # keep going with the next picture
                traceback.print_exc()
                if job[0] == "download":
                    self.ui.put(("download_failed", str(e)))
                else:
                    path = job[2]
                    name = os.path.basename(path)
                    msg = str(e).replace(path, name).replace(os.path.normpath(path), name)
                    self.ui.put(("error", job[1], name, msg))
            self.ui.put(("finished",))

    def poll(self):
        try:
            while True:
                self.dropped_on(*self.dropped.get_nowait())
        except queue.Empty:
            pass
        try:
            while True:
                m = self.ui.get_nowait()
                p = self.panel
                if m[0] == "loading":
                    p.loading(m[1])
                elif m[0] == "start":
                    self.batch.set_status(m[1], "busy", "Converting…")
                    p.start(m[2], m[3])
                elif m[0] == "picture":
                    self.show_picture(m[1], m[2], m[3], m[4])
                elif m[0] == "preview":
                    if m[1] == self.preview_token:
                        self.show_picture(m[2], m[3], m[4], m[5])
                elif m[0] == "preview_failed":
                    if m[1] == self.preview_token:
                        self.thumb = None
                        self.drop.config(image="", text="Can't show %s\n%s" % (os.path.basename(m[2]), m[3][:100]))
                elif m[0] == "stage":
                    p.stage(m[1], m[2], m[3])
                elif m[0] == "saved":
                    self.last_out = m[2]
                    self.batch.set_status(m[1], "done", "Done", self._short_out(m[1], m[2]))
                    p.saved(m[2], m[3])
                elif m[0] == "error":  # shown in the list and panel; a batch goes on without dialogs
                    self.batch.set_status(m[1], "failed", "Failed", m[3])
                    p.error("%s: %s" % (m[2], m[3]))
                elif m[0] == "download":
                    p.download(m[1], m[2])
                elif m[0] == "download_done":
                    p.download_done()
                elif m[0] == "download_failed":
                    p.error("Model download failed: " + m[1])
                    messagebox.showerror(APP, "The model download failed:\n" + m[1], parent=self.root)
                elif m[0] == "finished":
                    p.finished()
                    if not p.pending:
                        self._update_convert()
        except queue.Empty:
            pass
        self.panel.tick()
        self.theme_check += 1
        if self.theme_check % 10 == 0:
            self._follow_theme()
        self.root.after(100, self.poll)

    def _short_out(self, iid, out):
        """The output as the list shows it: from a folder, its path inside that folder
        ('3D\\Day 2\\name_SBS.jpg'); else its name, or its full path when saved elsewhere."""
        path, root = self.batch.items.get(iid, (None, None))
        if root:
            rel = os.path.relpath(out, root)
            if not rel.startswith(".."):
                return rel
        if path and os.path.dirname(os.path.abspath(out)) == os.path.dirname(os.path.abspath(path)):
            return os.path.basename(out)
        od = self.out_dir()
        if od and not os.path.relpath(out, od).startswith(".."):
            return os.path.relpath(out, od)  # inside the chosen output folder
        return out

    def open_folder(self):
        if self.last_out and os.path.exists(self.last_out):
            subprocess.Popen(["explorer", "/select,", os.path.normpath(self.last_out)])

    def close(self):
        self._changed()
        self.s["subfolders"] = bool(self.batch.subfolders.get())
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
