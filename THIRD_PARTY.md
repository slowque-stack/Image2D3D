# Third-party components

The portable build bundles these components. Each one keeps its own license.

| Component | License | Notes |
|---|---|---|
| Depth Anything V2 Small (`models/depth_anything_v2_small.onnx`) | Apache-2.0 | ONNX export by onnx-community, from depth-anything/Depth-Anything-V2-Small. Bundled. |
| ONNX Runtime | MIT | Microsoft. CPU execution provider. |
| OpenCV (opencv-python-headless) | Apache-2.0 | Image encoding, resampling |
| NumPy | BSD-3-Clause | |
| Pillow | MIT-CMU (HPND) | Image reading, MPO writing |
| Python | PSF License | Runtime, bundled by PyInstaller |
| Tcl/Tk (tkinter) | Tcl/Tk License (BSD-style) | The window |

Not bundled: **Depth Anything V2 Large** (`depth_anything_v2_large.onnx`, ONNX export by onnx-community)
is licensed **CC-BY-NC-4.0, non-commercial use only**. The app downloads it from Hugging Face
only when you choose it, into `%LOCALAPPDATA%\Image2D3D\models`.
