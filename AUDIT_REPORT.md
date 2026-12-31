# Recast repository audit

**Audit date:** 2026-12-31
**Revision audited:** working tree based on `master`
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

## Verification

- Server suite: **540 tests passed** (192.493 seconds).
- Engine suite: **229 tests passed** (72.888 seconds).
- Web suite: **60 tests passed**; production build completed.
- `pip check`: no broken requirements.
- CUDA/model runtime imports passed with `torch 2.13.0+cu126`, `torchvision 0.28.0+cu126`, `onnx 1.22.0`, `ml-dtypes 0.5.4`, and `numpy 1.26.4`.
- `git diff --check` and JavaScript syntax checks for the Pinokio scripts passed.
- `npm audit`: zero known web dependency vulnerabilities.
- Browser check: the current React Studio and Settings pages rendered against the already-installed Pinokio backend. The pages showed no browser console or network errors during the check.

## Remaining risks and limits

- `pip-audit` reports **87 known advisory records** in the installed Python environment: 44 for `filelock 4.1.0` and 43 for `Pillow 12.3.0`. They remain unresolved in this change because the runtime is still tied to Python 3.10 and the bundled InsightFace wheel is CPython 3.10-specific. Python 3.10 reached end of security support on 2026-10-01; upgrading Python and replacing/rebuilding that wheel is a required follow-up before claiming a clean Python security posture. Pillow 13 no longer supports Python 3.10. See the [Python release status](https://devguide.python.org/versions/), [Pillow Python support table](https://pillow.readthedocs.io/en/stable/installation/python-support.html), and [filelock 4.3.0 metadata](https://pypi.org/project/filelock/4.3.0/).
- A short benchmark measured roughly **24.2–24.9 frames/second** on this machine; straight-line extrapolation to 55,348 frames is about **37–38 minutes**. This is not an end-to-end guarantee and does not reproduce the user’s reported 67-minute run. Scan/pre-pass, model startup, encode/finalize, output verification, and disk publication can add time. The installed Pinokio backend was older than the audited source and did not expose the audit timing endpoint, so the exact stage breakdown for that historical run could not be recovered.
- The live UI check used the installed older backend because the current source backend was not running. It verifies current frontend rendering, but not a current-source, real-media, full-pipeline integration run. A 50,000-frame GPU job was not started: the existing Pinokio process was already using the GPU, and starting another heavy job would interfere with it.
- The visual pass checked the Studio and Settings pages. It was not an exhaustive automated click-through of every control or a cross-device accessibility certification.

The CUDA wheel pair follows the [official PyTorch 2.13.0 installation matrix](https://pytorch.org/get-started/previous-versions/).
