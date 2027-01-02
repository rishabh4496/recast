import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

globalThis.window = {
  clearInterval,
  clearTimeout,
  setInterval,
  setTimeout,
  addEventListener: () => {},
  removeEventListener: () => {},
};
globalThis.localStorage = {
  getItem: () => null,
  setItem: () => {},
};
globalThis.location = new URL("http://localhost/");
globalThis.matchMedia = () => ({ matches: false });
globalThis.document = {
  addEventListener: () => {},
  hidden: false,
  removeEventListener: () => {},
};

const { formatClock, buildLayout, buildTicks } = await import("../src/editor/track.ts");
const { useStore } = await import("../src/store.ts");
const { useEditor } = await import("../src/editor/store.ts");

const root = new URL("../src/", import.meta.url);
const source = (path) => readFile(new URL(path, root), "utf8");

const makeVideo = (id, name = `${id}.mp4`, frames = 300, fps = 30) => ({
  id, name, kind: "video", width: 1920, height: 1080, frames, fps, duration: frames / fps,
});
const makePhoto = (id, name = `${id}.png`) => ({
  id, name, kind: "image", width: 1200, height: 800, frames: 1, fps: 0, duration: 0,
});

function resetEditor(targets = []) {
  useEditor.getState().hold(false);
  useEditor.setState({
    clips: [],
    selected: null,
    time: 0,
    playing: false,
    cropping: false,
    shape: null,
    past: [],
    future: [],
    editId: null,
    busy: null,
  });
  useStore.setState({ targets, toasts: [] });
}

test("formatClock rolls tenths over to the next second and minute instead of producing .10", () => {
  let t = 0;
  for (let i = 0; i < 10; i++) t += 0.1;
  assert.equal(formatClock(t, true), "0:01.0");
  assert.equal(formatClock(59.9999999, true), "1:00.0");
  assert.equal(formatClock(Number.NaN, true), "0:00.0");
  assert.equal(formatClock(Number.POSITIVE_INFINITY, false), "0:00");

  // Also prove buildTicks at step = 0.1 never emits a label ending in ".10".
  const video = makeVideo("v-ticks", "ticks.mp4", 60, 30);
  const targets = new Map([[video.id, video]]);
  const layout = buildLayout([{
    key: "c1", target_id: video.id, start: 0, end: 60, speed: 1, volume: 1, turn: 0, mirror: false, flip: false, crop: null,
  }], targets, 800, 1600);
  const ticks = buildTicks(layout, 0, 1600);
  assert.ok(ticks.length > 0);
  for (const tick of ticks) {
    if (tick.label) assert.doesNotMatch(tick.label, /\.10$/);
  }
});

test("editor split ignores photos without showing a misleading trim toast", () => {
  const photo = makePhoto("p1", "portrait.png");
  resetEditor([photo]);
  useEditor.getState().add([photo.id]);
  useStore.setState({ toasts: [] });

  useEditor.getState().split();
  assert.equal(useEditor.getState().clips.length, 1);
  assert.equal(useStore.getState().toasts.length, 0);
});

test("editor add warns when videos are dropped alongside a photo in an empty edit", () => {
  const video = makeVideo("v1", "clip.mp4");
  const photo = makePhoto("p1", "shot.png");
  resetEditor([video, photo]);

  useEditor.getState().add([video.id, photo.id]);
  assert.equal(useEditor.getState().clips.length, 1);
  assert.equal(useEditor.getState().clips[0].target_id, photo.id);
  assert.ok(useStore.getState().toasts.some((t) => /photo/i.test(t.text)));
});

test("editor addFiles ignores an empty file list without entering busy state", async () => {
  resetEditor([]);
  await useEditor.getState().addFiles([]);
  assert.equal(useEditor.getState().busy, null);
  assert.equal(useStore.getState().toasts.length, 0);
});

test("editor resets locked crop shape when switching to a different clip", () => {
  const v1 = makeVideo("v1", "one.mp4");
  const v2 = makeVideo("v2", "two.mp4");
  resetEditor([v1, v2]);
  useEditor.getState().add([v1.id, v2.id]);
  const [c1, c2] = useEditor.getState().clips;

  useEditor.getState().select(c1.key);
  useEditor.getState().setShape(9 / 16);
  assert.equal(useEditor.getState().shape, 9 / 16);

  useEditor.getState().select(c2.key);
  assert.equal(useEditor.getState().shape, null);

  useEditor.getState().setShape(4 / 5);
  useEditor.getState().open(v1.id);
  assert.equal(useEditor.getState().shape, null);

  useEditor.getState().setShape(1);
  useEditor.getState().clear();
  assert.equal(useEditor.getState().shape, null);
});

test("CropFrame releases hold on unmount, guards zero box, skips no-op edits, and ignores perpendicular knob arrows", async () => {
  const tsx = await source("editor/CropFrame.tsx");
  assert.match(tsx, /useEffect\([\s\S]*hold\(false\)/);
  assert.match(tsx, /box\.width\s*<=\s*0\s*\|\|\s*box\.height\s*<=\s*0/);
  assert.match(tsx, /sameCrop\(/);
  assert.match(tsx, /knob\.x === 0 && way\[0\] !== 0/);
});

test("Player does not blacklist valid videos on MEDIA_ERR_ABORTED and guards missing clip/target/duration", async () => {
  const tsx = await source("editor/Player.tsx");
  assert.match(tsx, /code === MediaError\.MEDIA_ERR_DECODE \|\| code === MediaError\.MEDIA_ERR_SRC_NOT_SUPPORTED/);
  assert.doesNotMatch(tsx, /error\?\.code !== MediaError\.MEDIA_ERR_NETWORK\) return giveUp/);
  assert.match(tsx, /const active = state\(\)\.clips\[at\];\s*if \(!active\) return;/);
  assert.match(tsx, /sound\.duration > 0/);
  assert.match(tsx, /audio\.resume\(\)\.catch/);
});

test("EditStage clears stale still frames, stops decode when unwanted/unmounted, recovers on decode error, and ignores empty drops", async () => {
  const tsx = await source("editor/EditStage.tsx");
  assert.match(tsx, /if \(!files\.length\) return;/);
  assert.match(tsx, /if \(!clip \|\| !target\)/);
  assert.match(tsx, /setStill\(null\)/);
  assert.match(tsx, /wish\.current = null/);
  assert.match(tsx, /target\.kind === "image" \|\| failed/);
  assert.match(tsx, /alive = useRef\(true\)/);
});

test("Tools avoids no-op undo entries and stale lockedRatio after undo/redo", async () => {
  const tsx = await source("editor/Tools.tsx");
  assert.match(tsx, /if \(clip\.crop !== null\) store\(\)\.changeClip\(clip\.key, \{ crop: null \}\)/);
  assert.match(tsx, /if \(clamped !== value\) onCommit\(clamped\)/);
  assert.match(tsx, /lastWritten = useRef<\{ width: number; height: number \} \| null>\(null\)/);
});

test("Strip resets stale zoom when cleared and cleans up trim hold/capture", async () => {
  const tsx = await source("editor/Strip.tsx");
  assert.match(tsx, /if \(!hasClips && zoom !== null\) setZoom\(null\)/);
  assert.match(tsx, /trimElRef/);
  assert.match(tsx, /if \(trimActiveRef\.current\) hold\(false\)/);
});

test("Bin disables result Add while busy adding and skips post-unmount add", async () => {
  const tsx = await source("editor/Bin.tsx");
  assert.match(tsx, /disabled=\{addingResult !== null \|\| adding\}/);
  assert.match(tsx, /if \(!mountedRef\.current\) return;/);
});

test("Jobs disables Pause queue now and Queue Cancel while cancelPending, clamps non-finite progress, and clears Shelf timer", async () => {
  const tsx = await source("jobs/Jobs.tsx");
  assert.match(tsx, /disabled=\{stopping \|\| cancelPending \|\| Boolean\(queueActionPending\) \|\| job\.can_cancel === false\}[\s\S]*Pause queue now/);
  assert.match(tsx, /Number\.isFinite\(job\.progress\)/);
  assert.match(tsx, /clearTimeout\(arrivedTimer\.current\)/);
  assert.match(tsx, /cancelPending\[job\.id\]/);
});

test("useJobStale tracks progress, preview_frames, and stage progress/detail updates", async () => {
  const ts = await source("jobs/job-status.ts");
  assert.match(ts, /job\.progress/);
  assert.match(ts, /job\.preview_frames/);
  assert.match(ts, /stage\.detail/);
});

test("Editor useKeys guards non-Element event targets", async () => {
  const tsx = await source("editor/Editor.tsx");
  assert.match(tsx, /event\.target instanceof Element/);
});

test("SavePanel disables Edit it while busy, tools.css and jobs.css handle long text and narrow headers", async () => {
  const savePanel = await source("editor/SavePanel.tsx");
  const toolsCss = await source("editor/tools.css");
  const jobsCss = await source("jobs/jobs.css");
  assert.match(savePanel, /disabled=\{busy !== null\} onClick=\{\(\) => openResult\(result\)\}/);
  assert.match(toolsCss, /\.tool-foot\s*\{[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\)/);
  assert.match(toolsCss, /\.tool-error\s*\{[^}]*overflow-wrap:\s*anywhere/);
  assert.match(jobsCss, /\.job-running-top h3\s*\{[^}]*min-width:\s*0/);
});

test("Strip ruler right-aligns end timestamp inside the track and prevents overlap with the previous label", async () => {
  const stripTsx = await source("editor/Strip.tsx");
  const stripCss = await source("editor/strip.css");
  const appCss = await source("app.css");
  assert.match(stripTsx, /is-end/);
  assert.match(stripCss, /\.strip-tick\.is-end span\s*\{[^}]*left:\s*auto;\s*right:\s*4px;/);
  assert.match(appCss, /\.jobs-box\s*\{[^}]*max-height:\s*max\(calc\(100% - 250px\), 160px\)/);

  // Match the 1280x720 live sweep: 3s clip across 1233px.
  const clip3s = makeVideo("v-3s", "clip.mp4", 90, 30);
  const targets = new Map([[clip3s.id, clip3s]]);
  const layout = buildLayout([{
    key: "c3", target_id: clip3s.id, start: 0, end: 90, speed: 1, volume: 1, turn: 0, mirror: false, flip: false, crop: null,
  }], targets, null, 1233);
  const ticks = buildTicks(layout, 0, 1233);
  const labeled = ticks.filter((tick) => tick.label);
  const last = labeled.at(-1);
  assert.ok(last);
  assert.ok(last.x <= layout.totalWidth);
  assert.doesNotMatch(last.label, /\.10$/);
  if (last.x > layout.totalWidth - 52 && labeled.length >= 2) {
    const prev = labeled.at(-2);
    assert.ok(last.x - prev.x >= 102, `expected >= 102px gap before right-aligned end tick, got ${last.x - prev.x}`);
  }
  // When a step lands on the end edge far enough from the prior label, it stays labeled and right-aligned.
  const clipExact = makeVideo("v-exact", "exact.mp4", 30, 30);
  const exactTargets = new Map([[clipExact.id, clipExact]]);
  const exactLayout = buildLayout([{
    key: "ce", target_id: clipExact.id, start: 0, end: 30, speed: 1, volume: 1, turn: 0, mirror: false, flip: false, crop: null,
  }], exactTargets, null, 1200);
  const exactLabeled = buildTicks(exactLayout, 0, 1200).filter((tick) => tick.label);
  assert.equal(exactLabeled.at(-1)?.label, "0:01.0");
  assert.ok(exactLabeled.at(-1).x - exactLabeled.at(-2).x >= 102);
});
