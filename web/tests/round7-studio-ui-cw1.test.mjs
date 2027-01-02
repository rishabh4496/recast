import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

globalThis.window = {
  clearInterval,
  clearTimeout,
  setInterval,
  setTimeout,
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

const { ConvertJobRow, EstimateSummary } = await import("../src/convert/Convert.tsx");
const { isMediaFile } = await import("../src/batch/ClipBoard.tsx");
const { orderGroupJobs } = await import("../src/batch/Queue.tsx");
const { parseTrimDraft } = await import("../src/batch/SetupEditor.tsx");

const root = new URL("../src/", import.meta.url);
const source = (path) => readFile(new URL(path, root), "utf8");

function makeConvertJob(overrides = {}) {
  return {
    id: "j1",
    name: "very_long_synthetic_video_filename_20270102.mp4",
    source_kind: "result",
    source_id: "very_long_synthetic_video_filename_20270102.mp4",
    preset: "everywhere",
    goal: "auto",
    target_mb: null,
    max_shrink: false,
    smooth_gradients: false,
    state: "error",
    stage: "encoding",
    message: "FFmpeg exited with code 1 while writing output stream",
    progress: 0.4,
    input_bytes: 10_000_000,
    output_bytes: null,
    vmaf: null,
    encoder: null,
    chosen_cq: null,
    warning: null,
    result: null,
    replaces: null,
    created: 1,
    elapsed: 12,
    ...overrides,
  };
}

function makeJob(id, state, created = 1) {
  return {
    id,
    state,
    message: "",
    done: 0,
    total: 100,
    progress: 0,
    fps: 0,
    elapsed: 0,
    seconds_left: null,
    targets: [id],
    results: [],
    created,
    items: [{ target_id: id, name: `${id}.mp4`, kind: "video", start: 0, end: 100 }],
    batch: "b",
    kind: "swap",
    can_resume: false,
    kept: 0,
    can_cancel: true,
    preview_frames: 0,
    partial_result: null,
  };
}

test("ConvertJobRow shows a short Failed badge and renders error detail in is-error without duplicating Stopped", () => {
  const errHtml = renderToStaticMarkup(createElement(ConvertJobRow, {
    job: makeConvertJob({ state: "error", message: "Encoder crashed on frame 42" }),
    onCancel: () => {}, onForget: () => {}, onOpen: () => {},
  }));
  assert.match(errHtml, /<span>Failed<\/span>/);
  assert.match(errHtml, /<p class="cvt-job-meta is-error">Encoder crashed on frame 42<\/p>/);

  const defaultErrHtml = renderToStaticMarkup(createElement(ConvertJobRow, {
    job: makeConvertJob({ state: "error", message: "" }),
    onCancel: () => {}, onForget: () => {}, onOpen: () => {},
  }));
  assert.match(defaultErrHtml, /<span>Failed<\/span>/);
  assert.match(defaultErrHtml, /<p class="cvt-job-meta is-error">Conversion did not finish\.<\/p>/);

  const cancelNoMsgHtml = renderToStaticMarkup(createElement(ConvertJobRow, {
    job: makeConvertJob({ state: "cancelled", message: "" }),
    onCancel: () => {}, onForget: () => {}, onOpen: () => {},
  }));
  assert.match(cancelNoMsgHtml, /<span>Stopped<\/span>/);
  assert.doesNotMatch(cancelNoMsgHtml, /class="cvt-job-meta"/);
  assert.equal((cancelNoMsgHtml.match(/Stopped/g) ?? []).length, 1);

  const cancelWithMsgHtml = renderToStaticMarkup(createElement(ConvertJobRow, {
    job: makeConvertJob({ state: "cancelled", message: "Stopped by user" }),
    onCancel: () => {}, onForget: () => {}, onOpen: () => {},
  }));
  assert.match(cancelWithMsgHtml, /<span>Stopped<\/span>/);
  assert.match(cancelWithMsgHtml, /<p class="cvt-job-meta">Stopped by user<\/p>/);
});

test("EstimateSummary does not render a leading tilde before Size unavailable", () => {
  const html = renderToStaticMarkup(createElement(EstimateSummary, {
    estimate: {
      input_bytes: 0,
      duration: 12,
      width: 1920,
      height: 1080,
      fps: 30,
      codec: "h264",
      is_hdr: false,
      has_audio: true,
      encoder_label: "HEVC",
      estimated_bytes: 1024,
      estimated_ratio: 0,
      warning: null,
    },
    loading: false,
    error: null,
  }));
  assert.doesNotMatch(html, /~Size unavailable/);
  assert.match(html, />Size unavailable<\/p>/);
});

test("isMediaFile accepts server-supported videos and images with empty MIME type", () => {
  assert.equal(isMediaFile({ name: "clip.mkv", type: "" }), true);
  assert.equal(isMediaFile({ name: "clip.AVI", type: "" }), true);
  assert.equal(isMediaFile({ name: "clip.gif", type: "" }), true);
  assert.equal(isMediaFile({ name: "clip.m4v", type: "" }), false);
  assert.equal(isMediaFile({ name: "clip.ts", type: "" }), false);
  assert.equal(isMediaFile({ name: "photo.webp", type: "" }), true);
  assert.equal(isMediaFile({ name: "photo.jpeg", type: "" }), true);
  assert.equal(isMediaFile({ name: "photo.bmp", type: "" }), false);
  assert.equal(isMediaFile({ name: "notes.txt", type: "" }), false);
  assert.equal(isMediaFile({ name: "script.exe", type: "application/octet-stream" }), false);
});

test("parseTrimDraft rejects non-numeric, blank, and non-finite trim inputs", () => {
  assert.equal(parseTrimDraft(null), null);
  assert.equal(parseTrimDraft(""), null);
  assert.equal(parseTrimDraft("   "), null);
  assert.equal(parseTrimDraft("abc"), null);
  assert.equal(parseTrimDraft("-"), null);
  assert.equal(parseTrimDraft("Infinity"), null);
  assert.equal(parseTrimDraft("NaN"), null);
  assert.equal(parseTrimDraft("0"), 0);
  assert.equal(parseTrimDraft("42"), 42);
});

test("orderGroupJobs orders interleaved queued jobs deterministically without sort cycles", () => {
  const jobs = [
    makeJob("q2", "queued", 1),
    makeJob("done1", "done", 2),
    makeJob("q0", "queued", 3),
    makeJob("run1", "running", 4),
    makeJob("q1", "queued", 5),
  ];
  const waitingPosition = new Map([["q0", 0], ["q1", 1], ["q2", 2]]);
  const ordered = orderGroupJobs(jobs, waitingPosition);
  assert.deepEqual(ordered.map((j) => j.id), ["q0", "done1", "q1", "run1", "q2"]);
});

test("ProblemFinder resets filter and startFailed across result switches and guards redo double-submit", async () => {
  const pf = await source("problems/ProblemFinder.tsx");
  assert.match(pf, /useEffect\(\(\) => \{\s*setStartFailed\(false\);\s*setFilter\("all"\);\s*\}, \[result\.name\]\)/);
  assert.match(pf, /const activeFilter: Kind = there\.some\(\(item\) => item\.value === filter\) \? filter : "all"/);
  assert.match(pf, /if \(!started && currentResultRef\.current === target\) setStartFailed\(true\)/);
  assert.match(pf, /if \(!options \|\| !picked\.length \|\| sendingRef\.current\) return;/);
  assert.match(pf, /if \(ok && currentResultRef\.current === target\) onClose\(\);/);
  assert.match(pf, /disabled=\{!picked\.length \|\| !selectedOptions\(\) \|\| sending\}/);
});

test("Batch and Convert long-filename overflow rules constrain grid tracks and inline strong", async () => {
  const batchCss = await source("batch/batch.css");
  const convertCss = await source("convert/convert.css");
  assert.match(batchCss, /\.bat-clip-list\s*\{[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\);/);
  assert.match(batchCss, /\.bat-clip-main\s*\{[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\);/);
  assert.match(batchCss, /\.bat-queue\s*\{[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\);/);
  assert.match(batchCss, /\.bat-job-groups\s*\{[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\);/);
  assert.match(batchCss, /\.bat-job-group\s*\{[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\);/);
  assert.match(batchCss, /\.bat-job-list\s*\{[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\);/);
  assert.match(batchCss, /\.bat-job-main\s*\{[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\);/);
  assert.match(batchCss, /\.bat-preset-apply > span:last-child\s*\{[^}]*text-overflow:\s*ellipsis;/);
  assert.match(batchCss, /\.bat-batch-progress-top strong\s*\{[^}]*overflow-wrap:\s*anywhere;/);
  assert.match(convertCss, /\.cvt-selected-note\s*\{[^}]*display:\s*flex;/);
  assert.match(convertCss, /\.cvt-selected-note strong\s*\{[^}]*text-overflow:\s*ellipsis;/);
  assert.match(convertCss, /\.cvt-job-meta\s*\{[^}]*overflow-wrap:\s*anywhere;/);
  assert.match(convertCss, /\.cvt-warning\s*\{[^}]*overflow-wrap:\s*anywhere;/);
});

test("Convert guards profile overwrites, file drags, upload busy state, and premature convertSource clearing", async () => {
  const cvt = await source("convert/Convert.tsx");
  assert.match(cvt, /if \(userEditedProfile\.current\) return;/);
  assert.match(cvt, /event\.dataTransfer\.types\.includes\("Files"\)/);
  assert.match(cvt, /disabled=\{uploading === "targets"\}/);
  assert.match(cvt, /window\.setTimeout\(\(\) => \{\s*if \(useStore\.getState\(\)\.convertSource === convertSource\)/);
  assert.match(cvt, /<p className="cvt-selected-note" title=\{selectedName\}>/);
});

test("ClipBoard deduplicates selection, SetupEditor validates copyTo, Queue reorder checks jobs, PresetBar keeps drafts and adds Keep timeout", async () => {
  const clip = await source("batch/ClipBoard.tsx");
  const setup = await source("batch/SetupEditor.tsx");
  const queue = await source("batch/Queue.tsx");
  const preset = await source("batch/PresetBar.tsx");
  assert.match(clip, /selectedIds\.includes\(id\) \? selectedIds : \[\.\.\.selectedIds, id\]/);
  assert.match(setup, /const validCopyTo = copyChoices\.some\(\(target\) => target\.id === copyTo\) \? copyTo : "";/);
  assert.match(setup, /disabled=\{!validCopyTo \|\| !selectedTargets\.length\}/);
  assert.match(queue, /state\.jobs\.some\(\(item\) => item\.id === id && item\.state === "queued"\)/);
  assert.match(preset, /confirmTimer\.current = window\.setTimeout/);
  assert.match(preset, /<Button look="ghost" onClick=\{clearConfirm\}>Keep<\/Button>/);
  assert.match(preset, /event\.key === "Enter"/);
  assert.match(preset, /event\.key === "Escape"/);
  assert.match(preset, /if \(useStore\.getState\(\)\.presets\.some\(\(item\) => !beforeIds\.has\(item\.id\)\)\) setName\(""\);/);
});
