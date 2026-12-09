"""
The batch list: the pictures the Convert button converts, added as files or whole folders
(optionally with their subfolders), each row showing its status and output file.

Pictures added from a folder are saved in a "3D" subfolder of that folder (or, with an output
folder chosen, in that folder), keeping the subfolder layout. Pictures added one by one are
saved next to themselves (or in the output folder).
"""

import os
import tkinter as tk
from tkinter import ttk

import stereo

OUT_SUBDIR = "3D"
_TAGS = tuple(t.lower() for t in list(stereo.FORMAT_TAGS.values()) + ["_3D"])


def _is_picture(path):
    stem, ext = os.path.splitext(os.path.basename(path))
    return ext.lower() in stereo.IN_EXT and not stem.lower().endswith(_TAGS)


def scan(paths, subfolders):
    """Files and folders -> [(picture, folder root or None)]. In folders, files this app wrote
    (tagged names, and "3D" output folders) are left out."""
    out = []
    for p in paths:
        p = os.path.normpath(p)
        if os.path.isdir(p):
            if subfolders:
                for d, dirs, files in os.walk(p):
                    dirs[:] = sorted((x for x in dirs if x.lower() != OUT_SUBDIR.lower()), key=str.lower)
                    out += [(os.path.join(d, f), p) for f in sorted(files, key=str.lower)
                            if _is_picture(f)]
            else:
                out += [(os.path.join(p, f), p) for f in sorted(os.listdir(p), key=str.lower)
                        if os.path.isfile(os.path.join(p, f)) and _is_picture(f)]
        elif os.path.isfile(p):
            out.append((p, None))
    return out


def out_dir_for(path, root, out_dir):
    """Where a picture's 3D file goes (None: next to the picture)."""
    if root:
        rel = os.path.relpath(os.path.dirname(path), root)
        return os.path.normpath(os.path.join(out_dir or os.path.join(root, OUT_SUBDIR), rel))
    return out_dir or None


class BatchList(ttk.Frame):
    def __init__(self, parent, add_files, add_folder, on_select, on_change, subfolders=True, rows=6):
        super().__init__(parent)
        self.items = {}  # iid -> (path, root)
        self.on_change = on_change
        self.locked = False
        self.columnconfigure(0, weight=1)

        bar = ttk.Frame(self)
        bar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 3))
        ttk.Button(bar, text="Add pictures…", command=add_files).pack(side="left")
        ttk.Button(bar, text="Add folder…", command=add_folder).pack(side="left", padx=(4, 0))
        self.subfolders = tk.BooleanVar(value=subfolders)
        ttk.Checkbutton(bar, text="Include subfolders", variable=self.subfolders).pack(side="left", padx=(8, 0))
        self.clear_btn = ttk.Button(bar, text="Clear", command=self.clear)
        self.clear_btn.pack(side="right")
        self.remove_btn = ttk.Button(bar, text="Remove", command=self.remove_selected)
        self.remove_btn.pack(side="right", padx=(0, 4))

        cols = ("folder", "status", "output")
        self.tree = ttk.Treeview(self, columns=cols, height=rows, selectmode="extended")
        self.tree.heading("#0", text="Picture", anchor="w")
        self.tree.heading("folder", text="Folder", anchor="w")
        self.tree.heading("status", text="Status", anchor="w")
        self.tree.heading("output", text="Saved as", anchor="w")
        scale = float(self.tk.call("tk", "scaling")) / 1.333
        for c, w in (("#0", 150), ("folder", 90), ("status", 80), ("output", 160)):
            self.tree.column(c, width=int(w * scale), minwidth=int(50 * scale), stretch=True)
        sb = ttk.Scrollbar(self, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.grid(row=1, column=0, sticky="nsew")
        sb.grid(row=1, column=1, sticky="ns")
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._selected(on_select))
        self.tree.bind("<Delete>", lambda e: self.remove_selected())

    def restyle(self, colors):
        """After a light/dark switch: row height (a per-theme style) and the status colors."""
        # ttk's Treeview doesn't scale its row height with the display; size rows from the font
        import tkinter.font as tkfont
        line = tkfont.nametofont("TkDefaultFont").metrics("linespace")
        ttk.Style(self).configure("Treeview", rowheight=line + max(4, line // 3))
        for tag in ("done", "failed", "busy", "waiting"):
            self.tree.tag_configure(tag, foreground=colors[tag])

    # contents
    def add(self, paths):
        """Add files and folders; returns how many pictures were new."""
        have = {os.path.normcase(p) for p, _ in self.items.values()}
        n = 0
        for path, root in scan(paths, self.subfolders.get()):
            key = os.path.normcase(path)
            if key in have:
                continue
            have.add(key)
            if root:  # the dropped folder's name, plus the subfolder inside it
                rel = os.path.relpath(os.path.dirname(path), root)
                folder = os.path.basename(root) if rel == "." else os.path.join(os.path.basename(root), rel)
            else:
                folder = os.path.basename(os.path.dirname(path))
            iid = self.tree.insert("", "end", text=os.path.basename(path),
                                   values=(folder, "Waiting", ""), tags=("waiting",))
            self.items[iid] = (path, root)
            n += 1
        if n:
            self.on_change()
        return n

    def remove_selected(self):
        if self.locked:
            return
        sel = self.tree.selection()
        for iid in sel:
            self.tree.delete(iid)
            self.items.pop(iid, None)
        if sel:
            self.on_change()

    def clear(self):
        if self.locked:
            return
        self.tree.delete(*self.tree.get_children())
        self.items.clear()
        self.on_change()

    def jobs(self):
        """[(iid, path, root)] in list order."""
        return [(iid, *self.items[iid]) for iid in self.tree.get_children()]

    def paths(self):
        return [self.items[iid][0] for iid in self.tree.get_children()]

    def __len__(self):
        return len(self.items)

    # status of a row
    def set_status(self, iid, status, text, output=""):
        if self.tree.exists(iid):
            self.tree.item(iid, values=(self.tree.set(iid, "folder"), text, output), tags=(status,))
            if status == "busy":
                self.tree.see(iid)

    def lock(self, busy):
        """While converting, the list can't be edited."""
        self.locked = busy
        st = "disabled" if busy else "normal"
        self.remove_btn.config(state=st)
        self.clear_btn.config(state=st)

    def _selected(self, on_select):
        sel = self.tree.selection()
        if len(sel) == 1 and sel[0] in self.items:
            on_select(self.items[sel[0]][0])
