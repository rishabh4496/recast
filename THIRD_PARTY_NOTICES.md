# Third-Party Notices — Recast v0.4.4 (Standalone Windows Distribution)

Recast's own code is licensed under the GNU Affero General Public License v3.0 (see `app/LICENSE`). The standalone distribution bundles the third-party components and models listed below. Each is used under its own licence, reproduced or referenced from its upstream project. Where a licence is listed as non-commercial or research only, redistribution is limited to that use.

Items marked **VERIFY** have a licence that was not confirmed against the upstream project when this file was written. Check them before the release is published.

## 1. Runtime and platform

| Component | Used for | Licence | Notes |
|---|---|---|---|
| CPython 3.12 (`python-build-standalone`) | Relocatable Python interpreter, `runtime\python` | Python Software Foundation License 2.0 | The `python-build-standalone` build scripts are MPL-2.0. |
| Tcl/Tk (`tkinter`) | Native folder picker | Tcl/Tk licence (BSD-style) | Bundled with CPython. |
| Microsoft Edge WebView2 Runtime | Native window | Microsoft terms | Used by the Tauri v2 shell. |

## 2. Machine learning and media

| Component | Used for | Licence | Notes |
|---|---|---|---|
| PyTorch | Model inference, CUDA 12.6 build | BSD-3-Clause | |
| Torchvision | Image transforms | BSD-3-Clause | |
| ONNX | Model format | Apache-2.0 | |
| ONNX Runtime (`onnxruntime-gpu` 1.19.0) | Inference, CUDA provider | MIT | |
| NVIDIA CUDA runtime libraries | GPU compute | NVIDIA Software License Agreement | Redistributed under NVIDIA's terms. |
| NVIDIA TensorRT-RTX runtime (1.8.2.18) | Optional faster engine, `app\optional\tensorrt-rtx` | NVIDIA Software License Agreement | Shipped without machine-specific `.plan` / `.rcache` files; engines are built locally on first launch. |
| FFmpeg and FFprobe | Video decode/encode (`bin\ffmpeg.exe`, `bin\ffprobe.exe`) | LGPL-2.1-or-later, or GPL-2.0-or-later when the build includes GPL-only components | The licence depends on the exact build configuration, which is recorded at packaging time. Source for the FFmpeg version shipped is available from https://ffmpeg.org/download.html. |
| OpenCV (`opencv-python` 4.9.0.80) | Image processing | Apache-2.0 (OpenCV); MIT (Python packaging) | |
| NumPy | Array maths | BSD-3-Clause | |
| SciPy, scikit-image | Image processing | BSD-3-Clause | |
| Pillow | Image I/O | MIT-CMU (HPND) | |
| InsightFace library (`insightface` 0.7.3) | Face detection and analysis | MIT | The pretrained models are listed separately below. |
| ml-dtypes, albucore, filelock, ftfy, regex, PyYAML, psutil, tqdm, setuptools | Supporting libraries | Each per its own licence (MIT, Apache-2.0, BSD, Unlicense, MPL-2.0 for tqdm) | Full list generated from the locked dependency set at build time. |

## 3. Web server and user interface

| Component | Used for | Licence |
|---|---|---|
| FastAPI | HTTP API | MIT |
| Uvicorn | ASGI server | BSD-3-Clause |
| python-multipart | Form handling | Apache-2.0 |
| cryptography | Certificate for phone pairing | Apache-2.0 OR BSD-3-Clause |
| React, React DOM | User interface | MIT |
| Three.js, `@react-three/fiber` | 3D rendering | MIT |
| zustand, motion | UI state and animation | MIT |
| Fontsource fonts: Bricolage Grotesque, Manrope, Unbounded, JetBrains Mono | Typography | SIL Open Font License 1.1 |
| Tauri v2 | Native desktop shell | MIT OR Apache-2.0 |

Build-time tools (Vite, TypeScript, and their type packages) are not part of the distributed application.

## 4. Models

The models below are bundled under `app\models`. The README states that the swap models, the face finders, and GPEN are for non-commercial or research use only, and this distribution follows that statement.

| Model | Role | Upstream licence | Notes |
|---|---|---|---|
| `hyperswap_zero`, `hyperswap` | Face swapper | Non-commercial / research (per README); **VERIFY** upstream | Related to FaceFusion. Code licence (MIT) does not necessarily apply to the weights. |
| `inswapper_128` | Face swapper (`inswapper`) | InsightFace model terms: non-commercial research | |
| `alphaface` | Face swapper | **VERIFY** upstream | |
| `xseg_zero`, `xseg` | Face mask | GPL-3.0 (DeepFaceLab, the origin of XSeg) **VERIFY** for `xseg_zero` | |
| `GPEN` 256 / 512 / 1024 / zero | Face enhancer | Non-commercial / research (per README) | |
| `GFPGAN` | Face enhancer | Apache-2.0 | |
| `CodeFormer` | Face enhancer | S-Lab License 1.0 (non-commercial) | |
| `RestoreFormer++` | Face enhancer | **VERIFY** upstream | |
| `DMDNet` | Face enhancer | **VERIFY** upstream | |
| `buffalo_l` (detection, landmarks, recognition) | Face analysis | InsightFace model terms: non-commercial research | |
| `scrfd_34g_gnkps.onnx` | Face detector | InsightFace model terms: non-commercial research | |
| `hrffa.onnx` | Face finder | **VERIFY** upstream | |
| `CLIP` ViT-B/16 (`ViT-B-16.pt`) | Image–text masking | MIT (OpenAI CLIP) | |
| CLIPSeg (`rd64-uni-refined.pth`) | Text-prompt masking | MIT (CLIPSeg code); **VERIFY** weights | |
| `transnetv2.onnx` | Shot-boundary detection | MIT (per upstream repository; **VERIFY**) | |

## 5. Engine lineage

The swap engine (`app/roop`) builds on roop-unleashed-wip and roop-unleashed. Their licence terms apply to the code derived from them, in addition to the AGPL-3.0 that covers Recast's code. See the upstream repositories for those terms: https://github.com/Adutchguy/roop-unleashed-wip and https://github.com/C0untFloyd/roop-unleashed.

## 6. Source availability

- Recast's corresponding source code is published with the release at the project's repository (https://github.com/rishabh4496/recast), at the tag matching this version.
- The FFmpeg source for the shipped build is available from https://ffmpeg.org/download.html. The configure line used for the build is recorded in the release notes.
- Upstream sources for the other components are listed in section 1–4 above.

## 7. Items to verify before release

- The **VERIFY** rows in section 4 (model weights whose upstream licence was not confirmed).
- The FFmpeg build licence (LGPL or GPL) once the exact configure line is fixed.
- The licence of the `python-build-standalone` build that is actually bundled.
- Whether the full dependency list from the locked environment matches section 2.
