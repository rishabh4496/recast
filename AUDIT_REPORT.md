# Recast repository audit

**Audit date:** 2026-12-31
**Revision audited:** follow-up changes based on `master` at `1abe704`
**Result:** implemented and verified fixes across the backend, swap engine, model setup, React client, and Pinokio scripts. This is a broad engineering audit, not a proof that every possible input, control, device, or media file is bug-free.

## Scope

- Job execution, resume, finalization, publication, and restart recovery.
- Media and faceset input validation, corrupt archives, image decoding, and resource limits.
- Model acquisition, download integrity, checkpoint loading, and CUDA setup checks.
- React paint persistence, phone dialogs and result viewer keyboard behavior, and settings/results UI.
- Pinokio update and setup marker behavior.
- Python, web, dependency, and browser visual checks.
- A short GPU workload measurement and review of the existing long-run timing evidence.

Three independent review passes covered backend behavior, frontend behavior, and setup/operations.

## Changes made

- Made output publication safer across volumes and concurrent workers. Added durable job publication records so a restart can distinguish files that were actually published from stale metadata, and can republish a missing output without retaining duplicate rows.
- Tightened finalization and redo handling so joined output is checked before it is published and failures get a specific stage status.
- Hardened face image and `.fsz` handling against malformed or oversized images and damaged compressed archives; reduced the aggregate face-set decoded-image limit to about 300 MB.
- Added shared image verification for supported image inputs and previews, including safe handling of malformed animated WebP.
- Pinned mutable Hugging Face model URLs to revisions and added SHA-256 verification for the supported downloads. Changed local PyTorch checkpoint loads to `weights_only=True`.
- Updated the CUDA dependency pair to PyTorch 2.13.0 / torchvision 0.28.0 with CUDA 12.6, checked the exact installed build, pinned ONNX 1.22.0, and constrained `ml-dtypes` to preserve the engine’s NumPy 1.x stack.
- Validated persisted paint strokes before use and improved keyboard focus containment and dismissal for phone dialogs and the result viewer.
- Made Pinokio updates use fast-forward-only pulls and invalidate setup readiness before an update, with restoration of the prior marker when the pull fails.
- Migrated normal installs to Python 3.12 while retaining Python 3.10 only for an existing installation's update step. Added a locally built CPython 3.12 InsightFace wheel, runtime-specific dependency markers, an ABI-aware TensorRT check, and a Pinokio readiness marker that requires the new runtime.
- Made TensorRT-only setup preserve the core readiness markers and retain cached TensorRT engine plans when refreshing the optional packages. Corrected the pipeline verification harness to select reference results and videos for the requested CUDA or TensorRT engine.
- Added a source-pinned CPython 3.12 InsightFace wheel build script. It checks the source archive hash, verifies the wheel's `RECORD` entries, and imports the native extension before replacing the vendored wheel.
- Changed Pinokio's reinstall action to recreate only `app/env`; models and user files remain in `app/models` and `data`.
- Extracted cross-volume detection into a helper so Windows drive behavior can be tested without redirecting Python's global temporary-directory paths. Made the active-download cancellation test hold the transfer until the stop request is observed.

## Python 3.12 migration verification

- Built `app/vendor/insightface-0.7.3-cp312-cp312-win_amd64.whl` from the InsightFace 0.7.3 source archive (SHA-256 `f191f719612ebb37018f41936814500544cd0f86e6fcd676c023f354c668ddf7`) with the pinned setuptools, wheel, Cython, and NumPy build dependencies in `scripts/build_insightface_cp312.ps1`. The current vendored wheel SHA-256 is `338b4fe6a1287f1dcd538e81a3dcd30fcd6718f620fd1f35cf27fbf2d278e582`; its `RECORD` hashes and sizes were verified and its native extension imported in a disposable CPython 3.12 environment. The installed MSVC toolchain is not pinned, so rebuilding may produce a different binary hash.
- Verified imports for InsightFace 0.7.3, PyTorch 2.13.0+cu126, torchvision 0.28.0+cu126, ONNX 1.22.0, ONNX Runtime 1.19.0, Pillow 13.0.0, and filelock 4.6.1. PyTorch reported CUDA available; ONNX Runtime listed TensorRT, CUDA, and CPU providers.
- Downloaded the pinned TensorRT RTX packages for Windows CPython 3.12 into a disposable folder, installed and imported the native bindings, and confirmed Recast's TensorRT readiness check accepted the CPython 3.12 extension.
- Setup, TensorRT, and pipeline-baseline unit tests: **37 passed on Python 3.10 and 37 passed on Python 3.12**.
- `pip check`: no broken requirements. `pip-audit`: one finding, Pillow 13.0.0 `CVE-2026-137940`, which requires an ImageMath integer divide or modulo against `-1` on mode-I image values. Recast has no `ImageMath` calls. The pinned CUDA PyTorch packages are not available to pip-audit on PyPI and were skipped by that tool.
- The Python 3.12 migration was verified in a disposable environment. The already-installed Pinokio app was not replaced or restarted; its existing Python 3.10 environment remains until the new source is pulled and **Install** is run.

## Verification

- Server suite on Python 3.12 after the follow-up fixes: **549 tests passed** (163.797 seconds).
- Engine suite on Python 3.12: **229 tests passed**.
- Web suite: **60 tests passed**; TypeScript check and production build completed.
- `pip check` in the disposable Python 3.12 environment: no broken requirements.
- CUDA/model runtime imports passed with `torch 2.13.0+cu126`, `torchvision 0.28.0+cu126`, `onnx 1.22.0`, `ml-dtypes 0.5.4`, and `numpy 1.26.4`.
- `git diff --check` and JavaScript syntax checks for the Pinokio scripts passed.
- `npm audit`: zero known web dependency vulnerabilities.
- Browser check: the current React Studio and Settings pages rendered against the already-installed Pinokio backend. The pages showed no browser console or network errors during the check.

## Remaining risks and limits

- Python 3.10 reached end of security support on 2026-10-01. It remains supported by setup only so an old install can complete its update and expose the Python 3.12 **Install** action. Pillow 13 requires Python 3.11 or newer. The Python 3.12 environment has the single Pillow ImageMath advisory described above; the Pillow 13.1 fix was not available at audit time. See the [Python release status](https://devguide.python.org/versions/), [Pillow Python support table](https://pillow.readthedocs.io/en/stable/installation/python-support.html), [Pillow advisory](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9), and [Pillow release notes](https://pillow.readthedocs.io/en/latest/releasenotes/).
- A short benchmark measured roughly **24.2–24.9 frames/second** on this machine; straight-line extrapolation to 55,348 frames is about **37–38 minutes**. This is not an end-to-end guarantee and does not reproduce the user’s reported 67-minute run. Scan/pre-pass, model startup, encode/finalize, output verification, and disk publication can add time. The installed Pinokio backend was older than the audited source and did not expose the audit timing endpoint, so the exact stage breakdown for that historical run could not be recovered.
- The live UI check used the installed older backend because the current source backend was not running. It verifies current frontend rendering, but not a current-source, real-media, full-pipeline integration run. A 50,000-frame GPU job was not started: the existing Pinokio process was already using the GPU, and starting another heavy job would interfere with it.
- The visual pass checked the Studio and Settings pages. It was not an exhaustive automated click-through of every control or a cross-device accessibility certification.

The CUDA wheel pair follows the [official PyTorch 2.13.0 installation matrix](https://pytorch.org/get-started/previous-versions/).
