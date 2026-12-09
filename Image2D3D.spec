# PyInstaller spec: portable one-folder build (dist\Image2D3D\Image2D3D.exe).
# The Small depth model is bundled; Large is downloaded by the app on first use.
from PyInstaller.utils.hooks import collect_dynamic_libs

a = Analysis(
    ["app.py"],
    binaries=collect_dynamic_libs("onnxruntime"),
    datas=[("app.ico", "."), ("models/depth_anything_v2_small.onnx", "models"),
           ("LICENSE", "."), ("THIRD_PARTY.md", ".")],
    hiddenimports=["depth", "stereo", "status", "batch", "theme", "PIL.ImageTk", "PIL.MpoImagePlugin"],
    excludes=["matplotlib", "PyQt5", "PySide6", "IPython", "pytest", "scipy", "pandas"],
)
a.binaries = [b for b in a.binaries if "opencv_videoio_ffmpeg" not in b[0]]  # video only, 40 MB
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Image2D3D", icon="app.ico",
          console=False, version=None)
coll = COLLECT(exe, a.binaries, a.datas, name="Image2D3D")
