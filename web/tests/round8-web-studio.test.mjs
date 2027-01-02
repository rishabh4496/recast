import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import test from "node:test";

globalThis.window = {
  clearInterval, clearTimeout, setInterval, setTimeout,
  addEventListener: () => {}, removeEventListener: () => {},
  matchMedia: () => ({ matches: false }),
};
globalThis.localStorage = { getItem: () => null, setItem: () => {} };
globalThis.location = new URL("http://localhost/");
globalThis.matchMedia = () => ({ matches: false });
globalThis.document = { addEventListener: () => {}, hidden: false, removeEventListener: () => {} };

const { activeConvert, speedSeries } = await import("../src/jobs/audit-model.ts");
const { AuditView } = await import("../src/jobs/AuditView.tsx");
const { formatConvertRatio, isVideoFileName } = await import("../src/convert/helpers.ts");
const { ConvertJobRow } = await import("../src/convert/Convert.tsx");
const { isMediaFile } = await import("../src/batch/ClipBoard.tsx");
const { clock } = await import("../src/editor/SavePanel.tsx");
const { formatDuration, formatTime } = await import("../src/timeline/view.ts");
const { useEditor } = await import("../src/editor/store.ts");
const { useStore } = await import("../src/store.ts");

const root = new URL("../src/", import.meta.url);
const source = (path) => readFile(new URL(path, root), "utf8");

const baseAudit = {
  id: "job-r8", created: 1000, started: 1010, finished: 1040, outcome: "done", kind: "swap", batch: null,
  targets: [{ name: "Clip A.mp4", kind: "video", start: 0, end: 300, frames: 300 }],
  frame_counts: { done: 300, total: 300, saved: 0 },
  models: { swapper: "hyperswap_zero", enhancer: "gpen_zero", mask: "xseg_zero" },
  provider: "CUDA", runtime: { engine_choice: "cuda", precision: "mixed", threads: 3, keep_models: true, faster_note: "off" },
  settings: {}, stage_wall_s: { swap: 20 }, model_timings_ms: {}, model_calls: {}, timing_basis: "",
  stage_details: [], results: ["clip-a.mp4"], report: {},
};

// 1-2: AuditView Charts end calculation, temp-only chart, vram_total_gb === 0 NaN guard
test("AuditView Charts plots temp-only/memory-only series with valid x/y and guards vram_total_gb === 0", () => {
  const record = {
    ...baseAudit,
    host: { gpu_name: "Test GPU", vram_total_gb: 0 },
    telemetry: {
      columns: ["t", "fps", "gpu", "vram_gb", "temp"],
      rows: [[1, null, null, 2.5, 55], [60, null, null, 4.0, 68]],
    },
  };
  const html = renderToStaticMarkup(createElement(AuditView, { record, now: 1040 * 1000 }));
  assert.match(html, /Graphics card temperature/);
  assert.match(html, /Graphics memory/);
  assert.doesNotMatch(html, /NaN/);
  assert.match(html, /1 min 0 s/);
  assert.doesNotMatch(html, /19200/);
});

// 3: speedSeries with total === 0
test("speedSeries keeps all fps samples when frame_counts.total is 0", () => {
  const record = {
    ...baseAudit,
    frame_counts: { done: 0, total: 0, saved: 0 },
    telemetry: { columns: ["t", "done", "fps"], rows: [[1, 0, 20], [2, 0, 25], [3, 0, 30]] },
  };
  assert.deepEqual(speedSeries(record), [[1, 20], [2, 25], [3, 30]]);
});

// 4: activeConvert ignores manual Convert jobs without replaces
test("activeConvert matches only auto-convert replacement jobs", () => {
  const manual = { id: "c1", source_kind: "result", source_id: "clip-a.mp4", state: "running", replaces: null };
  const auto = { id: "c2", source_kind: "result", source_id: "clip-a.mp4", state: "running", replaces: "clip-a.mp4" };
  assert.equal(activeConvert(["clip-a.mp4"], [manual]), null);
  assert.equal(activeConvert(["clip-a.mp4"], [manual, auto]), auto);
});

// 5-6: AuditView Headline reversed clock & finalizing time-left note
test("AuditView Headline shows Not recorded for reversed timestamps and finalization note when basis is null", () => {
  const reversed = renderToStaticMarkup(createElement(AuditView, {
    record: { ...baseAudit, started: 2000, finished: 1990 }, now: 2000 * 1000,
  }));
  assert.match(reversed, /Total time<\/span><b[^>]*>Not recorded/);

  const finalizing = renderToStaticMarkup(createElement(AuditView, {
    record: {
      ...baseAudit, outcome: "running",
      analysis: {
        models: [], bottleneck: null, findings: [], usual: { runs: 1, fps: 30 },
        forecast: { eta_s: 12, total_s: 42, parts: { finalize: 12 }, unknown: [], basis: null },
        live: { t: 30, done: 300, fps: 0, stalled_s: 0 },
      },
    },
    now: 1040 * 1000,
  }));
  assert.match(finalizing, /Estimating checking/);
  assert.doesNotMatch(finalizing, /Measuring the speed/);
});

// 7-11: Stage, ResultView, Studio, App, Jobs guards
test("Stage, ResultView, Studio, App, and Jobs include round 8 fixes", async () => {
  const stage = await source("stage/Stage.tsx");
  assert.match(stage, /const canPaint = !state\.viewing && Boolean\(state\.targetId\)/);
  assert.match(stage, /if \(canPaint && key === "b" && !event\.repeat\)/);

  const resultView = await source("stage/ResultView.tsx");
  assert.match(resultView, /const safeDuration = \(duration: number\) => \(Number\.isFinite\(duration\) && duration > 0 \? duration : 0\)/);
  assert.match(resultView, /const safe = Number\.isFinite\(seconds\) && seconds > 0 \? seconds : 0/);

  const studio = await source("layout/Studio.tsx");
  assert.match(studio, /value=\{\(jobs \|\| measuredJobs \|\| LIMITS\.jobs\[0\]\) \* scale\}/);
  assert.match(studio, /onChange=\{\(value\) => setLayout\(\{ jobs: value \/ scale \}\)\}/);

  const app = await source("App.tsx");
  assert.match(app, /<MotionConfig reducedMotion=\{calm \? "always" : "user"\}/);

  const appCss = await source("app.css");
  assert.match(appCss, /\.night-countdown/);

  const jobs = await source("jobs/Jobs.tsx");
  assert.match(jobs, /missingFor\(s, s\.targetId\)/);
});

// 13, 15, 16, 19: Convert and Batch extension alignment, done message, ratio, NaN progress
test("Convert and Batch align accepted media extensions with server/media.py", () => {
  for (const ok of ["a.mp4", "a.mkv", "a.mov", "a.webm", "a.avi", "a.gif"]) {
    assert.equal(isVideoFileName(ok), true, ok);
    assert.equal(isMediaFile({ name: ok, type: "" }), true, ok);
  }
  for (const bad of ["a.m4v", "a.mpeg", "a.mpg", "a.wmv", "a.ts"]) {
    assert.equal(isVideoFileName(bad), false, bad);
    assert.equal(isMediaFile({ name: bad, type: "" }), false, bad);
  }
  assert.equal(isMediaFile({ name: "p.bmp", type: "image/bmp" }), false);
  assert.equal(isMediaFile({ name: "p.avif", type: "image/avif" }), false);
});

test("formatConvertRatio says Same size for equal sizes and ConvertJobRow shows done message and guards NaN progress", () => {
  assert.equal(formatConvertRatio(10_000_000, 10_000_000), "Same size");
  assert.equal(formatConvertRatio(10_000_000, 9_800_000), "Same size");
  assert.equal(formatConvertRatio(10_000_000, 5_000_000), "2.0× smaller");

  const doneHtml = renderToStaticMarkup(createElement(ConvertJobRow, {
    job: {
      id: "c1", name: "a.mp4", source_kind: "result", source_id: "a.mp4", preset: "everywhere", goal: "auto",
      target_mb: null, max_shrink: false, smooth_gradients: false, state: "done", stage: "done",
      message: "Kept the swap as it was: converting would not have made it smaller", progress: 1,
      input_bytes: 10_000_000, output_bytes: 10_000_000, vmaf: null, encoder: "HEVC", chosen_cq: null,
      warning: null, result: "a.mp4", replaces: "a.mp4", created: 0, elapsed: 5,
    },
    onCancel: () => {}, onForget: () => {}, onOpen: () => {},
  }));
  assert.match(doneHtml, /Kept the swap as it was/);
  assert.match(doneHtml, /Same size/);

  const nanHtml = renderToStaticMarkup(createElement(ConvertJobRow, {
    job: {
      id: "c2", name: "b.mp4", source_kind: "target", source_id: "t1", preset: "everywhere", goal: "auto",
      target_mb: null, max_shrink: false, smooth_gradients: false, state: "running", stage: "encoding",
      message: "Encoding", progress: Number.NaN, input_bytes: 1000, output_bytes: null, vmaf: null,
      encoder: "HEVC", chosen_cq: null, warning: null, result: null, replaces: null, created: 0, elapsed: 1,
    },
    onCancel: () => {}, onForget: () => {}, onOpen: () => {},
  }));
  assert.match(nanHtml, /aria-valuenow="0"/);
  assert.doesNotMatch(nanHtml, /NaN/);
});

// 12, 14, 17, 18, 20, 21, 22: Batch/Convert state & a11y checks
test("Batch and Convert include round 8 state, race, error, and keyboard fixes", async () => {
  const setup = await source("batch/SetupEditor.tsx");
  assert.match(setup, /expression_strength: 0\.6/);
  assert.match(setup, /key=\{`start:\$\{targetIds\.join\(","\)\}`\}/);
  assert.match(setup, /onSourceKey/);

  const batch = await source("batch/Batch.tsx");
  assert.equal((batch.match(/<Queue \/>/g) ?? []).length, 1);
  assert.match(batch, /data-working=/);

  const batchCss = await source("batch/batch.css");
  assert.match(batchCss, /\.bat-side\[data-working="true"\] \.bat-queue \{ order: -1; \}/);

  const presetBar = await source("batch/PresetBar.tsx");
  assert.match(presetBar, /savingRef\.current/);
  assert.match(presetBar, /renamingRef\.current === preset\.id/);

  const store = await source("store.ts");
  assert.match(store, /oncePerClick\(`forgetConvert:\$\{id\}`/);

  const overnight = await source("batch/Overnight.tsx");
  assert.match(overnight, /night\.last_error/);

  const queue = await source("batch/Queue.tsx");
  assert.match(queue, /Number\.isFinite\(job\.progress\)/);

  const convert = await source("convert/Convert.tsx");
  assert.equal((convert.match(/tabIndex=/g) ?? []).length >= 4, true);
  assert.match(convert, /accept="\.mp4,\.mkv,\.mov,\.webm,\.avi,\.gif"/);
});

// 31, 33: Timeline formatters & SavePanel clock
test("formatDuration, formatTime, and SavePanel clock avoid rollover and NaN/negative glitches", () => {
  assert.equal(formatDuration(1799, 30), "1:00");
  assert.equal(formatDuration(107988, 30), "1h 0m 0s");
  assert.equal(formatDuration(109788, 30), "1h 1m 0s");
  assert.equal(formatDuration(215988, 30), "2h 0m 0s");
  assert.equal(formatTime(Number.NaN, 30), "0:00.0");
  assert.equal(formatTime(Number.POSITIVE_INFINITY, 30), "0:00.0");
  assert.equal(clock(Number.NaN), "0:00");
  assert.equal(clock(-5), "0:00");
});

// 32: Editor store resets stale crop shape when removing/switching clips
test("editor store resets locked crop shape when remove() or undo switches the selected clip", () => {
  const v1 = { id: "v1", name: "a.mp4", kind: "video", width: 1920, height: 1080, frames: 300, fps: 30, duration: 10 };
  const v2 = { id: "v2", name: "b.mp4", kind: "video", width: 1080, height: 1920, frames: 300, fps: 30, duration: 10 };
  useStore.setState({ targets: [v1, v2] });
  useEditor.setState({ clips: [], past: [], future: [], selected: null, time: 0, shape: null, cropping: false });
  useEditor.getState().add(["v1", "v2"]);
  const [c1, c2] = useEditor.getState().clips;
  useEditor.getState().select(c1.key);
  useEditor.getState().setShape(9 / 16);
  useEditor.getState().remove(c1.key);
  assert.equal(useEditor.getState().selected, c2.key);
  assert.equal(useEditor.getState().shape, null);

  useEditor.setState({ clips: [], past: [], future: [], selected: null, time: 0, shape: null, cropping: false });
  useEditor.getState().add(["v1"]);
  const [e1] = useEditor.getState().clips;
  useEditor.getState().add(["v2"]);
  const e2 = useEditor.getState().clips[1];
  useEditor.getState().select(e2.key);
  useEditor.getState().setShape(4 / 5);
  useEditor.getState().undo();
  assert.equal(useEditor.getState().selected, e1.key);
  assert.equal(useEditor.getState().shape, null);
});

// 24-30, 33, 34: Editor component & interaction guards
test("Editor CropFrame, Player, Editor keys, Strip, Tools, and SavePanel include round 8 fixes", async () => {
  const cropFrame = await source("editor/CropFrame.tsx");
  assert.match(cropFrame, /Math\.max\(0\.01, 16 \/ size\.width\)/);
  assert.match(cropFrame, /onLostPointerCapture: drop/);
  assert.match(cropFrame, /drag\.current\.pointerId !== event\.pointerId/);

  const player = await source("editor/Player.tsx");
  assert.match(player, /typeof video\.requestVideoFrameCallback === "function"/);
  assert.match(player, /cancelAnimationFrame\(rafId\)/);

  const editor = await source("editor/Editor.tsx");
  assert.match(editor, /\[role="dialog"\], dialog\[open\], \[aria-modal="true"\]/);
  assert.match(editor, /input, textarea, select, button:not\(\.strip-part-btn\), a, \[role=slider\], \[data-keys\]/);

  const strip = await source("editor/Strip.tsx");
  assert.match(strip, /if \(next === zoomRef\.current\) return;/); // the wheel listener must not read a stale zoom
  assert.match(strip, /zoom === null \|\| layout\.scale <= layout\.fitScale \+ 1e-3/);
  assert.match(strip, /onLostPointerCapture/);
  assert.match(strip, /trimDrag\.pointerId !== e\.pointerId/);

  const tools = await source("editor/Tools.tsx");
  assert.match(tools, /sliderHeldRef/);
  assert.match(tools, /if \(cropping \|\| clip\.crop !== null\) store\(\)\.setShape\(shape && 1 \/ shape\)/);

  const savePanel = await source("editor/SavePanel.tsx");
  assert.match(savePanel, /disabled=\{busy !== null\} onClick=\{\(\) => swapResult\(result\)\}/);
  assert.match(savePanel, /stoppingRef\.current\.has\(id\)/);
  assert.match(savePanel, /edit\.message \? `\$\{edit\.message\}\. ` : ""/);
});
