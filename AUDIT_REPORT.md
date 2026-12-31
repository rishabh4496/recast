# Recast repository audit

**Audit date:** 2026-12-31
**Revision audited:** `master`, including the pipeline lifecycle follow-up listed below
**Result:** implemented and verified fixes across the backend, swap engine, model setup, React client, and Pinokio scripts. This is a broad engineering audit, not a proof that every possible input, control, device, or media file is bug-free.

## Scope

- Job execution, resume, finalization, publication, and restart recovery.
- Media and faceset input validation, corrupt archives, image decoding, and resource limits.
- Model acquisition, download integrity, checkpoint loading, and CUDA setup checks.
- React paint persistence, phone dialogs and result viewer keyboard behavior, and settings/results UI.
- Pinokio update and setup marker behavior.
- Python, web, dependency, and browser visual checks.
- A short GPU workload measurement and review of the existing long-run timing evidence.

Independent review passes covered backend behavior, frontend behavior, and setup/operations. A dedicated pipeline lifecycle review prompted the final follow-up fixes below.

## Changes made

- Made output publication safer across volumes and concurrent workers. Added durable job publication records so a restart can distinguish files that were actually published from stale metadata, and can republish a missing output without retaining duplicate rows.
- Tightened finalization and redo handling so joined output is checked before it is published and failures get a specific stage status.
- Hardened face image and `.fsz` handling against malformed or oversized images and damaged compressed archives; reduced the aggregate face-set decoded-image limit to about 300 MB.
- Added shared image verification for supported image inputs and previews, including safe handling of malformed animated WebP.
- Pinned mutable Hugging Face model URLs to revisions and added SHA-256 verification for the supported downloads. Changed local PyTorch checkpoint loads to `weights_only=True`.
- Updated the CUDA dependency pair to PyTorch 2.13.0 / torchvision 0.28.0 with CUDA 12.6, checked the exact installed build, pinned ONNX 1.22.0, and constrained `ml-dtypes` to preserve the engine’s NumPy 1.x stack.
- Validated persisted paint strokes before use and improved keyboard focus containment and dismissal for phone dialogs and the result viewer.
- Made the Studio and Batch views distinguish finalization from frame work, label frame-based ETA as swap time, and keep the newest non-resumable failure visible when newer jobs exist.
- Added visible in-flight cancel and pause/resume states across desktop, batch, and phone queue controls; duplicate queue actions are ignored until the current request finishes. Cancel, queue pause, queue resume, and start requests time out after 45 seconds so a lost response cannot leave controls disabled indefinitely. Pinokio's queue ETA now explicitly says `swap work`.
- Corrected the README’s video-stage description: prepass overlaps swapping, but the default Smart-Splice path scans the source first; final verification and saving happen after swap work.
- Added visible start-request state and a 45-second start timeout, connection-loss and stale-update notices, confirmations before deleting clips or face sources, and backup-state resync from reconnect `hello` events. Clarified that the Studio pause control pauses the queue.
- Captured engine choice, precision, thread count, model-retention setting, and the latest TensorRT note in each new swap audit. Audit History labels the note as aggregate because it is not reliable per-model telemetry. Settings reads the live fallback note, and TensorRT installation is blocked while the running engine is configured to use it.
- Made Pinokio updates use fast-forward-only pulls and invalidate setup readiness before an update, with restoration of the prior marker when the pull fails.
- Migrated normal installs to Python 3.12 while retaining Python 3.10 only for an existing installation's update step. Added a locally built CPython 3.12 InsightFace wheel, runtime-specific dependency markers, an ABI-aware TensorRT check, and a Pinokio readiness marker that requires the new runtime.
- Made TensorRT-only setup preserve the core readiness markers and retain cached TensorRT engine plans when refreshing the optional packages. Corrected the pipeline verification harness to select reference results and videos for the requested CUDA or TensorRT engine.
- Added a source-pinned CPython 3.12 InsightFace wheel build script. It checks the source archive hash, verifies the wheel's `RECORD` entries, and imports the native extension before replacing the vendored wheel.
- Changed Pinokio's reinstall action to recreate only `app/env`; models and user files remain in `app/models` and `data`.
- Corrected the README's disk-space minimum to match the 12 GiB PyTorch setup check and explained that existing Python 3.10 installs need **Install** after **Update** to migrate to Python 3.12.
- Added a read-only install preflight for disk space, Node.js, npm, and FFmpeg before Pinokio removes the existing environment. Python 3.10 updates now exit with migration guidance, Pinokio labels the needed action **Install Python 3.12**, and translated runtime errors point to the same repair action. The preflight command works without the normal setup log.
- Preserved legacy part files and v2 segment checkpoints in server-managed job folders until final output verification. On verification failure, Carry on now invalidates the target's completed state and removes the rejected join so it can be assembled again; damaged or missing legacy checkpoints reset that target for a full retry. Standalone runs still clean their checkpoints.
- Restricted unfinished-result lookup to supported image and video extensions so a `.splice.json` report cannot be selected as the rendered video. When a websocket client's event queue is full, terminal job snapshots evict the oldest nonterminal event; a full queue no longer drops terminal job updates.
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
- Web suite after the latest audit changes: **71 tests passed**; TypeScript check and production build completed.
- Follow-up verification: **27** Pinokio screen and terminal tests passed, including queue ETA wording; the web suite and production build passed again after pending-action and timeout changes.
- Current installed-environment checks: **74** resume, finalization, and pipeline tests plus **41** setup and TensorRT tests passed on the app Python 3.10 environment. Its `pip check` reported no broken requirements.
- Latest focused setup, TensorRT, and translated-error run: **59 tests passed** on the app Python 3.10 environment.
- Follow-up pipeline regression run across `test_job_finalize`, `test_pipeline`, `test_ws2`, and `test_resume`: **84 tests passed** on the app Python 3.10 environment. This covers failed-verification carry-on, retained and missing checkpoints, sidecar result selection, and terminal websocket delivery under queue pressure.
- Current `npm audit --audit-level=moderate`: zero vulnerabilities. Node syntax checks passed for the five Pinokio scripts (`pinokio.js`, `start.js`, `update.js`, `reset.js`, and `install.js`).
- Live `python -m server.setup --preflight` passed in the existing Python 3.10 environment. Node assertions passed for fresh-install, Python 3.12 migration, and ready menu labels, and verified preflight runs before `app/env` removal.
- Focused API, runtime snapshot, and audit persistence checks: **34 tests passed** on the installed Python 3.10 Pinokio environment. The full Python 3.12 suites remain the separate **549 server / 229 engine** results recorded above.
- `pip check` in the disposable Python 3.12 environment: no broken requirements.
- CUDA/model runtime imports passed with `torch 2.13.0+cu126`, `torchvision 0.28.0+cu126`, `onnx 1.22.0`, `ml-dtypes 0.5.4`, and `numpy 1.26.4`.
- `git diff --check` and JavaScript syntax checks for the Pinokio scripts passed.
- `npm audit`: zero known web dependency vulnerabilities.
- Live browser audit reached the installed Recast backend on port 42003 (build `ecad4c7`) with no console or network errors. Batch showed a completed 55,348-frame job marked **Needs retry**, with **Finalize current stage** and 55,348 preview frames available. The Pinokio proxy on port 8601 returned `ERR_EMPTY_RESPONSE`. This was an older installed backend, so it does not verify the latest workspace source or the recent UI changes.

## Remaining risks and limits

- Python 3.10 reached end of security support on 2026-10-01. It remains supported by setup only so an old install can complete its update and expose the Python 3.12 **Install** action. Pillow 13 requires Python 3.11 or newer. The Python 3.12 environment has the single Pillow ImageMath advisory described above; the Pillow 13.1 fix was not available at audit time. See the [Python release status](https://devguide.python.org/versions/), [Pillow Python support table](https://pillow.readthedocs.io/en/stable/installation/python-support.html), [Pillow advisory](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9), and [Pillow release notes](https://pillow.readthedocs.io/en/latest/releasenotes/).
- The recorded 24.2-24.9 fps values were in-progress readings, not completed-run averages. The final TensorRT pair completed 600 frames in 23.6575 s and 22.7675 s (**25.36 and 26.35 fps**), projecting to about **36.4 and 35.0 minutes** for 55,348 frames before accounting for workload differences. This 600-frame, single-clip benchmark is not a defensible end-to-end estimate for a 55,348-frame, two-face job. The reported 67-minute duration is **13.77 fps end-to-end**, close to a recorded warm two-face CUDA result of **13.582 fps** (67.9-minute straight-line projection). The recorded warm two-face TensorRT result was 19.161 fps (48.1 minutes). Reaching 30-35 minutes requires 26.4-30.8 end-to-end fps. The current server default is CUDA; the workspace's legacy settings file has no engine selection and its two threads migrate to three. This supports, but does not prove, the CUDA explanation for the old Pinokio run. Its engine, thread count, face density, and scan/finalize duration are not recorded. Supporting evidence is in [P2-TrackA.md](.swarm/reports/P2-TrackA.md) and [P4-A1.md](.swarm/reports/P4-A1.md).
- By default, Auto Smart-Splice performs a synchronous scan over the full source before swapping starts. The live FPS/ETA starts with the first completed swap frame and estimates remaining swap work; it excludes model load and the pre-scan, and it does not include later verification/publication time. The full-job report’s `effective_fps` uses wall time from job start through finalization. The scan’s cost for a 55k-frame input was not measured, and the earlier 600-frame benchmark did not establish its performance at that scale.
- The visually inspected backend was the older installed build `ecad4c7`; no current-source, real-media, full-pipeline integration run was available. A 50,000-frame GPU job was not started because the existing Pinokio process was already using the GPU, and starting another heavy job would interfere with it.
- The visual pass checked Studio, Settings, and the existing Batch failure state. It was not an exhaustive click-through of every control or a cross-device accessibility certification. The latest pending-action UI code has compile, timeout, and state-lifecycle coverage, but no current-source screenshot was obtained because the Pinokio proxy returned `ERR_EMPTY_RESPONSE`.

The CUDA wheel pair follows the [official PyTorch 2.13.0 installation matrix](https://pytorch.org/get-started/previous-versions/).
