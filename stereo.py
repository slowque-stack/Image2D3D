"""
2D picture + depth map -> two eye views -> one of the 3D layouts, and reading/writing files.

The view synthesis is occlusion-aware: for every output pixel the nearest surface that lands
there wins, and the gaps that open up behind foreground edges are filled from the background
side, so edges do not smear.
"""

import os

import cv2
import numpy as np
from PIL import Image, ImageOps

# key, menu name, file name tag
FORMATS = [
    ("sbs", "Side-by-side (full width)", "_SBS"),
    ("hsbs", "Side-by-side (half width)", "_HSBS"),
    ("sbs_rl", "Side-by-side crossed (R | L)", "_crossed"),
    ("tb", "Top-bottom (full height)", "_TB"),
    ("htb", "Top-bottom (half height)", "_HTB"),
    ("anaglyph", "Anaglyph red-cyan", "_anaglyph"),
    ("rgbd", "Image | depth map", "_RGBD"),
]
FORMAT_NAMES = {k: n for k, n, _ in FORMATS}
FORMAT_TAGS = {k: t for k, _, t in FORMATS}
FILE_TYPES = [(".jpg", "JPG"), (".png", "PNG"), (".bmp", "BMP"), (".mpo", "MPO (stereo photo)")]
IN_EXT = {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".tif", ".tiff", ".gif", ".jfif"}


# ---- view synthesis --------------------------------------------------------------------
def _shifted(d, off):
    """Depth rows sampled `off` grid pixels to the right of each pixel (linear, edge-clamped)."""
    gw = d.shape[1]
    i = int(np.floor(off))
    f = np.float32(off - i)
    j = np.arange(gw) + i
    a = d[:, np.clip(j, 0, gw - 1)]
    return a if f == 0 else a * (1 - f) + d[:, np.clip(j + 1, 0, gw - 1)] * f


def _source_offsets(d, k, focus, img_w):
    """For each output pixel of each eye, how far (uv) to the source pixel that lands there.
    The search samples depth at the same offsets for every pixel, so each shifted depth row is
    computed once and shared by both eyes."""
    gh, gw = d.shape
    reach = float(k) * max(focus, 1.0 - focus) + 1e-6
    n = int(min(128, max(8, np.ceil(2.0 * reach * gw))))  # about one grid pixel per step
    stp = 2.0 * reach / n
    edge = 3.0 / img_w
    big_step = np.float32(2.0 * stp / k) if k > 0 else np.float32(np.inf)  # |pd - cd| above this: an edge
    eyes = []
    pd0 = _shifted(d, -reach * gw)
    for sgn in (1.0, -1.0):
        ks = np.float32(sgn * k)
        eyes.append(dict(ks=ks, pe=np.float32(-reach) + ks * (pd0 - focus),
                         best=np.full((gh, gw), -1.0, np.float32), off=np.zeros((gh, gw), np.float32)))
    pd = pd0
    for i in range(1, n + 1):
        o = -reach + stp * i
        cd = _shifted(d, o * gw)
        rank = np.minimum(pd, cd)
        is_edge = np.abs(pd - cd) > big_step
        x_edge = np.where(pd < cd, np.float32(o - stp - edge), np.float32(o + edge))
        for e in eyes:
            ce = np.float32(o) + e["ks"] * (cd - focus)
            pe = e["pe"]
            upd = (pe * ce <= 0.0) & (rank > e["best"])
            if upd.any():
                np.copyto(e["best"], rank, where=upd)
                den = pe - ce
                den[den == 0.0] = 1.0
                x = np.float32(o - stp) + np.float32(stp) * (pe / den)
                np.copyto(e["off"], np.where(is_edge, x_edge, x), where=upd)
            e["pe"] = ce
        pd = cd
    return [e["off"] for e in eyes]


def synthesize(img, dep, strength, focus, grid_w=1280):
    """Image + uint16 depth (white = near) -> (left, right), same size as the image.
    strength: total parallax in % of the width; focus: depth (0..1) that stays on the screen."""
    h, w = img.shape[:2]
    k = np.float32(0.5 * strength / 100.0)
    gw = min(w, grid_w)
    gh = max(1, int(round(h * gw / w)))
    d = cv2.resize(dep.astype(np.float32) / 65535.0, (gw, gh), interpolation=cv2.INTER_AREA)
    map_y = np.ascontiguousarray(np.broadcast_to(np.arange(h, dtype=np.float32)[:, None], (h, w)))
    x = np.broadcast_to(np.arange(w, dtype=np.float32)[None], (h, w))
    out = []
    for off in _source_offsets(d, k, float(focus), w):
        map_x = x + cv2.resize(off * w, (w, h), interpolation=cv2.INTER_LINEAR)
        out.append(cv2.remap(img, map_x, map_y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE))
    return out[0], out[1]


# ---- layouts ---------------------------------------------------------------------------
# Dubois least-squares red-cyan anaglyph matrices
_ANA_L = np.float32([[0.456, 0.500, 0.176], [-0.040, -0.038, -0.016], [-0.015, -0.021, -0.005]])
_ANA_R = np.float32([[-0.043, -0.088, -0.002], [0.378, 0.734, -0.018], [-0.072, -0.113, 1.226]])


def _half(img, axis):
    h, w = img.shape[:2]
    size = (max(1, w // 2), h) if axis == 1 else (w, max(1, h // 2))
    return cv2.resize(img, size, interpolation=cv2.INTER_AREA)


def compose(fmt, img, dep, left, right):
    """The single picture for layout `fmt` (RGB uint8)."""
    if fmt == "sbs":
        return np.hstack([left, right])
    if fmt == "hsbs":
        return np.hstack([_half(left, 1), _half(right, 1)])
    if fmt == "sbs_rl":
        return np.hstack([right, left])
    if fmt == "tb":
        return np.vstack([left, right])
    if fmt == "htb":
        return np.vstack([_half(left, 0), _half(right, 0)])
    if fmt == "anaglyph":
        a = cv2.transform(left.astype(np.float32), _ANA_L) + cv2.transform(right.astype(np.float32), _ANA_R)
        return np.clip(a, 0, 255).astype(np.uint8)
    if fmt == "rgbd":
        g = (dep >> 8).astype(np.uint8)
        return np.hstack([img, np.dstack([g, g, g])])
    raise ValueError("unknown format: %s" % fmt)


# ---- 16:9 canvas ------------------------------------------------------------------------
def canvas_size(w, h, aspect=(16, 9)):
    """(width, height) of the smallest 16:9 canvas that holds a w x h picture."""
    aw, ah = aspect
    if w * ah >= h * aw:  # as wide as 16:9 or wider: width fixed, bars top and bottom
        return w, -(-w * ah // aw)
    return -(-h * aw // ah), h  # taller (portrait, square, 4:3...): height fixed, bars left and right


def fit_canvas(img, dep=None, aspect=(16, 9), size=None):
    """Centre the picture on the smallest 16:9 canvas that holds it: the longer side of the
    picture sets the canvas size, so nothing is cropped or scaled. The bars are black and
    sit at the far depth, so the picture reads as a window on the 3D screen.
    size: (width, height) of the canvas instead, when the picture was scaled for it.
    dep may be None (for a preview): then None comes back for it."""
    h, w = img.shape[:2]
    cw, ch = size or canvas_size(w, h, aspect)
    if (cw, ch) == (w, h):
        return img, dep
    x, y = (cw - w) // 2, (ch - h) // 2
    canvas = np.zeros((ch, cw, 3), np.uint8)
    canvas[y:y + h, x:x + w] = img
    if dep is None:
        return canvas, None
    dcanvas = np.zeros((ch, cw), dep.dtype)
    dcanvas[y:y + h, x:x + w] = dep
    return canvas, dcanvas


# ---- output size -----------------------------------------------------------------------
MAX_SIDE = 16384


def output_size(w, h, canvas=True, size=None):
    """(width, height) of the 2D picture the 3D views are made from, for a w x h picture: the
    picture, or its 16:9 canvas, scaled so that one side is as asked and the other keeps the
    shape. size: ("w", pixels) or ("h", pixels); None or 0 pixels keeps the size it has."""
    cw, ch = canvas_size(w, h) if canvas else (w, h)
    if not size or not size[1]:
        return cw, ch
    by, n = size
    n = max(16, min(MAX_SIDE, int(n)))
    if canvas:  # exactly 16:9, not the canvas's own rounding
        cw, ch = 16, 9
    if by == "w":
        return n, max(1, min(MAX_SIDE, int(round(ch * n / cw))))
    return max(1, min(MAX_SIDE, int(round(cw * n / ch)))), n


def fit_size(img, dep, canvas=True, size=None):
    """The picture (and depth map) at the output size: scaled, then on its 16:9 canvas if
    `canvas`. The picture itself is scaled, not the canvas, so the bars stay clean."""
    h, w = img.shape[:2]
    W, H = output_size(w, h, canvas, size)
    if canvas:
        cw, ch = canvas_size(w, h)
        s = min(W / cw, H / ch)
        pw, ph = max(1, min(W, int(round(w * s)))), max(1, min(H, int(round(h * s))))
    else:
        s, pw, ph = W / w, W, H
    if (pw, ph) != (w, h):
        img = cv2.resize(img, (pw, ph), interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_CUBIC)
        dep = cv2.resize(dep, (pw, ph), interpolation=cv2.INTER_LINEAR)
    if canvas:
        img, dep = fit_canvas(img, dep, size=(W, H))
    return img, dep


# ---- files -----------------------------------------------------------------------------
def read_image(path):
    """Any picture -> RGB uint8, EXIF rotation applied (first frame of animations)."""
    from PIL import UnidentifiedImageError
    try:
        im = Image.open(path)
    except UnidentifiedImageError:
        raise RuntimeError("not a picture this app can read (damaged, or another kind of file)") from None
    with im:
        im = ImageOps.exif_transpose(im)
        if im.mode in ("RGBA", "LA", "P") and ("transparency" in im.info or im.mode != "P"):
            im = im.convert("RGBA")
            bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
            im = Image.alpha_composite(bg, im)
        return np.asarray(im.convert("RGB")).copy()


def save(path, arr, quality=95):
    ext = os.path.splitext(path)[1].lower()
    params = [cv2.IMWRITE_JPEG_QUALITY, int(quality)] if ext in (".jpg", ".jpeg") else []
    ok, buf = cv2.imencode(ext, cv2.cvtColor(arr, cv2.COLOR_RGB2BGR), params)
    if not ok:
        raise RuntimeError("could not encode %s" % os.path.basename(path))
    buf.tofile(path)  # works with non-ASCII paths


def save_mpo(path, left, right, quality=95):
    Image.fromarray(left).save(path, format="MPO", save_all=True, append_images=[Image.fromarray(right)],
                               quality=int(quality))


def output_path(src, fmt, ext, out_dir=None):
    """Next to the source (or in out_dir), tagged with the format; never overwrites."""
    stem = os.path.splitext(os.path.basename(src))[0]
    tag = "_3D" if ext == ".mpo" else FORMAT_TAGS[fmt]
    base = os.path.join(out_dir or os.path.dirname(os.path.abspath(src)), stem + tag)
    p, n = base + ext, 2
    while os.path.exists(p):
        p, n = "%s (%d)%s" % (base, n, ext), n + 1
    return p


STAGES = ("read", "depth", "views", "save")


def convert(path, estimator, fmt, ext, strength=3.0, focus=0.5, quality=95, out_dir=None, swap=False,
            stage=None, picture=None, cache=None, canvas=True, size=None):
    """One 2D picture -> its 3D file. Returns the output path.
    swap: exchange the two eye views (left <-> right, top <-> bottom, anaglyph colours, MPO order).
    stage(name, megapixels) is called as each of STAGES it runs starts (megapixels None before
    reading); picture(rgb) gets the 2D picture. cache (get(key) / put(key, value)) keeps the
    picture and its depth map, so converting it again with other settings skips read and depth.
    canvas: place the picture on a 16:9 canvas (black bars) before making the 3D views.
    size: ("w", pixels) or ("h", pixels) to scale the 2D picture (its canvas, with canvas on)
    to that width or height first, the other side following; None keeps its own size."""
    stage = stage or (lambda name, mp: None)
    st = os.stat(path)
    key = (os.path.abspath(path), st.st_mtime_ns, st.st_size, estimator.path)
    hit = cache.get(key) if cache is not None else None
    if hit:
        img, dep = hit
        if picture:
            picture(img)
    else:
        stage("read", None)
        img = read_image(path)
        if picture:
            picture(img)
        stage("depth", img.shape[0] * img.shape[1] / 1e6)
        dep = estimator.depth(img)
        if cache is not None:
            cache.put(key, (img, dep))
    img, dep = fit_size(img, dep, canvas, size)
    mp = img.shape[0] * img.shape[1] / 1e6
    stage("views", mp)
    left, right = synthesize(img, dep, strength, focus)
    if swap:
        left, right = right, left
    stage("save", mp)
    out = output_path(path, fmt, ext, out_dir)
    if ext == ".mpo":
        save_mpo(out, left, right, quality)
    else:
        save(out, compose(fmt, img, dep, left, right), quality)
    return out
