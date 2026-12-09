"""
Light or dark, as Windows is set ("Choose your app mode"), switched live when that changes.

Light keeps the native "vista" look. Dark is ttk's "clam" theme recolored, with a dark title bar.
Plain tk widgets and the colors the app sets itself read the palette from `colors`.
"""

import ctypes
import tkinter as tk
import winreg
from tkinter import ttk

LIGHT = dict(mode="light", bg="SystemButtonFace", fg="SystemButtonText", muted="#555", faint="#aaa",
             field="SystemWindow", field_fg="SystemWindowText", sel="SystemHighlight", sel_fg="SystemHighlightText",
             done="#1e7e34", failed="#c62828", busy="#1a5fb4", waiting="#555")
DARK = dict(mode="dark", bg="#202020", fg="#e8e8e8", muted="#a8a8a8", faint="#666", field="#2b2b2b",
            field_fg="#e8e8e8", sel="#2b5f9e", sel_fg="#ffffff", button="#333333", hover="#3d3d3d",
            pressed="#474747", border="#454545", disabled="#777", accent="#4c9aff", trough="#2b2b2b",
            done="#5cc27a", failed="#ff6b6b", busy="#6aa8ff", waiting="#a8a8a8")

colors = dict(LIGHT)
_light_theme = None


def system_mode():
    """'dark' or 'light', from the Windows app mode setting (light when unknown)."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return "light" if winreg.QueryValueEx(k, "AppsUseLightTheme")[0] else "dark"
    except OSError:
        return "light"


def _title_bar(root, dark):
    """Dark or light title bar (Windows 10 2004 and later; attribute 19 before that)."""
    try:
        hwnd = int(root.wm_frame(), 16)
        v = ctypes.c_int(1 if dark else 0)
        for attr in (20, 19):
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), ctypes.sizeof(v)) == 0:
                break
        # the frame repaints on the next activation; nudge it now
        ctypes.windll.user32.SetWindowPos(hwnd, None, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0004 | 0x0020)
    except (OSError, ValueError, tk.TclError):
        pass


def _dark_styles(st, c):
    st.theme_use("clam")
    k = float(st.tk.call("tk", "scaling")) / 1.333  # clam draws its parts in fixed pixels: scale them
    px = lambda n: max(1, int(round(n * k)))
    st.configure(".", background=c["bg"], foreground=c["fg"], fieldbackground=c["field"],
                 bordercolor=c["border"], darkcolor=c["bg"], lightcolor=c["bg"], troughcolor=c["trough"],
                 selectbackground=c["sel"], selectforeground=c["sel_fg"], insertcolor=c["fg"],
                 arrowcolor=c["fg"], focuscolor=c["accent"])
    st.map(".", foreground=[("disabled", c["disabled"])], background=[("disabled", c["bg"])])
    st.configure("TButton", background=c["button"], lightcolor=c["button"], darkcolor=c["button"],
                 bordercolor=c["border"], focusthickness=1)
    st.map("TButton", background=[("disabled", c["bg"]), ("pressed", c["pressed"]), ("active", c["hover"])],
           lightcolor=[("pressed", c["pressed"]), ("active", c["hover"])],
           darkcolor=[("pressed", c["pressed"]), ("active", c["hover"])],
           foreground=[("disabled", c["disabled"])])
    st.configure("TCheckbutton", indicatorbackground=c["field"], indicatorforeground=c["fg"],
                 upperbordercolor=c["disabled"], lowerbordercolor=c["disabled"], indicatorsize=px(13),
                 indicatormargin=(px(1), px(1), px(5), px(1)))
    st.map("TCheckbutton", background=[("active", c["bg"])],
           indicatorbackground=[("disabled", c["bg"]), ("pressed", c["hover"])],
           foreground=[("disabled", c["disabled"])])
    st.configure("TCombobox", background=c["button"], fieldbackground=c["field"], foreground=c["fg"],
                 arrowcolor=c["fg"], lightcolor=c["field"], darkcolor=c["field"], arrowsize=px(14))
    st.map("TCombobox", fieldbackground=[("disabled", c["bg"]), ("readonly", c["field"])],
           foreground=[("disabled", c["disabled"]), ("readonly", c["fg"])],
           background=[("active", c["hover"]), ("pressed", c["pressed"])],
           selectbackground=[("readonly", c["field"])], selectforeground=[("readonly", c["fg"])],
           arrowcolor=[("disabled", c["disabled"])])
    st.configure("Muted.TLabel", foreground=c["muted"])
    st.configure("TEntry", fieldbackground=c["field"], foreground=c["fg"], insertcolor=c["fg"],
                 lightcolor=c["field"], darkcolor=c["field"], bordercolor=c["border"],
                 selectbackground=c["sel"], selectforeground=c["sel_fg"])
    st.map("TEntry", fieldbackground=[("disabled", c["bg"])], foreground=[("disabled", c["disabled"])],
           lightcolor=[("focus", c["accent"])], bordercolor=[("focus", c["accent"])])
    st.configure("Horizontal.TScale", background=c["accent"], troughcolor=c["trough"], bordercolor=c["border"],
                 lightcolor=c["accent"], darkcolor=c["accent"], sliderlength=px(12), sliderthickness=px(18),
                 gripcount=0)
    st.map("Horizontal.TScale", background=[("active", c["sel_fg"])])
    st.configure("Horizontal.TProgressbar", background=c["accent"], troughcolor=c["trough"],
                 lightcolor=c["accent"], darkcolor=c["accent"], bordercolor=c["border"])
    st.configure("Treeview", background=c["field"], fieldbackground=c["field"], foreground=c["fg"],
                 bordercolor=c["border"], lightcolor=c["field"], darkcolor=c["field"])
    st.map("Treeview", background=[("selected", c["sel"])], foreground=[("selected", c["sel_fg"])])
    st.configure("Treeview.Heading", background=c["button"], foreground=c["fg"], bordercolor=c["border"],
                 lightcolor=c["button"], darkcolor=c["button"])
    st.map("Treeview.Heading", background=[("active", c["hover"])])
    st.configure("TScrollbar", background=c["button"], troughcolor=c["bg"], bordercolor=c["bg"],
                 arrowcolor=c["fg"], lightcolor=c["button"], darkcolor=c["button"], arrowsize=px(14))
    st.map("TScrollbar", background=[("pressed", c["pressed"]), ("active", c["hover"])])
    st.configure("TLabelframe", background=c["bg"], bordercolor=c["border"], lightcolor=c["bg"],
                 darkcolor=c["bg"])
    st.configure("TLabelframe.Label", background=c["bg"], foreground=c["fg"])


def _popdowns(root, c):
    """Colors for combobox drop-down lists: new ones through the option database, open ones directly."""
    for opt, key in (("background", "field"), ("foreground", "field_fg"),
                     ("selectBackground", "sel"), ("selectForeground", "sel_fg")):
        root.option_add("*TCombobox*Listbox." + opt, c[key], "interactive")

    def walk(w):
        for ch in w.winfo_children():
            if isinstance(ch, ttk.Combobox):
                try:
                    pd = root.tk.call("ttk::combobox::PopdownWindow", str(ch))
                    root.tk.call(pd + ".f.l", "configure", "-background", c["field"], "-foreground",
                                 c["field_fg"], "-selectbackground", c["sel"], "-selectforeground", c["sel_fg"])
                except tk.TclError:
                    pass
            walk(ch)
    walk(root)


def apply(root, mode):
    """Switch the window to 'light' or 'dark'; returns the palette now in `colors`."""
    global _light_theme
    st = ttk.Style(root)
    if _light_theme is None:
        _light_theme = st.theme_use()  # the native theme Tk picked ("vista")
    colors.clear()
    colors.update(DARK if mode == "dark" else LIGHT)
    if mode == "dark":
        _dark_styles(st, colors)
    else:
        st.theme_use(_light_theme)
    root.configure(background=colors["bg"])
    _popdowns(root, colors)
    _title_bar(root, mode == "dark")
    return colors
