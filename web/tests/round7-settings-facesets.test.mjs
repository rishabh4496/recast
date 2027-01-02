import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const root = new URL("../src/", import.meta.url);
const source = (path) => readFile(new URL(path, root), "utf8");

test("BackupSection filters restore ids to checked parts, refreshes projects/results, and cleans up unmounted checks", async () => {
  const tsx = await source("settings/BackupSection.tsx");
  // Unmounted check upload must drop the server-side temp backup
  assert.match(tsx, /if \(!mounted\.current\) \{\s*void forgetCheck\(answer\.id\);\s*return;\s*\}/);
  // Restore `only` must ignore keys from unchecked parts
  assert.match(tsx, /part !== "settings" && wantedSet\.has\(part\)/);
  // Restore must guard against double submits via ref
  assert.match(tsx, /if \(!check \|\| restoreBusy\.current\) return;/);
  // Refresh after successful restore must reload projects and results (when output_dir changed) without disguising success
  assert.match(tsx, /if \(wantedSet\.has\("projects"\)\)/);
  assert.match(tsx, /api\.projects\(\)\.then\(\(projects\) => useStore\.setState\(\{ projects \}\)\)/);
  assert.match(tsx, /wantedSet\.has\("settings"\) && settings\.output_dir !== previousOutputDir/);
  assert.match(tsx, /await api\.results\(\)/);
  assert.match(tsx, /Promise\.allSettled\(refreshTasks\)/);
  // Drag leave must ignore transitions to child nodes
  assert.match(tsx, /onDragLeave=\{\(event\) => \{ if \(!event\.currentTarget\.contains\(event\.relatedTarget as Node \| null\)\) setDragging\(false\); \}\}/);
});

test("PhoneSection bumps refresh ticket on mutations, preserves Wi-Fi address on failure, and guards async actions", async () => {
  const tsx = await source("settings/PhoneSection.tsx");
  // Mutations invalidate any in-flight refresh response
  for (const fn of ["switchAccess", "startPairing", "rename", "removePhone", "addFolder", "unshare"]) {
    const start = tsx.indexOf(`const ${fn} =`);
    assert.ok(start >= 0, `missing ${fn}`);
    const body = tsx.slice(start, start + 500);
    assert.match(body, /ticket = \+\+latest\.current/, `${fn} must bump latest ticket`);
  }
  assert.match(tsx, /const stopPairing = async \(\) => \{\s*latest\.current\+\+;/);
  // Wi-Fi address select must not optimistically overwrite pairingAddress before startPairing succeeds
  assert.doesNotMatch(tsx, /setPairingAddress\(event\.target\.value\)/);
  // Double-submit and unmount guards for rename, unshare, chooseFolder
  assert.match(tsx, /if \(renamingNow\.current\) return;/);
  assert.match(tsx, /if \(unsharingNow\.current\) return;/);
  assert.match(tsx, /if \(pickerBusy\.current \|\| sharing\) return;/);
  assert.match(tsx, /const result = await api\.pickFolder\(\);\s*if \(!mounted\.current\) return;/);
  // Countdown interval stops once expired
  assert.match(tsx, /if \(expirySeconds\(expires\) <= current\) window\.clearInterval\(timer\);/);
  // Toggling phone access off clears stale editing/removing/fingerprint state
  assert.match(tsx, /if \(!on\) \{\s*pairingRef\.current = null;[\s\S]*?setShowFingerprint\(false\);/);
});

test("EngineSection prevents overlapping/unmounted faster polls, double-submits, and dropped thread resets", async () => {
  const tsx = await source("settings/EngineSection.tsx");
  // Poll loop must have alive + inFlight guards
  assert.match(tsx, /let alive = true;\s*let inFlight = false;/);
  assert.match(tsx, /if \(inFlight\) return;\s*inFlight = true;/);
  assert.match(tsx, /if \(!alive\) return;/);
  assert.match(tsx, /return \(\) => \{ alive = false; clearInterval\(timer\); \};/);
  // Faster engine install/remove must guard double-clicks and merge only faster_* fields
  assert.match(tsx, /if \(fasterBusyRef\.current\) return;/);
  assert.match(tsx, /disabled=\{!settings\.faster_can_remove \|\| fasterPending\}/);
  assert.match(tsx, /disabled=\{fasterPending\} onClick=\{\(\) => void changeFaster\("install"\)\}/);
  // Thread apply must still send reset when a prior request is in flight
  assert.match(tsx, /current\.threads === value && !threadsInFlight\.current/);
  assert.match(tsx, /if \(ticket !== threadsTicket\.current\) return;/);
});

test("ModelCard clears stale localError on state change, guards double-clicks, and validates retry action", async () => {
  const tsx = await source("settings/ModelCard.tsx");
  assert.match(tsx, /const actionBusyRef = useRef\(false\);/);
  assert.match(tsx, /if \(actionBusyRef\.current\) return;/);
  assert.match(tsx, /localError\.action === "download" && \(model\.installed \|\| isActiveNow\)/);
  assert.match(tsx, /localError\.action === "remove" && \(!model\.installed \|\| isActiveNow\)/);
  assert.match(tsx, /localError\.action === "stop" && !isActiveNow/);
  assert.match(tsx, /if \(localError\?\.action === "remove" && model\.installed && !isActive\)/);
  assert.match(tsx, /if \(localError\?\.action === "stop" && isActive\)/);
  assert.match(tsx, /if \(!model\.installed && !isActive\) void handleDownload\(\);/);
});

test("PresetsSection prevents false success toast, avoids closing another confirm, supports Escape, and disables row actions while deleting", async () => {
  const tsx = await source("settings/PresetsSection.tsx");
  // Must verify the saved preset id is new before showing success toast
  assert.match(tsx, /const beforeIds = new Set\(useStore\.getState\(\)\.presets\.map\(\(item\) => item\.id\)\);/);
  assert.match(tsx, /!beforeIds\.has\(last\.id\) && last\.name === clean && last\.emoji === cleanEmoji/);
  // Remove must guard concurrency and only clear its own confirmation on success
  assert.match(tsx, /if \(deleting !== null\) return;/);
  assert.match(tsx, /setConfirming\(\(current\) => \(current === preset\.id \? null : current\)\);/);
  // Edit form supports Escape to cancel
  assert.match(tsx, /if \(event\.key === "Escape" && !editSaving\)/);
  // Row actions are disabled while busy/deleting
  assert.match(tsx, /disabled=\{!options \|\| busy\}/);
  assert.match(tsx, /disabled=\{busy \|\| editSaving\}/);
  assert.match(tsx, /disabled=\{deleting !== null\}/);
});

test("LookSection TextSize slider resyncs draft when prefs.textSize changes externally", async () => {
  const tsx = await source("settings/LookSection.tsx");
  assert.match(tsx, /useEffect\(\(\) => \{ setDraft\(size\); \}, \[size\]\);/);
});

test("SetEditor rejects unknown drag IDs, syncs external name/note edits, and skips checks on empty sets", async () => {
  const tsx = await source("facesets/SetEditor.tsx");
  // reorder must reject negative/out-of-range indices (splice(-1, 1) bug)
  assert.match(tsx, /if \(from < 0 \|\| to < 0 \|\| from === to \|\| from >= ids\.length \|\| to >= ids\.length\) return;/);
  // Empty set must abort/clear check instead of calling checkFaceset
  assert.match(tsx, /if \(count === 0\) \{\s*running\.current\?\.abort\(\);/);
  assert.match(tsx, /const askCheck = \(\) => \{\s*if \(count === 0\) return;/);
  // Name and note inputs stay controlled and resync when not focused
  assert.match(tsx, /if \(!nameFocused\.current\) setNameDraft\(set\.name\);/);
  assert.match(tsx, /if \(!focused\.current\) setText\(note\);/);
  // Destructive/plan controls respect busy
  assert.match(tsx, /disabled=\{busy\} onClick=\{\(\) => setAsking\("set"\)\}>Delete set/);
  assert.match(tsx, /disabled=\{busy\} onClick=\{onLeaveOut\}>Keep it/);
  assert.match(tsx, /disabled=\{busy\} onClick=\{onPutBack\}>Remove it/);
});

test("FramePicker shows Scanning only during scans, guards stale findFaces and double-click addFace, and guards showModal", async () => {
  const tsx = await source("facesets/FramePicker.tsx");
  // Capture button label must depend on scanning, not adding
  assert.match(tsx, /\{scanning \? "Scanning…" : "Capture angles"\}/);
  assert.doesNotMatch(tsx, /\{adding \? "Scanning…" : "Capture angles"\}/);
  // StrictMode-safe showModal
  assert.match(tsx, /if \(dialog\.current && !dialog\.current\.open\) dialog\.current\.showModal\(\);/);
  // Ref guards for addFace and captureAngles
  assert.match(tsx, /if \(!target \|\| addingRef\.current\) return;/);
  assert.match(tsx, /if \(!target \|\| target\.kind !== "video" \|\| addingRef\.current\) return;/);
  // findFaces uses request ticket so late failures do not clobber a new frame
  assert.match(tsx, /const ticket = \+\+findTicket\.current;/);
  assert.match(tsx, /if \(!mounted\.current \|\| ticket !== findTicket\.current\) return;/);
  // Frame/clip changes are blocked while an angle scan is running
  assert.match(tsx, /disabled=\{scanning\} onChange=\{\(event\) => pickClip\(event\.target\.value\)\}/);
  assert.match(tsx, /disabled=\{last === 0 \|\| scanning\}/);
  assert.match(tsx, /if \(event\.ctrlKey \|\| event\.metaKey \|\| event\.altKey\) return;/);
});

test("Bulk locks actions during checkAll, skips post-unmount reload/notice, and reports export errors properly", async () => {
  const tsx = await source("facesets/Bulk.tsx");
  assert.match(tsx, /const locked = busy \|\| checking !== null;/);
  assert.match(tsx, /if \(locked \|\| stop\.current\) return;/);
  assert.match(tsx, /if \(!mounted\.current\) return;\s*setChecking\(null\);\s*await loadFacesets\(\);\s*if \(!mounted\.current\) return;/);
  assert.match(tsx, /disabled=\{locked\} aria-label="Tag for the selected sets"/);
  assert.match(tsx, /toast\(error instanceof Error \? error\.message : String\(error\), "error"\);/);
});

test("Shelf guards double Use/Create, prunes deleted tag filters, keeps toolbar visible while filtered, and ignores Escape in inputs", async () => {
  const tsx = await source("facesets/Shelf.tsx");
  assert.match(tsx, /if \(busy\) return;\s*const text = name\.trim\(\);/);
  assert.match(tsx, /if \(usingSet\.current\.has\(set\.id\)\) return;/);
  assert.match(tsx, /const kept = old\.tags\.filter\(\(tag\) => tags\.includes\(tag\)\);/);
  assert.match(tsx, /\(sets\.length > 1 \|\| filtered\) &&/);
  assert.match(tsx, /HTMLInputElement \|\| target instanceof HTMLTextAreaElement \|\| target instanceof HTMLSelectElement/);
});
