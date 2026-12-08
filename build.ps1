# Builds dist\Image2D3D\Image2D3D.exe (portable folder; zip it to share).
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path .venv)) {
    py -3.12 -m venv .venv
    .venv\Scripts\python -m pip install -r requirements.txt pyinstaller
}
$model = "models\depth_anything_v2_small.onnx"
if (-not (Test-Path $model)) {
    New-Item -ItemType Directory -Force models | Out-Null
    Invoke-WebRequest "https://huggingface.co/onnx-community/depth-anything-v2-small/resolve/main/onnx/model.onnx" -OutFile $model
}
.venv\Scripts\pyinstaller --noconfirm --clean --workpath "$env:TEMP\Image2D3D-build" Image2D3D.spec
Write-Host "Built dist\Image2D3D\Image2D3D.exe"
