# Recast Online Setup

`build.ps1` builds a single small `dist/Recast-Online-Setup-v<version>.exe` (~7–10 MiB) containing **only** Recast’s own desktop launcher (`Recast.exe`), React UI (`web/dist`), FastAPI backend (`server/`), swap engine (`app/roop`, `app/clip`), and the vendored Windows `insightface` wheel.

**No 3 GB release payload, external storage bucket, or GitHub access token is required.** When run on any Windows PC, the installer downloads all heavy third-party components directly from their official public HTTPS sources:

1. **Recast app (~16.5 MiB unpacked):** Extracted from the embedded Inno Setup app installer, creating the Start Menu shortcut and Windows uninstall entry.
2. **`uv` & `FFmpeg` / `FFprobe`:** Downloaded from official pinned GitHub releases (`astral-sh/uv` and `GyanD/codexffmpeg`) with SHA-256 verification.
3. **Embedded Python 3.12:** Downloaded as a standalone relocatable CPython 3.12 runtime into `<app>\runtime\python` via `uv`.
4. **PyTorch + CUDA 12.6, ONNX Runtime GPU & backend libraries:** Installed into `<app>\runtime\python` directly from official PyTorch (`download.pytorch.org/whl/cu126`) and PyPI (`pypi.org/simple`) indexes.
5. **TensorRT RTX acceleration libraries:** Installed into `<app>\app\optional\tensorrt-rtx` from PyPI and verified with `server.setup.tensorrt_satisfied`.
6. **Selected AI models (Recommended or Custom):** Downloaded directly from pinned public HTTPS sources (`huggingface.co`, `github.com`, `openaipublic.azureedge.net`) with SHA-256 verification.

After installation, setup verifies FFmpeg, PyTorch, ONNX Runtime, TensorRT RTX, and runs Recast's offline startup check (`roop.core.pre_check`) plus SHA-256 verification of all selected and prepared models, then deletes its temporary download cache.

## Build

Run from the repository root (after building `web/dist` and `desktop/src-tauri`):

```powershell
./packaging/bootstrapper/build.ps1 -Version 0.4.6
```

## Unattended / Automated CLI Mode

```powershell
.\packaging\bootstrapper\dist\Recast-Online-Setup-v0.4.6.exe --unattended --app-dir="C:\Path\To\Recast" --temp-dir="C:\Path\To\Cache" --model-dir="C:\Path\To\Models" --no-launch
```
