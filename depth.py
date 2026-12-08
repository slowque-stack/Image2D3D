"""
Monocular depth on the CPU: Depth Anything V2 (Small or Large) through ONNX Runtime.

Small ships with the app (Apache-2.0). Large (CC-BY-NC-4.0, non-commercial use only) is
downloaded from Hugging Face the first time it is chosen and checked against its SHA-256.
Output convention: white = near.
"""

import hashlib
import os
import threading
import urllib.request

import cv2
import numpy as np
import onnxruntime as ort

MEAN = np.array([0.485, 0.456, 0.406], np.float32)
STD = np.array([0.229, 0.224, 0.225], np.float32)

_HF = "https://huggingface.co/onnx-community/%s/resolve/main/onnx/model.onnx"
# key: (menu name, file name, url, size, sha256)
MODELS = {
    "small": ("Small (fast, Apache-2.0)", "depth_anything_v2_small.onnx", _HF % "depth-anything-v2-small",
              99060839, "afb6a5c28f3b6bf1618c6e43f02073ef9dfdc70e937502d51603e57b0a1df10c"),
    "large": ("Large (finer, non-commercial)", "depth_anything_v2_large.onnx", _HF % "depth-anything-v2-large",
              1336922232, "a93aa89b5e92e30e0afbe0f7c3ec692b35cfca791ae9004a190fb0ca2010e905"),
}

ort.set_default_logger_severity(3)


def _shape(h, w, short=518, max_long=1036):
    """Model input size: short side `short`, aspect kept, long side capped, both multiples of 14."""
    s = short / min(h, w)
    if max(h, w) * s > max_long:
        s = max_long / max(h, w)
    return max(14, int(round(h * s / 14)) * 14), max(14, int(round(w * s / 14)) * 14)


def model_path(key, dirs):
    """The model file in the first of `dirs` that has it, else None."""
    name = MODELS[key][1]
    for d in dirs:
        p = os.path.join(d, name)
        if os.path.isfile(p):
            return p
    return None


def download(key, dest_dir, progress=None):
    """Download model `key` into dest_dir, verifying size and SHA-256. progress(done, total)."""
    _, name, url, size, sha = MODELS[key]
    os.makedirs(dest_dir, exist_ok=True)
    final = os.path.join(dest_dir, name)
    part = final + ".part"
    h = hashlib.sha256()
    done = 0
    req = urllib.request.Request(url, headers={"User-Agent": "Image2D3D"})
    with urllib.request.urlopen(req, timeout=60) as r, open(part, "wb") as f:
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
            h.update(chunk)
            done += len(chunk)
            if progress:
                progress(done, size)
    if done != size or h.hexdigest() != sha:
        os.remove(part)
        raise RuntimeError("download of %s failed its integrity check" % name)
    os.replace(part, final)
    return final


class DepthEstimator:
    def __init__(self, path):
        self.path = path
        so = ort.SessionOptions()
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self.session = ort.InferenceSession(path, so, providers=["CPUExecutionProvider"])
        self.input = self.session.get_inputs()[0].name
        self.lock = threading.Lock()

    def predict(self, rgb):
        """RGB uint8 (H, W, 3) -> relative inverse depth float32 at model resolution (bigger = nearer)."""
        h, w = _shape(rgb.shape[0], rgb.shape[1])
        x = cv2.resize(rgb, (w, h), interpolation=cv2.INTER_AREA if w < rgb.shape[1] else cv2.INTER_CUBIC)
        x = (x.astype(np.float32) / 255.0 - MEAN) / STD
        x = np.ascontiguousarray(x.transpose(2, 0, 1)[None])
        with self.lock:
            return self.session.run(None, {self.input: x})[0][0]

    def depth(self, rgb):
        """uint16 depth map (white = near) the size of the image."""
        d = self.predict(rgb)
        lo, hi = np.percentile(d, (1.0, 99.5))
        d = np.clip((d - lo) / max(hi - lo, 1e-6), 0.0, 1.0)
        d = cv2.resize(d, (rgb.shape[1], rgb.shape[0]), interpolation=cv2.INTER_LINEAR)
        return np.ascontiguousarray((d * 65535.0 + 0.5).astype(np.uint16))
