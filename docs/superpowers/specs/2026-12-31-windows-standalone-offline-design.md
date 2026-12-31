# Recast Standalone Offline Windows Application — Design Specification

**Date:** 2026-12-31
**Approved Option:** Option A (Tauri v2 Native Windows Desktop Shell + Relocatable `python-build-standalone` CPython 3.12 + Spanned Inno Setup Installer & Multi-Volume Portable `.7z`) + Tier 1 (Complete All-Catalog Offline Model Pack)
**Base Commit:** `cebdca87` (Phase A GPU/CPU optimization verified)

## 1. Intent & Goals

Package the optimized Recast application as a standalone Windows 10/11 desktop software (`Recast.exe`) that works **100% offline "on the go"** without requiring Pinokio, Python, Node.js, FFmpeg, or internet access on the target machine, while preserving the **exact existing React + Three.js UI and every existing feature** (video/image face swap, batch queue, Smart-Splice, converter, facesets, problems scan, native `tkinter` folder picker, and LAN phone pairing with offline APK download), and publish the verified installer, portable archive, `recast.apk`, and `SHA256SUMS.txt` to GitHub Releases (`rishabh4496/recast`).

### Goals
- **Pixel-identical UI & full feature parity:** Serve the unmodified `web/dist` layout/styles over local loopback HTTP (`http://127.0.0.1:8600`, fallback `8601..8699`) inside a native Tauri v2 (`WebView2`) window so `LocalOnly` origin security, WebSockets, HTTP `Range` video streaming, and origin-scoped `localStorage` work identically.
- **100% air-gapped operation (Tier 1 All-Catalog):** Bundle every swapper (`hyperswap_zero`, `hyperswap`, `inswapper`, `alphaface`), enhancer (`gpen_zero`, `gpen_256`, `gpen`, `gpen_1024`, `gfpgan`, `codeformer`, `restoreformer`, `dmdnet`), masker (`xseg_zero`, `xseg`, `clip` including `ViT-B-16.pt` + `rd64-uni-refined.pth`), detector/landmark/recognition models (`buffalo_l/*`, `hrffa.onnx`, `scrfd_34g_gnkps.onnx`), and shot detector (`transnetv2.onnx`).
- **Relocatable Python + CUDA + TensorRT-RTX + FFmpeg stack:** Bundle `python-build-standalone` CPython 3.12 (including `tkinter` Tcl/Tk and MSVC runtime DLLs), CUDA 12.6 PyTorch/ORT wheels, vendored `insightface-0.7.3-cp312-cp312-win_amd64.whl`, static `ffmpeg.exe` + `ffprobe.exe`, and the TensorRT-RTX 1.8.2.18 runtime stripped of machine-specific `.plan`/`.rcache` files (which recompile 100% offline via local JIT into writable user cache).
- **Zero-zombie process lifecycle:** Attach the spawned Python backend tree to a Win32 Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) and guard startup with a single-instance named mutex so closing or crashing `Recast.exe` leaves zero orphaned Python/CUDA/FFmpeg processes.
- **GitHub Releases `< 2 GiB` compliance:** Produce both an Inno Setup per-user spanned offline installer (`Recast-Setup-v0.4.4.exe` + `Recast-Setup-v0.4.4-*.bin`, `< 1.95 GiB` per file) and a multi-volume Portable archive (`Recast-Portable-v0.4.4-win64.7z.001..N`, `< 1.90 GiB` per file), plus standalone `recast.apk` and `SHA256SUMS.txt`.

### Non-Goals & Anti-Goals
- **Anti-goal — Any UI redesign, layout tweak, or theme change:** Zero CSS/layout/component modifications; only the 4 Pinokio-specific error/stale alert strings adapt to `"Recast desktop app"` when `RECAST_STANDALONE=1`.
- **Anti-goal — Breaking existing Pinokio workflows or unit tests:** Existing `pinokio.js`, `start.js`, `install.js`, `update.js`, and all 938 existing tests must continue passing unchanged when standalone env vars are unset.
- **Anti-goal — Shipping machine-specific TensorRT `.plan` files or PyInstaller bootloaders:** Never bundle host-GPU `.plan` files or freeze CUDA packages with PyInstaller/Nuitka.

## 2. Approaches Considered

1. **Option A (Selected): Tauri v2 (`WebView2` + Rust) + Relocatable `python-build-standalone` CPython 3.12 + Inno Setup Spanned Installer & Multi-Volume Portable `.7z`.** Lowest shell overhead (~10 MB binary, ~40–80 MB RAM), native Win32 Job Object lifecycle management, instant branded splash window while Python warms TensorRT, and clean installed (`%LOCALAPPDATA%\Recast`) vs portable (`.\data` via `portable.marker`) separation.
2. **Option B (Rejected): Electron + `python-build-standalone`.** Adds ~130 MB binary size and ~120–150 MB extra Chromium RAM/VRAM overhead on the RTX 4070.
3. **Option C (Rejected): PyWebView v5+ wrapper.** Couples UI window lifecycle and crash handling directly to the Python host process.

## 3. Runtime & Filesystem Architecture

### Installed Layout (`{localappdata}\Programs\Recast` or Portable Folder)
```text
Recast/
├── Recast.exe                         # Tauri v2 native desktop launcher & WebView2 shell
├── portable.marker                    # Present ONLY in Portable archive (switches data/caches to .\data)
├── OFFLINE_README.md                  # Quick-start, air-gap & portable usage guide
├── THIRD_PARTY_NOTICES.md             # Open-source & model attributions
├── bin/
│   ├── ffmpeg.exe                     # Bundled static FFmpeg (NVENC/NVDEC enabled)
│   └── ffprobe.exe                    # Bundled static FFprobe
├── runtime/
│   └── python/                        # Relocatable python-build-standalone CPython 3.12 + Tcl/Tk + MSVC DLLs + site-packages
├── app/
│   ├── clip/
│   ├── roop/
│   ├── models/                        # Tier 1 Complete All-Catalog weights (incl. CLIP/ViT-B-16.pt)
│   └── optional/
│       └── tensorrt-rtx/              # Clean TensorRT-RTX 1.8.2.18 SDK (no host .plan/.rcache files)
├── server/                            # FastAPI + job orchestration backend
└── web/
    └── dist/                          # Production React + Three.js bundle + recast.apk
```

### Writable Directories & Environment Contract
`Recast.exe` spawns `runtime\python\python.exe -m server` with:
- `PYTHONNOUSERSITE=1` (and `PYTHONPATH` / `PYTHONHOME` cleared)
- `RECAST_STANDALONE=1`
- `RECAST_OFFLINE=1` (unless `RECAST_ALLOW_ONLINE=1` is explicitly set by the user)
- `RECAST_DATA`: `<exe_dir>\data` if `<exe_dir>\portable.marker` exists, else `%LOCALAPPDATA%\Recast\data`
- `RECAST_MODELS_DIR`: `<exe_dir>\app\models`
- `RECAST_FAST_MODELS_DIR`: `<RECAST_DATA>\fast_models`
- `RECAST_CLIP_CACHE_DIR`: `<exe_dir>\app\models\CLIP`
- `RECAST_TRT_PACKAGE_DIR`: `<exe_dir>\app\optional\tensorrt-rtx`
- `RECAST_TRT_CACHE_DIR`: `<RECAST_DATA>\trt-cache`
- `RECAST_FFMPEG_DIR`: `<exe_dir>\bin` (also prepended to `PATH`)
- `NO_ALBUMENTATIONS_UPDATE=1`, `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`

## 4. Pre-Release Verification Gates (Mandatory Before GitHub Release)

- **G0:** All Python (`app/tests`, `server/tests`), Rust (`cargo test`), and Web (`npm test`, `tsc --noEmit`, `vite build`) suites green.
- **G1 (Clean-Path Relocation):** Copy staged `Recast/` bundle to `C:\RecastClean`, launch with `PATH=C:\Windows\System32;C:\Windows`, verify `/api/models` reports 100% of Tier 1 catalog `installed: true`, run an end-to-end video swap, and confirm zero `F:\` or `rishr` path leaks in runtime files/logs.
- **G2 (Air-Gap Offline Proof):** With `RECAST_OFFLINE=1`, `HF_HUB_OFFLINE=1`, and outbound firewall block / socket monitor active, run a full video swap (including TensorRT local JIT cache generation and CLIP offline load) and confirm only loopback (`127.0.0.1`) sockets exist.
- **G3 (Zero-Change UI Parity):** Playwright screenshot + DOM comparison between baseline `web/dist` and packaged app (`0` layout/style changes, `0` console errors).
- **G4 (Release Slice & Checksum Audit):** Build spanned Inno Setup installer + multi-volume Portable `.7z`, verify every single asset is `< 2,000,000,000` bytes (`< 2 GiB`), test silent install to a clean temp dir, and write `SHA256SUMS.txt`.
- **G5 (GitHub Release & Round-Trip Hash Check):** Push commits/tag to `rishabh4496/recast`, publish GitHub Release with all slices, `recast.apk`, and `SHA256SUMS.txt`, re-download via `gh release download`, and verify SHA-256 hashes match 100%.
