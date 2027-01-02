# Changelog

What changed in each version of Recast. The app shows this list in **Settings → About**, and each
release on GitHub carries its own section. Add the section for a new version before releasing it.

Format: `## vX.Y — YYYY-MM-DD`, then `###` headings with `-` points.

## v1.2 — 2027-01-02

### New
- **One-click update:** Recast downloads the update, closes, installs it and opens again by itself.
- **Version history:** Settings → About lists every version with what it added and fixed.
- New releases are noticed within five minutes, and whenever you come back to the window.

### Fixed: phone, settings, face sets, library and terminal
- A narrow window no longer scrolls sideways.
- Updating a face set in the cast can no longer wipe it or its face assignments.
- Cancelling an angle capture or a phone pairing now really cancels it.
- Escape cancels renaming a face set instead of saving it.
- Overlapping drops and uploads no longer unlock buttons early or lose what you typed.
- A backup is no longer downloaded again every time Settings is opened.

### Fixed: studio, editor, batch, convert and audit
- Audit charts no longer stretch off the page or disappear for short runs.
- Timeline trim, reorder and seek no longer get stuck when the pointer is lost.
- Keyboard shortcuts no longer act behind an open dialog.
- Time labels no longer show values like "60.0 s" or "59:60".
- Studio, Batch and Convert accept exactly the file types the engine can read.
- A quick backup no longer shows as still being made.
- Deleting a result on the phone no longer reopens or switches the viewer.
- The seek bar and panel dividers behave when a length is unknown or a second finger touches.

### Fixed: swapping and video
- Transparent TIFF pictures keep their transparency.
- A video replaced by another of the same name and date is read afresh, not from the old one's data.
- A short draft swap with Smart-Splice now comes out at the smaller draft size.
- A video that reports no usable frame rate no longer ends up with broken timing.
- A video file that is moved away during a job no longer stops the job with an error.
- Two-frame clips no longer move each face to the midpoint of the two frames.
- CLIP text masks work when the model runs on the graphics card.
- Face masks accept grey pictures.
- A damaged face-model cache is rebuilt instead of stopping the swap from starting.

### Fixed: server, queue and converter
- A link in the results folder can no longer show a file from outside that folder.
- Large face, sound and face-set uploads are refused while they arrive, not after filling the disk.
- A result can no longer be deleted while it is being converted.
- An update can no longer start while a backup is being made or restored.
- The overnight sleep or shutdown now waits for a job that is being resumed.
- A backup no longer finishes after you press Stop.
- Carrying on a stopped job at the wrong moment no longer loses its audit record.
- Audit speeds are right for resumed jobs and for batches that mix pictures and videos.
- Audit comparisons of mixed batches use all video sizes, not only the first video's.
- A stopped job is no longer reported as healthy, and the time left no longer counts finishing twice.
- A missed graphics card reading no longer hides that the card's memory was full.
- With two graphics cards, the other card's memory is no longer counted against the one in use.

### Fixed: Android app
- A photo taken for sharing is no longer deleted when the computer refuses it.
- One file that is too large no longer blocks the other files of the same share.
- A shared photo or video whose name has no file type is now accepted.
- Photos and videos taken inside the app are removed from its cache once the computer has them, and
  kept to be sent again when the sending fails.
- The progress notification counts only the swaps that are running, not the waiting ones.
- These come with the next build of the Android app; this installer does not update the phone app.

### Fixed: installer
- The last setup screen no longer says temporary files were removed when they were not.

## v1.1 — 2027-01-02

### New
- **Audit tab:** follows a running swap stage by stage, with time left, speed against your usual
  speed, time per model and graphics card charts.
- The Audit tab says what looks wrong: a slow model, a stalled swap, a full graphics card, other
  programs on the card, failed frames or a failed output check.

### Faster
- Long videos swap and convert much faster with the default models and the TensorRT engine. In
  testing, a 50,398-frame video took 28 minutes 27 seconds including conversion on an RTX 4070.

### Fixed
- Viewing a result after changing the output folder could delete the old results folder.
- Many fixes in swapping, the job queue, media handling, the screens, phone pairing and the installer.

## v1.0 — 2027-01-02

### New
- **Saved face library:** faces can be saved from the cast and come back every time Recast starts.
- **Convert after swapping:** a finished swap is converted automatically, and the unconverted file
  is removed once the new one passes its checks.
- The audit report is saved to your Downloads folder.
- A terminal and an audit page inside the app, and a redesigned installer.
- Updates no longer need a GitHub token.

### Fixed
- Clicks on face cards getting lost.
- A crash when comparing job reports that had no timings yet.

## v0.4.6 — 2027-01-01

### New
- A 7 MB online installer that downloads the engine and models from their official sources and
  checks every file. No account needed.
- Uninstalling removes the downloaded engine and keeps your model folder.

### Fixed
- A model folder set with `RECAST_MODELS_DIR` is now used when models are built offline.

## v0.4.5 — 2027-01-01

### New
- A Windows installer that does not need Pinokio, with a choice of model folder and extra models.
- In-app updates from GitHub.
- TensorRT is the default engine when it is ready, with CUDA as the fallback.

### Faster
- Less graphics memory used, and faster tracking, compositing and video writing.

### Fixed
- Rotated videos are shown the right way up.

## v0.4.4 — 2026-12-30

### New
- Converter profiles A, B and C with size and quality estimates.
- Clear descriptions for the graphics card, model, backup, file, phone and licence settings.
- Android app 1.0.10.

### Fixed
- A better size estimate for higher-quality conversions.

## v0.4.3 — 2026-12-30

### Faster
- Stretches without a face are copied through without re-encoding.
- A pool of two TensorRT contexts and batched processing.

### Fixed
- Noses and lips drifting, and double chins, on steep side views.
- Closed eyes and blinks are kept, including on side views.
- Tighter upload limits and file boundaries.
- Android 1.0.9: duplicate shared files, upload time-outs and reload loops.

## v0.4.2 — 2026-12-30

### New
- Better face-angle capture and frame selection.

### Fixed
- Old frame previews are cancelled, and finished videos are no longer rejected over a missing
  frame or audio track.
- Android 1.0.8: shared media import, pairing recovery, upload clean-up and time-outs.

## v0.4.1 — 2026-12-30

### New
- The preview shows how long each step took.

### Faster
- Blending the new face takes 20 ms instead of 55 ms.

### Fixed
- Faces that show only briefly are no longer skipped.
- A trimmed MKV keeps its sound in step with the picture.
- Resuming a stopped render, and the check of finished videos.

## v0.4.0 — 2026-12-29

### New
- Videos render in four stages (scan, prepass, swap, finalize) with a short report.
- Stretches without a face are found and written through.
- Finished videos are checked before they are saved.

### Faster
- The timeline, preview and uploads.

### Fixed
- Clicks on the timeline.

## v0.3.1 — 2026-12-29

### Fixed
- Pinokio notices when Recast is ready and opens it in its own window.
- The top bar and Settings → About show the running version and its date.
- Android 1.0.5: a fresh build that installs over the earlier app.

## v0.3.0 — 2026-12-28

### New
- The first Android app: swap from the phone, send files with the Share menu and get told when a
  swap is done.
- A Models page with sizes, downloads and clean-up.
- A live terminal, and faster updates that install only what changed.
- HyperSwap Zero, GPEN Zero and XSeg Zero are the standard models.
