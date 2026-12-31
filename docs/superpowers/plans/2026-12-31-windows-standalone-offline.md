# Recast Standalone Offline Windows Application Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:dispatching-parallel-agents to implement this plan across isolated worktrees. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build, verify across offline gates G0–G4, and publish to GitHub Releases (`rishabh4496/recast`) a 100% offline standalone Windows desktop application (`Recast.exe`, Option A Tauri v2 + CPython 3.12 `python-build-standalone` + Tier 1 All-Catalog models) with zero UI changes.

**Architecture:** A lightweight Rust Tauri v2 desktop launcher (`desktop/src-tauri`) acquires a single-instance mutex, picks a local loopback port (`8600..8699`), attaches a relocatable Python 3.12 `python -m server` child process to a Win32 `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` Job Object with offline/relocatable env vars, displays an instant local splash screen until HTTP health responds, and navigates WebView2 to `http://127.0.0.1:<port>/`. Backend path resolvers honor env overrides (`RECAST_MODELS_DIR`, `RECAST_FAST_MODELS_DIR`, `RECAST_CLIP_CACHE_DIR`, `RECAST_TRT_PACKAGE_DIR`, `RECAST_TRT_CACHE_DIR`, `RECAST_FFMPEG_DIR`, `RECAST_OFFLINE`, `RECAST_STANDALONE`) while preserving 100% backwards compatibility when unset. Packaging scripts assemble the relocatable bundle (stripping host-GPU `.plan` caches) into `< 1.95 GiB` Inno Setup spanned installer slices and `< 1.90 GiB` 7-Zip portable volumes.

**Tech Stack:** Python 3.12 (`python-build-standalone` via `uv` + Tcl/Tk + CUDA 12.6 PyTorch 2.13 / ORT 1.19 / TensorRT-RTX 1.8.2.18), FastAPI/Uvicorn, React 19 + Three.js + TypeScript (Vite), Tauri v2 (Rust + WebView2 + `windows-sys` Win32 Job Objects), Inno Setup 6 (`ISCC.exe`), 7-Zip (`7z.exe`), GitHub CLI (`gh`).

**Spec:** `docs/superpowers/specs/2026-12-31-windows-standalone-offline-design.md`

## Global Constraints

- **Zero UI visual/layout modifications:** Do not alter any CSS rule, DOM structure, animation, font, color, or layout in `web/src/`. Only the 4 Pinokio fallback alert strings (`App.tsx`, `Queue.tsx`, `Jobs.tsx`, `PhoneSection.tsx`) may branch on `standalone === true`.
- **100% backwards compatibility:** When `RECAST_*` environment variables are unset, every path, message, and behavior must remain identical to `cebdca87`, keeping all 938 existing unit tests green.
- **Hard offline guarantee (`RECAST_OFFLINE=1`):** Neither `app/roop/downloads.py` nor `app/clip/clip.py` may open any network socket when `RECAST_OFFLINE=1`; missing assets raise `OSError` (`OfflineModeError`) immediately.
- **Read-only install safety:** `app/models` and `app/optional/tensorrt-rtx` must never be written to when `RECAST_FAST_MODELS_DIR`, `RECAST_TRT_CACHE_DIR`, and `RECAST_DATA` point to writable directories (plus automatic fallback to `<RECAST_DATA>/fast_models` and `<RECAST_DATA>/trt-cache` on `PermissionError`/`OSError`).
- **GitHub Releases size ceiling:** Every generated release file (`.exe`, `.bin`, `.7z.001..N`, `.apk`) MUST be strictly `< 2,000,000,000` bytes (`1.95 GiB` max slice target).
- **No host-specific leaks:** Strip all `app/optional/tensorrt-rtx/cache/*.plan` and `*.rcache` files, `pyvenv.cfg` host paths, `__pycache__`, and local user paths (`F:\`, `rishr`) from the packaged bundle.

## Review Focus

1. **Read-only install directory (`Program Files` or locked folder):** Attempting to write rewritten `fast/*.onnx`, `inswapper_128_emap.npy`, or TensorRT `.plan`/`.rcache` next to read-only bundled assets must redirect cleanly to `RECAST_FAST_MODELS_DIR` / `RECAST_TRT_CACHE_DIR` / `RECAST_DATA` instead of crashing with `PermissionError`. (Tested in Task 1).
2. **CLIP ViT-B/16 first-use offline lookup:** Selecting `mask="clip"` on a machine without `~/.cache/clip/ViT-B-16.pt` must load `ViT-B-16.pt` from `RECAST_CLIP_CACHE_DIR` or `<MODELS_DIR>/CLIP/ViT-B-16.pt` without calling `urllib.request.urlopen`. (Tested in Task 1).
3. **Stripped system `PATH` without FFmpeg or Python:** Running with `PATH=C:\Windows\System32;C:\Windows` must still locate `ffmpeg.exe` and `ffprobe.exe` via `RECAST_FFMPEG_DIR` or `<ROOT>/bin` across `util_ffmpeg.py`, `ffmpeg_writer.py`, `scan_source.py`, and `core.pre_check()`. (Tested in Task 1 & Gate G1).
4. **Host Python environment contamination & zombie GPU processes:** A target machine with global `PYTHONPATH`/`PYTHONHOME` must not break `runtime\python\python.exe`, and killing `Recast.exe` must terminate the Python/FFmpeg child tree via the Win32 Job Object and allow immediate restart via single-instance mutex release. (Tested in Task 3).
5. **Port `8600` occupied by another local service:** `Recast.exe` must detect port `8600` is busy or let `python -m server` / launcher bind the next free port in `8600..8699`, wait for that exact instance's health endpoint, and open `http://127.0.0.1:<port>/` without attaching to an unrelated server. (Tested in Task 3).

---

### Task 1: Backend Offline & Relocatable Path Overrides (Unit W1)

**Files:**
- Modify: `app/roop/utilities.py`
- Modify: `app/roop/model_files.py`
- Modify: `app/roop/downloads.py`
- Modify: `app/roop/fast_models.py`
- Modify: `app/roop/faster.py`
- Modify: `app/roop/face_util.py`
- Modify: `app/roop/core.py`
- Modify: `app/roop/processors/FaceSwapInsightFace.py`
- Modify: `app/roop/util_ffmpeg.py`
- Modify: `app/roop/ffmpeg_writer.py`
- Modify: `app/roop/scan_source.py`
- Modify: `app/clip/clip.py`
- Modify: `server/__init__.py`
- Modify: `server/options.py`
- Modify: `server/settings.py`
- Modify: `server/models.py`
- Modify: `server/app.py`
- Test: `app/tests/test_offline_standalone.py`
- Test: `server/tests/test_standalone_paths.py`

**Interfaces:**
- Produces in `app/roop/utilities.py`:
  - `models_dir() -> str`: returns `os.path.abspath(os.environ["RECAST_MODELS_DIR"])` when set, else `<ROOT>/app/models`.
  - `trt_package_dir() -> str`: returns `os.path.abspath(os.environ["RECAST_TRT_PACKAGE_DIR"])` when set, else `<ROOT>/app/optional/tensorrt-rtx`.
  - `ffmpeg_executable(name: str = "ffmpeg") -> str`: checks `RECAST_FFMPEG_DIR`, then `<ROOT>/bin/<name>(.exe)`, then `shutil.which(name) or name`.
  - `ensure_bundled_ffmpeg_on_path() -> Optional[str]`: prepends `RECAST_FFMPEG_DIR` or `<ROOT>/bin` (if it contains `ffmpeg`/`ffmpeg.exe`) to `os.environ["PATH"]` idempotently.
  - `resolve_relative_path(path: str) -> str`: redirects `../models` and `../models/<rest>` through `models_dir()`, and `../optional/tensorrt-rtx` through `trt_package_dir()`, while keeping all other relative paths unchanged.
- Produces in `app/roop/downloads.py`:
  - `OfflineModeError(OSError)` and `is_offline_mode() -> bool` (`RECAST_OFFLINE` in `{"1", "true", "yes", "on"}`); `_download_file()` raises `OfflineModeError` before `urllib.request.urlopen` when offline.
- Produces in `app/clip/clip.py`:
  - `_default_download_root() -> str`: checks `RECAST_CLIP_CACHE_DIR`, then `<models_dir()>/CLIP` if `ViT-B-16.pt` exists there (or `RECAST_OFFLINE=1`), else `~/.cache/clip`; `_download()` raises `OSError` when `RECAST_OFFLINE=1` and the file is absent or checksum-mismatched.
- Produces in `app/roop/fast_models.py` & `FaceSwapInsightFace.py`:
  - `_fast_models_dir() -> str`: uses `RECAST_FAST_MODELS_DIR`, else `<models_dir()>/fast` if writable, else `<RECAST_DATA or ROOT/data>/fast_models`. Same writable fallback in `_inswapper_matrix()` when `inswapper_128_emap.npy` is not pre-bundled and `models_dir()` is read-only.
- Produces in `app/roop/faster.py` & `server/settings.py`:
  - `trt_cache_dir(package_dir: str) -> str`: uses `RECAST_TRT_CACHE_DIR`, else `<package_dir>/cache` if writable, else `<RECAST_DATA or ROOT/data>/trt-cache`. `server/settings.py:tensorrt_ready()` checks `RECAST_TRT_PACKAGE_DIR` when set.
- Produces in `server/__init__.py`, `server/options.py`, `server/models.py`, `server/app.py`:
  - `is_standalone() -> bool` (`RECAST_STANDALONE` truthy) and `get_models_dir() -> str` (honoring `RECAST_MODELS_DIR`, keeping module `MODELS_DIR` default and evaluating dynamically in `catalogue()`, `Models`, and `/api/storage`).
  - `engine_info()` in `server/app.py` includes `"standalone": is_standalone()` and `"offline": is_offline_mode()`; `create_app()` calls `ensure_bundled_ffmpeg_on_path()` and Adds `GET /api/desktop/health` returning `{"ok": True, "version": VERSION, "engine_state": engine.state, "standalone": is_standalone(), "pid": os.getpid()}` (under `LocalOnly`, allowed with no `Origin` header from `127.0.0.1`).

- [ ] **Step 1: Write failing tests in `app/tests/test_offline_standalone.py` and `server/tests/test_standalone_paths.py`**
  Pin: (a) `RECAST_MODELS_DIR`, `RECAST_TRT_PACKAGE_DIR`, `RECAST_TRT_CACHE_DIR`, `RECAST_FAST_MODELS_DIR` resolution + read-only fallback; (b) `RECAST_OFFLINE=1` blocking `downloads._download_file` and `clip._download` before `urlopen` while succeeding when `ViT-B-16.pt` is in `<MODELS_DIR>/CLIP`; (c) `ffmpeg_executable` + `util_ffmpeg` / `ffmpeg_writer` / `scan_source` finding `ffmpeg.exe` & `ffprobe.exe` in `RECAST_FFMPEG_DIR` when `PATH` has no FFmpeg; (d) `/api/desktop/health`, `hello.engine.standalone`, dynamic `RECAST_MODELS_DIR` in `catalogue()` and `/api/models` (verifying `clip` checks both `CLIP/rd64-uni-refined.pth` and `CLIP/ViT-B-16.pt` or `~/.cache/clip/ViT-B-16.pt` when `RECAST_OFFLINE=1`).
- [ ] **Step 2: Run the new tests and confirm they fail**
  Run: `F:\Recast\app\env\Scripts\python.exe -m unittest app.tests.test_offline_standalone server.tests.test_standalone_paths -v`
- [ ] **Step 3: Implement the path resolvers, offline guards, FFmpeg lookup, writable fallbacks, and `/api/desktop/health`**
- [ ] **Step 4: Run focused and full affected Python test suites**
  Run: `F:\Recast\app\env\Scripts\python.exe -m unittest app.tests.test_offline_standalone server.tests.test_standalone_paths server.tests.test_models server.tests.test_faster server.tests.test_plain server.tests.test_setup -v`
  Expected: `OK` (`0` failures).
- [ ] **Step 5: Commit in worktree**

---

### Task 2: Zero-Visual-Change Frontend Standalone Copy Guard (Unit W2)

**Files:**
- Modify: `web/src/store.ts`
- Modify: `web/src/App.tsx`
- Modify: `web/src/batch/Queue.tsx`
- Modify: `web/src/jobs/Jobs.tsx`
- Modify: `web/src/settings/PhoneSection.tsx`
- Create: `web/src/standalone-copy.ts`
- Test: `web/src/standalone-copy.test.ts`

**Interfaces:**
- Consumes: `hello.engine.standalone?: boolean` from `/api/events` WebSocket `hello` payload (default `false` when absent), plus `window.location.search` fallback (`?standalone=1` not required, purely `engine?.standalone === true` or `navigator.userAgent.includes("RecastDesktop")`).
- Produces: `standaloneCopy(standalone: boolean)` helper in `web/src/standalone-copy.ts` returning exact Pinokio strings when `standalone === false` (preserving 100% existing text/tests) and standalone desktop strings (`"Open Recast from the Recast desktop app on this computer."`, `"the job may still be running in the background."`, `"check the Recast window before stopping it."`, `"Restart the Recast desktop app or reinstall the latest offline release."`) when `standalone === true`. Zero CSS, class, layout, or DOM hierarchy changes.

- [ ] **Step 1: Write failing unit test `web/src/standalone-copy.test.ts`**
- [ ] **Step 2: Run `npm test` in `web/` to verify failure**
- [ ] **Step 3: Implement `standalone-copy.ts` and wire the 4 alert strings via `useStore((s) => Boolean(s.engine?.standalone))`**
- [ ] **Step 4: Run `npm test`, `npx tsc --noEmit`, and `npm run build` in `web/`**
  Expected: all tests pass, `0` TS errors, Vite build succeeds.
- [ ] **Step 5: Commit in worktree**

---

### Task 3: Tauri v2 Native Windows Desktop Shell & Win32 Job Object Launcher (Unit W3)

**Files:**
- Create: `desktop/src-tauri/Cargo.toml`
- Create: `desktop/src-tauri/build.rs`
- Create: `desktop/src-tauri/tauri.conf.json`
- Create: `desktop/src-tauri/capabilities/default.json`
- Create: `desktop/src-tauri/icons/icon.ico` (and `32x32.png`, `128x128.png`, `128x128@2x.png`, `icon.png` generated deterministically from `web/dist/icon-512.png`)
- Create: `desktop/splash/index.html`
- Create: `desktop/src-tauri/src/main.rs`
- Create: `desktop/src-tauri/src/launcher.rs`
- Create: `desktop/src-tauri/src/job_object.rs`

**Interfaces:**
- Consumes:
  - Bundled layout relative to `<install_root>` (resolved from `Recast.exe` directory, or parent repo root in dev fallback): `runtime\python\python.exe` (fallback `app\env\Scripts\python.exe` for dev testing), `bin\ffmpeg.exe`, `app\models`, `app\optional\tensorrt-rtx`, `server\`, `web\dist\`.
  - `GET http://127.0.0.1:<port>/api/desktop/health` (fallback `GET /api/settings` HTTP 200) to detect server readiness.
- Produces:
  - `desktop/src-tauri/target/release/recast-desktop.exe` (staged as `Recast.exe`, `windows_subsystem = "windows"` so no ugly console window pops up).
  - Win32 Job Object (`CreateJobObjectW` + `SetInformationJobObject` with `JobObjectExtendedLimitInformation` and `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` + `AssignProcessToJobObject`) so all child Python/FFmpeg/CUDA processes terminate atomically when `Recast.exe` exits or is killed.
  - Single-instance coordination: named Win32 mutex `Local\RecastDesktopInstance_<hash_of_data_dir>` + `<RECAST_DATA>\desktop-instance.json` (`{"port": u16, "pid": u32}`); if another instance is already healthy on that port, focuses/opens it or navigates cleanly without spawning a duplicate Python server.
  - Port reservation & startup: checks ports `8600..8699` for first bindable `127.0.0.1` port, releases listener immediately before passing `--port <port>` to `python.exe -m server --port <port>` (retrying next port if bind raced), logs server stdout/stderr to `<RECAST_DATA>\logs\desktop-backend.log`, shows `desktop/splash/index.html` immediately in a `1440x900` dark window (`#0b0d12` matching Recast's dark studio theme) with live startup status & clear error diagnostic view if Python exits early, and navigates the window to `http://127.0.0.1:<port>/` once `/api/desktop/health` returns `200 OK` (with `User-Agent` appending `RecastDesktop/0.4.4`).

- [ ] **Step 1: Write Rust unit tests in `launcher.rs` and `job_object.rs`**
  Test: portable vs installed path resolution (`portable.marker`), clean environment map construction (stripping `PYTHONPATH`/`PYTHONHOME`, setting `PYTHONNOUSERSITE=1` and all `RECAST_*` vars), free port selection in `8600..8699` when `8600` is occupied, and Win32 Job Object creation + child-process termination on handle drop!
- [ ] **Step 2: Run `cargo test` in `desktop/src-tauri` to verify tests run and pass**
- [ ] **Step 3: Implement Tauri v2 window, splash screen, single-instance lock, backend health poller, and `tauri.conf.json`, and build `cargo build --release`**
- [ ] **Step 4: Verify `recast-desktop.exe` binary exists, passes `cargo test`, and links cleanly without missing DLLs**
- [ ] **Step 5: Commit in worktree**

---

### Task 4: Offline Bundle Stager, Spanned Inno Setup (`<1.95 GiB`), Portable `.7z` & Gate Runner (Unit W4)

**Files:**
- Create: `packaging/windows/stage_offline_bundle.ps1`
- Create: `packaging/windows/recast.iss`
- Create: `packaging/windows/build_release_artifacts.ps1`
- Create: `scripts/verify_windows_offline.py`
- Test: `server/tests/test_windows_packaging.py`

**Interfaces:**
- Consumes:
  - `Recast.exe` built by Task 3 (`desktop/src-tauri/target/release/recast-desktop.exe`)
  - Astral `python-build-standalone` CPython 3.12 (`uv python install 3.12` -> copied into `runtime\python`, verified to include `tkinter` + `vcruntime140.dll`, `vcruntime140_1.dll`, `msvcp140.dll`, plus offline-installed `torch==2.13.0+cu126`, `torchvision==0.28.0+cu126`, `app/vendor/insightface-0.7.3-cp312-cp312-win_amd64.whl`, `app/requirements-engine.txt`, `server/requirements.txt`, reutilizing local pip wheel cache / wheels without mutating `F:\Recast\app\env`)
  - `D:\ffmpeg\bin\ffmpeg.exe` and `D:\ffmpeg\bin\ffprobe.exe` -> `bin\`
  - Tier 1 All-Catalog models from `F:\Recast\app\models` + `C:\Users\rishr\.cache\clip\ViT-B-16.pt` -> `app\models\CLIP\ViT-B-16.pt` (excluding leftover `buffalo_l.zip`, `.part` files, and machine-mtime `models\fast\*.onnx`)
  - Clean TensorRT-RTX 1.8.2.18 package into `app\optional\tensorrt-rtx\` (built for Python 3.12 via `tensorrt-rtx-cu12-libs==1.8.2.18`, `tensorrt-rtx-cu12-bindings==1.8.2.18`, `onnxconverter-common==1.16.0` + `.recast-setup-tensorrt.json`, **with `cache/` completely omitted** so zero host `.plan`/`.rcache` files ship!)
- Produces:
  - Staged directory `<OutRoot>\Recast\`
  - Inno Setup spanned installer in `<ReleaseDir>\`: `Recast-Setup-v0.4.4.exe` + `Recast-Setup-v0.4.4-*.bin` (`DiskSpanning=yes`, `DiskSliceSize=1950000000`, `PrivilegesRequired=lowest`, `DefaultDirName={localappdata}\Programs\Recast`, `Compression=lzma2/ultra64` on executables/code and `stored` on pre-compressed/huge `.onnx`/`.pth` model weights for fast build & extraction!)
  - Multi-volume Portable archive in `<ReleaseDir>\`: `Recast-Portable-v0.4.4-win64.7z.001..N` (`-v1900m -mx=1`, containing `Recast\portable.marker`)
  - Standalone `recast.apk` + `SHA256SUMS.txt` + `RELEASE_MANIFEST.json`
  - `scripts/verify_windows_offline.py` implementing `--self-check` and automated gates `--gate G1`, `--gate G2`, `--gate G3`, `--gate G4` with JSON report output and strict non-zero exit codes on any failure.

- [ ] **Step 1: Write unit tests in `server/tests/test_windows_packaging.py` for manifest/slice validation (`< 2,000,000,000` bytes), forbidden-file check (`*.plan`, `*.rcache`, `pyvenv.cfg`, `buffalo_l.zip`, `F:\` strings), Tier 1 catalog completeness check (all 17 model files + `CLIP/ViT-B-16.pt`), and `SHA256SUMS.txt` verification**
- [ ] **Step 2: Run `test_windows_packaging.py` to confirm initial failure**
- [ ] **Step 3: Implement `stage_offline_bundle.ps1`, `recast.iss`, `build_release_artifacts.ps1`, and `scripts/verify_windows_offline.py`**
- [ ] **Step 4: Run `test_windows_packaging.py` and `verify_windows_offline.py --self-check` + validate `recast.iss` syntax**
- [ ] **Step 5: Commit in worktree**

---

### Task 5: Open-Source Sanitization Audit & Offline User Docs (Unit W5)

**Files:**
- Create: `OFFLINE_README.md`
- Create: `THIRD_PARTY_NOTICES.md`

**Interfaces:**
- Produces:
  - Audit report confirming zero secrets, tokens, personal data, or unguarded hardcoded `F:\` / `C:\Users\rishr` paths exist in tracked repo files (note: `scripts/verify_pipeline.py` and `scripts/bench_soak.py` developer benchmark defaults are acceptable dev-only CLI defaults, verify zero in `app/`, `server/`, `web/`, `desktop/`, `packaging/`).
  - Clean `OFFLINE_README.md` (system requirements: Windows 10/11 x64 + NVIDIA RTX GPU with recent Game Ready / Studio driver, how to install from spanned `Recast-Setup-v0.4.4.exe` + `.bin` slices, how to run Portable `.7z.001` on the go from USB/external SSD, first-launch offline TensorRT engine compilation note, and LAN phone pairing with bundled `recast.apk`) and `THIRD_PARTY_NOTICES.md`.

---

### Task 6: Integration, Build & Sequential Verification Gates G0–G5 (Main Coordinator)

- [ ] **Step 1: Cross-review Tasks 1–5 with independent reviewer subagents, resolve all findings, and merge into `F:\Recast` (`master`)**
- [ ] **Step 2: Gate G0 — Run full Python (`app/tests`, `server/tests`), Rust (`cargo test`), and Web (`npm test`, `tsc --noEmit`, `npm run build`) test suites**
- [ ] **Step 3: Build `Recast.exe` and stage the complete Tier 1 offline bundle (`stage_offline_bundle.ps1`)**
- [ ] **Step 4: Gate G1 — Clean-Path Relocation Test (`C:\RecastClean`) with `PATH=C:\Windows\System32;C:\Windows`**
  Verify Python 3.12 + `tkinter` + CUDA + TensorRT-RTX + bundled FFmpeg + all Tier 1 catalog models (`installed: true`), run a real video swap from `F:\sample`, and confirm zero `F:\` / `Pinokio` runtime path leaks.
- [ ] **Step 5: Gate G2 — True Air-Gap Offline Swap Test**
  Enable temporary outbound Windows Firewall block rule on `C:\RecastClean\runtime\python\python.exe` & `C:\RecastClean\Recast.exe` (or run unprivileged socket monitor if non-elevated) + `RECAST_OFFLINE=1` + `HF_HUB_OFFLINE=1`, clear temp TensorRT cache to force a cold offline TensorRT JIT build + CLIP load + video swap, verify `127.0.0.1`-only connections, and remove any temporary test state.
- [ ] **Step 6: Gate G3 — Playwright MCP Zero-Change UI Parity Check**
  Launch packaged `C:\RecastClean` app and compare Playwright screenshots + `browser_console_messages` (`0` errors, identical UI layout/theme/controls).
- [ ] **Step 7: Gate G4 — Build Spanned Inno Setup Installer & Multi-Volume Portable `.7z` + Checksum & Silent-Install Verification**
  Run `build_release_artifacts.ps1`, verify every file `< 2,000,000,000` bytes, verify `SHA256SUMS.txt`, and run a silent Inno Setup install (`/VERYSILENT /SUPPRESSMSGBOXES /DIR=...`) to confirm clean extraction.
- [ ] **Step 8: Gate G5 — Push to GitHub (`rishabh4496/recast`), Publish Release `v0.4.4`, Re-Download & Re-Hash**
  Push clean `master` + tag `v0.4.4`, run `gh release create v0.4.4` with all installer slices, portable volumes, `recast.apk`, and `SHA256SUMS.txt`, then `gh release download` and verify SHA-256 hashes match 100%.
