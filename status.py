"""
The status panel: a status light, what is happening now, a gauge for the current picture and
one for the whole batch, a percentage, time left, and the same progress on the taskbar button.

Depth estimation is one opaque call, so the gauges move on estimates: each stage's expected
time is learned from the pictures already converted (seeded with typical CPU timings), and the
gauge advances with the clock inside a stage, never past 95% of it before it ends.
"""

import ctypes
import os
import time
import tkinter as tk
from tkinter import ttk

STAGE_TEXT = {"read": "Reading the picture", "depth": "Estimating depth",
              "views": "Building the left and right views", "save": "Saving"}
ORDER = ("read", "depth", "views", "save")
# seconds: depth is about constant (the model sees a fixed-size input); the rest scale per megapixel
SEED = {"small": dict(read=0.03, depth=0.7, views=0.35, save=0.12),
        "large": dict(read=0.03, depth=5.0, views=0.35, save=0.12)}
PER_MP = {"read", "views", "save"}
LIGHT = {"idle": "#9aa0a6", "busy": "#2b7de9", "busy2": "#8bb8f5", "done": "#2e9d4f", "error": "#d93025"}


class Timing:
    def __init__(self):
        self.k = {m: dict(v) for m, v in SEED.items()}

    def expected(self, model, stage, mp):
        k = self.k.setdefault(model, dict(SEED["small"]))[stage]
        return max(0.01, k * (mp or 2.0) if stage in PER_MP else k)

    def learn(self, model, stage, seconds, mp):
        k = seconds / max(mp or 2.0, 0.01) if stage in PER_MP else seconds
        d = self.k.setdefault(model, dict(SEED["small"]))
        d[stage] = 0.5 * d[stage] + 0.5 * k


class Taskbar:
    """Progress on the window's taskbar button (ITaskbarList3), if Windows offers it."""
    NOPROGRESS, INDETERMINATE, NORMAL, ERROR = 0, 1, 2, 4

    def __init__(self, hwnd):
        self.hwnd, self.p = hwnd, None
        try:
            ole = ctypes.oledll.ole32
            ole.CoInitialize(None)
            clsid = (ctypes.c_byte * 16)()
            iid = (ctypes.c_byte * 16)()
            ole.CLSIDFromString("{56FDF344-FD6D-11d0-958A-006097C9A090}", ctypes.byref(clsid))
            ole.IIDFromString("{ea1afb91-9e28-4b86-90e9-9e9f8a5eefaf}", ctypes.byref(iid))
            p = ctypes.c_void_p()
            ole.CoCreateInstance(ctypes.byref(clsid), None, 1, ctypes.byref(iid), ctypes.byref(p))
            self.p = p
            self._call(3, ctypes.HRESULT)  # HrInit
        except OSError:
            self.p = None

    def _call(self, idx, restype, *args, argtypes=()):
        vtbl = ctypes.cast(ctypes.cast(self.p, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
        f = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtbl[idx])
        return f(self.p, *args)

    def set(self, state, frac=None):
        if not self.p:
            return
        try:
            self._call(10, ctypes.HRESULT, self.hwnd, state, argtypes=(ctypes.c_void_p, ctypes.c_int))
            if frac is not None and state in (self.NORMAL, self.ERROR):
                self._call(9, ctypes.HRESULT, self.hwnd, int(frac * 1000), 1000,
                           argtypes=(ctypes.c_void_p, ctypes.c_ulonglong, ctypes.c_ulonglong))
        except OSError:
            self.p = None


def _fmt_secs(s):
    s = int(round(s))
    return "%d s" % s if s < 60 else "%d min %02d s" % (s // 60, s % 60)


class StatusPanel(ttk.LabelFrame):
    def __init__(self, parent, open_folder):
        super().__init__(parent, text="Status", padding=(10, 6))
        self.timing = Timing()
        self.taskbar = None
        self.total = self.done = self.failed = self.pending = 0
        self.cur = None  # the picture being converted: name, model, stage, t0, mp, stages_done
        self.mode = "idle"  # idle | loading | busy | download | done | error
        self.dl = (0, 1)
        self.batch_t0 = None
        self.last_error = ""

        self.columnconfigure(1, weight=1)
        px = int(round(16 * float(self.tk.call("tk", "scaling")) / 1.333))  # 16 px at 100% display scale
        self.faint = "#aaa"
        self.light = tk.Canvas(self, width=px, height=px, highlightthickness=0, bd=0)
        self.dot = self.light.create_oval(1, 1, px - 1, px - 1, fill=LIGHT["idle"], outline="")
        self.light.grid(row=0, column=0, sticky="w", padx=(0, px // 2))
        self.head = ttk.Label(self, text="Ready - drop or choose pictures to load", font=("Segoe UI", 10, "bold"))
        self.head.grid(row=0, column=1, sticky="w")
        self.pct = ttk.Label(self, text="", font=("Segoe UI", 16, "bold"), width=5, anchor="e")
        self.pct.grid(row=0, column=2, rowspan=2, sticky="e")
        self.step = ttk.Label(self, text="")
        self.step.grid(row=1, column=0, columnspan=2, sticky="w", pady=(2, 4))
        ttk.Label(self, text="This picture").grid(row=2, column=0, columnspan=2, sticky="w")
        self.bar_pic = ttk.Progressbar(self, maximum=1000)
        self.bar_pic.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(1, 4))
        self.all_label = ttk.Label(self, text="All pictures")
        self.all_label.grid(row=4, column=0, columnspan=2, sticky="w")
        self.bar_all = ttk.Progressbar(self, maximum=1000)
        self.bar_all.grid(row=5, column=0, columnspan=3, sticky="ew", pady=(1, 4))
        self.detail = ttk.Label(self, text="")
        self.detail.grid(row=6, column=0, columnspan=2, sticky="w")
        self.open_btn = ttk.Button(self, text="Open folder", command=open_folder, state="disabled")
        self.open_btn.grid(row=6, column=2, sticky="e")

    def restyle(self, colors):
        """After a light/dark switch."""
        self.light.config(bg=colors["bg"])
        self.step.config(foreground=colors["muted"])
        self.detail.config(foreground=colors["muted"])
        self.faint = colors["faint"]

    def attach_taskbar(self, hwnd):
        self.taskbar = Taskbar(hwnd)

    # events from the app
    def queued(self, n):
        if not self.pending:
            self.total = self.done = self.failed = 0
            self.batch_t0 = time.time()
            self.last_error = ""
        self.total += n
        self.pending += n
        if self.mode in ("idle", "done", "error"):
            self.mode = "busy"
            self.head.config(text="Starting…")

    def loaded(self, n):
        """Pictures loaded, waiting for Convert."""
        if self.pending:
            return  # a conversion is running; its status stays
        self.mode = "idle"
        self.total = self.done = self.failed = 0
        self.cur = None
        if n:
            self.head.config(text="%d picture%s in the list" % (n, "" if n == 1 else "s"))
            self.step.config(text="Choose the settings, then press Convert (or Enter)")
        else:
            self.head.config(text="Ready - drop or choose pictures to load")
            self.step.config(text="")
        self.detail.config(text="")
        self.pct.config(text="")
        self.bar_pic.config(value=0)
        self.bar_all.config(value=0)

    def download_queued(self):
        self.queued(1)

    def loading(self, model_name):
        self.mode = "loading"
        self.step.config(text="Loading the %s depth model…" % model_name)

    def start(self, path, model):
        self.mode = "busy"
        self.cur = dict(name=os.path.basename(path), model=model, stage=None, t0=time.time(), mp=None, spent={})
        self.head.config(text="Converting %d of %d:  %s" % (self.done + self.failed + 1, self.total, self.cur["name"]))

    def stage(self, name, mp, t):
        c = self.cur
        if not c:
            return
        if c["stage"]:
            c["spent"][c["stage"]] = t - c["t0"]
            self.timing.learn(c["model"], c["stage"], t - c["t0"], c["mp"] or mp)
        else:  # stages skipped because the picture and its depth were cached
            for s in ORDER[:ORDER.index(name)]:
                c["spent"][s] = 0.0
            if name != "read":
                c["cached"] = True
        c.update(stage=name, t0=t, mp=mp or c["mp"])
        self.step.config(text=STAGE_TEXT[name] + "…" + ("  (depth reused)" if c.get("cached") else ""))

    def saved(self, out, seconds):
        c = self.cur
        if c and c["stage"]:
            self.timing.learn(c["model"], c["stage"], time.time() - c["t0"], c["mp"])
        self.done += 1
        self.cur = None
        self.open_btn.config(state="normal")
        self.last_saved = "Saved %s in %s" % (os.path.basename(out), _fmt_secs(seconds) if seconds >= 1
                                               else "%.1f s" % seconds)

    def error(self, msg):
        self.failed += 1
        self.cur = None
        self.last_error = msg

    def download(self, done, size):
        self.mode = "download"
        self.dl = (done, size)
        self.head.config(text="Downloading the depth model")
        self.step.config(text="%d of %d MB" % (done >> 20, size >> 20))

    def download_done(self):
        self.done += 1
        self.mode = "busy"

    def finished(self):
        self.pending = max(0, self.pending - 1)
        if self.pending:
            return
        self.cur = None
        took = time.time() - (self.batch_t0 or time.time())
        if self.failed:
            self.mode = "error"
            self.head.config(text="Done, %d of %d failed" % (self.failed, self.total))
            self.step.config(text=self.last_error[:120])
        else:
            self.mode = "done"
            self.head.config(text="All done")
            self.step.config(text=getattr(self, "last_saved", ""))
        self.detail.config(text="%d converted in %s" % (self.done, _fmt_secs(took)) if self.done else "")

    # the clock: called every 100 ms
    def _picture_frac(self):
        c = self.cur
        if not c or not c["stage"]:
            return 0.0, None
        exp = {s: c["spent"][s] if s in c["spent"] else self.timing.expected(c["model"], s, c["mp"])
               for s in ORDER}
        i = ORDER.index(c["stage"])
        before = sum(exp[s] for s in ORDER[:i])
        el = time.time() - c["t0"]
        now = min(el, 0.95 * exp[c["stage"]])
        total = max(sum(exp.values()), 1e-3)
        left =max(0.0, total - before - el) if el < exp[c["stage"]] else sum(exp[s] for s in ORDER[i + 1:]) + 0.2
        return (before + now) / total, (left, total)

    def tick(self):
        busy = self.mode in ("busy", "loading", "download")
        blink = busy and int(time.time() * 2) % 2
        color = LIGHT["busy2"] if blink else LIGHT["busy"] if busy else LIGHT[self.mode] if self.mode in LIGHT else LIGHT["idle"]
        self.light.itemconfig(self.dot, fill=color)
        multi = self.total > 1
        self.all_label.config(foreground="" if multi else self.faint)

        if self.mode == "download":
            f = self.dl[0] / max(self.dl[1], 1)
            self.bar_pic.config(mode="determinate", value=f * 1000)
            self.bar_all.config(value=f * 1000 if not multi else (self.done + f) / self.total * 1000)
            self.pct.config(text="%d%%" % (f * 100))
            self._taskbar(Taskbar.NORMAL, f)
            return
        if self.mode == "loading":
            if str(self.bar_pic.cget("mode")) != "indeterminate":
                self.bar_pic.config(mode="indeterminate")
                self.bar_pic.start(15)
            self._taskbar(Taskbar.INDETERMINATE)
            return
        if str(self.bar_pic.cget("mode")) == "indeterminate":
            self.bar_pic.stop()
            self.bar_pic.config(mode="determinate")

        if self.mode == "busy":
            pf, est = self._picture_frac()
            finished = self.done + self.failed
            overall = (finished + pf) / max(self.total, 1)
            self.bar_pic.config(value=pf * 1000)
            self.bar_all.config(value=overall * 1000)
            self.pct.config(text="%d%%" % (overall * 100))
            parts = ["%d of %d done" % (finished, self.total)]
            if self.failed:
                parts.append("%d failed" % self.failed)
            if est:
                left = est[0] + max(0, self.pending - 1) * est[1]
                if left >= 1.5:
                    parts.append("about %s left" % _fmt_secs(left))
            self.detail.config(text="  ·  ".join(parts))
            self._taskbar(Taskbar.ERROR if self.failed else Taskbar.NORMAL, overall)
        elif self.mode in ("done", "error"):
            self.bar_pic.config(value=1000)
            self.bar_all.config(value=1000)
            self.pct.config(text="100%" if self.mode == "done" else "")
            self._taskbar(Taskbar.NOPROGRESS)
        else:
            self._taskbar(Taskbar.NOPROGRESS)

    def _taskbar(self, state, frac=None):
        key = (state, None if frac is None else int(frac * 200))
        if self.taskbar and key != getattr(self, "_tb_last", None):
            self._tb_last = key
            self.taskbar.set(state, frac)
