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

`build.ps1` compiles with the C# 5 compiler that ships with .NET Framework 4.8 (part of Windows 10 1903 and later), so the result has no dependencies. It uses the app icon from `desktop/src-tauri/icons/icon.ico` and `ui/app.manifest` (per-monitor DPI, runs without administrator rights).

## Offline tests

Run `.\packaging\bootstrapper\tests\run.ps1` from the repository root. The tests compile the engine and WPF window with the .NET Framework compiler, exercise a local loopback server and simulated package transfers, and load the XAML without showing a window. They use a temporary folder and do not run the installer.

## The window

The window is WPF. Its layout is plain XAML, embedded in the EXE and loaded when setup starts:

| File | What it holds |
| --- | --- |
| `ui/SetupWindow.xaml`, `ui/Theme.xaml` | The screens (welcome, options, installing, finished, stopped) and their styles |
| `ui/SetupWindow.cs` | What the window does |
| `ui/Visuals.cs` | The drawn parts: the mask that assembles with the install, progress bars, speed graph, number formats |
| `ui/Rows.cs` | Download rows, stage timeline, terminal lines |
| `ui/Preflight.cs` | Folder and free-space rules, folder picker |
| `ui/Runner.cs` | The link to the install engine, and the demo that stands in for it |
| `ui/UiDemo.cs` | Screenshots of every screen |

The engine may report as often as it likes: `StatusInbox` keeps only what the next repaint needs, and the window repaints eight times a second.

To work on the window without installing anything:

```powershell
Recast-Online-Setup-v0.4.6.exe --ui-demo                 # pretend install, nothing is downloaded or written
Recast-Online-Setup-v0.4.6.exe --ui-demo=fail            # the same, failing once so you can try again
Recast-Online-Setup-v0.4.6.exe --ui-shots=C:\Temp\shots  # saves every screen at 100, 150 and 200 % and at the smallest size
```

## Unattended / Automated CLI Mode

```powershell
.\packaging\bootstrapper\dist\Recast-Online-Setup-v0.4.6.exe --unattended --app-dir="C:\Path\To\Recast" --temp-dir="C:\Path\To\Cache" --model-dir="C:\Path\To\Models" --no-launch
```

Other options: `--optional=swappers/inswapper,masks/clip` adds optional models (the keys are in `model-assets.json`), `--desktop-shortcut` adds a desktop shortcut and `--log=<file>` writes the progress to a file. The folders and free space are checked first, as in the window. The exit code is 0 on success and 1 on failure.
