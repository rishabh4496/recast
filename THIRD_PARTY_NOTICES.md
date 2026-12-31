# Third-Party Notices — Recast v0.4.4 (Standalone Windows Distribution)

Recast's own code is licensed under the GNU Affero General Public License v3.0 (see `app/LICENSE`). The standalone distribution bundles the third-party components and models listed below. Each is used under its own licence, reproduced or referenced from its upstream project. Where a model is listed as non-commercial or research only, redistribution and use are subject to those upstream terms.

## 1. Runtime and platform

| Component | Used for | Licence | Notes |
|---|---|---|---|
| CPython 3.12.16 (`python-build-standalone`, Astral) | Relocatable Python interpreter, `runtime\python` | Python Software Foundation License 2.0 | `python-build-standalone` build scripts are MPL-2.0. |
| Tcl/Tk (`tkinter`) | Native folder picker | Tcl/Tk licence (BSD-style) | Bundled with CPython. |
| Microsoft Visual C++ Redistributable DLLs | C/C++ runtime (`vcruntime140*.dll`, `msvcp140.dll`) | Microsoft Visual Studio Redistributable Terms | Bundled beside `runtime\python\python.exe`. |
| Microsoft Edge WebView2 Runtime | Native window | Microsoft terms | Used by the Tauri v2 shell. |

## 2. Machine learning and media

| Component | Used for | Licence | Notes |
|---|---|---|---|
| PyTorch 2.13.0+cu126 | Model inference, CUDA 12.6 build | BSD-3-Clause | |
| Torchvision 0.28.0+cu126 | Image transforms | BSD-3-Clause | |
| ONNX 1.22.0 | Model format | Apache-2.0 | |
| ONNX Runtime (`onnxruntime-gpu` 1.19.0) | Inference, CUDA provider | MIT | |
| NVIDIA CUDA 12.6 runtime libraries | GPU compute | NVIDIA Software License Agreement | Redistributed under NVIDIA's terms. |
| NVIDIA TensorRT-RTX runtime (`1.8.2.18`) | Optional faster engine, `app\optional\tensorrt-rtx` | NVIDIA Software License Agreement | Shipped without machine-specific `.plan` / `.rcache` files; engines are built locally on first launch. |
| FFmpeg and FFprobe (`2026-05-13-git-a327bc0561-full_build-www.gyan.dev`) | Video decode/encode (`bin\ffmpeg.exe`, `bin\ffprobe.exe`) | GNU GPL v3.0+ (`--enable-gpl --enable-version3 --enable-static`) | Invoked as separate standalone executables. Source for the shipped FFmpeg build is available from https://ffmpeg.org/download.html and https://www.gyan.dev/ffmpeg/builds/. |
| OpenCV (`opencv-python` 4.9.0.80) | Image processing | Apache-2.0 (OpenCV); MIT (Python packaging) | |
| NumPy 1.26.4 | Array maths | BSD-3-Clause | |
| SciPy, scikit-image | Image processing | BSD-3-Clause | |
| Pillow | Image I/O | MIT-CMU (HPND) | |
| InsightFace library (`insightface` 0.7.3) | Face detection and analysis | MIT | Pretrained weights are listed separately below. |
| `onnxconverter-common`, `ml-dtypes`, `albucore`, `albumentations`, `filelock`, `ftfy`, `regex`, `PyYAML`, `psutil`, `tqdm`, `setuptools` | Supporting libraries | Each per its own licence (MIT, Apache-2.0, BSD, Unlicense, MPL-2.0 for tqdm) | |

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

The models below are bundled under `app\models`. As noted in `README.md`, the pretrained swap models, face finders, and restoration weights are for personal, non-commercial, or research use under their respective upstream terms.

| Model | Role | Upstream terms / licence | Notes |
|---|---|---|---|
| `hyperswap_zero`, `hyperswap` | Face swapper | FaceFusion model assets — non-commercial / research | `hyperswap_zero_256.onnx` is a local weight average of `1a`/`1b`/`1c`. |
| `inswapper_128` | Face swapper (`inswapper`) | InsightFace model terms — non-commercial research | |
| `alphaface` | Face swapper | FaceFusion model assets — non-commercial / research | |
| `xseg_zero`, `xseg` | Face mask | DeepFaceLab (`GPL-3.0`) / FaceFusion model assets | |
| `GPEN` 256 / 512 / 1024 / zero | Face enhancer | GPEN upstream terms — non-commercial / research | |
| `GFPGAN` | Face enhancer | Apache-2.0 | |
| `CodeFormer` | Face enhancer | S-Lab License 1.0 (non-commercial) | |
| `RestoreFormer++` | Face enhancer | RestoreFormer++ upstream terms — non-commercial / research | |
| `DMDNet` | Face enhancer | DMDNet upstream terms — non-commercial / research | |
| `buffalo_l` (detection, landmarks, recognition) | Face analysis | InsightFace model terms — non-commercial research | |
| `scrfd_34g_gnkps.onnx` | Face detector | InsightFace model terms — non-commercial research | |
| `hrffa.onnx` | Face landmark / alignment | FaceFusion model assets — non-commercial / research | |
| `CLIP` ViT-B/16 (`ViT-B-16.pt`) | Image–text masking | MIT (OpenAI CLIP) | Bundled under `app\models\CLIP\ViT-B-16.pt`. |
| CLIPSeg (`rd64-uni-refined.pth`) | Text-prompt masking | MIT (CLIPSeg) | |
| `transnetv2.onnx` | Shot-boundary detection | MIT (TransNetV2, Souček & Lokoč) | |

## 5. Engine lineage

The swap engine (`app/roop`) builds on roop-unleashed-wip and roop-unleashed. Their licence terms apply to the code derived from them, in addition to the AGPL-3.0 that covers Recast's code. See the upstream repositories for those terms: https://github.com/Adutchguy/roop-unleashed-wip and https://github.com/C0untFloyd/roop-unleashed.

## 6. Source availability

- Recast's corresponding source code is published with the release at the project's repository (https://github.com/rishabh4496/recast), at the tag matching this version.
- The FFmpeg source for the shipped build (`2026-05-13-git-a327bc0561`) is available from https://ffmpeg.org/download.html.
- Upstream sources for the other components are listed in sections 1–4 above.
