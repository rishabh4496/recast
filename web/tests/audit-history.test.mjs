import assert from "node:assert/strict";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import test from "node:test";

// The audit panel reads the store, so the browser globals it touches are stubbed first (as in store-preview.test.mjs).
globalThis.window = { clearInterval, clearTimeout, setInterval, setTimeout };
globalThis.localStorage = { getItem: () => null, setItem: () => {} };
globalThis.location = new URL("http://localhost/");
globalThis.matchMedia = () => ({ matches: false });
globalThis.document = { addEventListener: () => {}, hidden: false, removeEventListener: () => {} };

const {
  AuditRecord, auditEngineLabel, averageMs, formatDuration, formatMilliseconds, formatPercent, formatTimestamp, frameSummary,
  modelRows, newestFinished, newlyFinished, runSeconds, share, sortAudits, stageRows, targetNames, verificationOf, isTerminal,
} = await import("../src/jobs/AuditHistory.tsx");

const audit = {
  id: "job-1", created: 1000, started: 1010, finished: 1070.5, outcome: "done", kind: "swap", batch: null,
  targets: [{ name: "Clip A.mp4", kind: "video", start: 0, end: 300, frames: 300 }],
  frame_counts: { done: 1200, total: 1500, saved: 300 },
  models: { swapper: "hyperswap_zero", enhancer: "gpen_zero", mask: "xseg_zero" },
  provider: "CUDA", runtime: { engine_choice: "tensorrt", precision: "mixed", threads: 5, keep_models: true, faster_note: "on" }, settings: {},
  stage_wall_s: { scan: 2, prepass: 5, swap: 45, finalize: 3.5 },
  model_timings_ms: { analysis: 1200, swapper: 30000, enhancer: 6000 },
  model_calls: { analysis: 40, swapper: 1200, enhancer: 0 },
  timing_basis: "Wall time around model processor calls.",
  stage_details: [], results: ["clip-a.mp4"],
  report: {
    verified: false, warnings: ["Audio was not kept"],
    finalize: { verified: true, warnings: ["Audio was not kept", "Frame 12 late"] },
  },
};

test("durations read as ms, s, or min and s, and reject unknown values", () => {
  assert.equal(formatDuration(0.25), "250 ms");
  assert.equal(formatDuration(12.5), "12.50 s");
  assert.equal(formatDuration(119.6), "2 min 0 s");
  assert.equal(formatDuration(3725), "62 min 5 s");
  assert.equal(formatDuration(Number.NaN), "—");
  assert.equal(formatDuration(-1), "—");
});

test("measured processor time reads as ms or s", () => {
  assert.equal(formatMilliseconds(4), "4.0 ms");
  assert.equal(formatMilliseconds(480), "480 ms");
  assert.equal(formatMilliseconds(1500), "1.50 s");
  assert.equal(formatMilliseconds(-5), "—");
});

test("average ms per call is total over calls and is unknown without calls", () => {
  assert.equal(averageMs(300, 4), 75);
  assert.equal(averageMs(10, 0), null);
  assert.equal(averageMs(Number.NaN, 2), null);
});

test("shares are percentages of the total, clamped to 0 to 100", () => {
  assert.equal(share(25, 100), 25);
  assert.equal(share(3, 0), 0);
  assert.equal(share(200, 100), 100);
  assert.equal(share(-1, 10), 0);
  assert.equal(formatPercent(0.4), "<1%");
  assert.equal(formatPercent(33.3), "33%");
  assert.equal(formatPercent(0), "0%");
  assert.equal(formatPercent(Number.NaN), "—");
});

test("run wall time comes from start and finish, and is unknown when the run never started", () => {
  assert.equal(runSeconds({ started: 10, finished: 70.5 }), 60.5);
  assert.equal(runSeconds({ started: null, finished: 5 }), null);
  assert.equal(runSeconds({ started: 20, finished: 10 }), null);
});

test("stage rows keep their order, take shares of the run, and fall back to the stage sum", () => {
  const rows = stageRows({ scan: 2, prepass: 1, swap: 6, finalize: 1, custom_stage: 0 }, 10);
  assert.deepEqual(rows.map((row) => row.label), ["Scan", "Prepass", "Swap", "Finalize", "Custom stage"]);
  assert.deepEqual(rows.map((row) => row.share), [20, 10, 60, 10, 0]);
  assert.deepEqual(stageRows({ scan: 1, swap: 3 }, null).map((row) => row.share), [25, 75]);
  assert.deepEqual(stageRows({ scan: -1, swap: Number.NaN, finalize: 2 }, 4).map((row) => row.key), ["finalize"]);
});

test("model rows give labels, shares of measured model time, and averages per call", () => {
  const { rows, totalMs } = modelRows({ swapper: 300, analysis: 100, enhancer: 50 }, { swapper: 3, analysis: 4 });
  assert.equal(totalMs, 450);
  assert.deepEqual(rows.map((row) => row.label), ["Face swap model", "Face detection", "Enhancer model"]);
  assert.deepEqual(rows.map((row) => row.average), [100, 25, null]);
  assert.deepEqual(rows.map((row) => Math.round(row.share * 10) / 10), [66.7, 22.2, 11.1]);
});

test("verification prefers the run report and merges warnings without repeats", () => {
  assert.deepEqual(verificationOf({ verified: true }), { verified: true, warnings: [] });
  assert.deepEqual(verificationOf({}), { verified: null, warnings: [] });
  assert.deepEqual(verificationOf({ finalize: { verified: false, warnings: ["x"] } }), { verified: false, warnings: ["x"] });
  assert.deepEqual(verificationOf({ verified: true, finalize: { verified: false } }), { verified: true, warnings: [] });
  assert.deepEqual(verificationOf(audit.report).warnings, ["Audio was not kept", "Frame 12 late"]);
});

test("frame text uses frame or frames and mentions saved frames only when there are some", () => {
  assert.equal(frameSummary({ done: 1200, total: 1500, saved: 300 }), "1,200 / 1,500 frames · 300 saved");
  assert.equal(frameSummary({ done: 12, total: 20, saved: 0 }), "12 / 20 frames");
  assert.equal(frameSummary({ done: 1, total: 1, saved: 0 }), "1 / 1 frame");
});

test("a job counts as finished only when it moves from an unfinished state to a finished one", () => {
  const before = new Map([["a", "running"], ["b", "done"], ["c", "queued"]]);
  const jobs = [
    { id: "a", state: "done" }, { id: "b", state: "done" }, { id: "c", state: "running" }, { id: "d", state: "done" },
  ];
  assert.deepEqual(newlyFinished(before, jobs), ["a"]);
  assert.deepEqual(newlyFinished(null, jobs), []);
  assert.equal(isTerminal("cancelled"), true);
  assert.equal(isTerminal("queued"), false);
});

test("the newest finished audit is the newest one that belongs to a finished job", () => {
  const records = [
    { id: "a", finished: 100 }, { id: "b", finished: 200 }, { id: "c", finished: 300 },
  ].map((record) => ({ ...audit, ...record }));
  assert.equal(newestFinished(records, ["a", "b"]).id, "b");
  assert.equal(newestFinished(records, []), null);
  assert.deepEqual(sortAudits(records).map((record) => record.id), ["c", "b", "a"]);
});

test("names and timestamps have plain fallbacks", () => {
  assert.equal(targetNames({ ...audit, targets: [] }), "Swap");
  assert.equal(targetNames(audit), "Clip A.mp4");
  assert.equal(formatTimestamp(Number.NaN), "—");
});

test("audit engine labels show the aggregate TensorRT note without claiming per-model certainty", () => {
  assert.equal(auditEngineLabel(audit), "TensorRT requested · mixed · latest note on · per-model status unknown");
  assert.equal(auditEngineLabel({ provider: "CUDA", runtime: { engine_choice: "tensorrt", precision: "fp16", threads: 3, keep_models: true, faster_note: "stopped: test" } }), "TensorRT requested · fp16 · fallback noted · per-model status unknown");
  assert.equal(auditEngineLabel({ provider: "CUDA", runtime: { engine_choice: "cuda", precision: "mixed", threads: 3, keep_models: true, faster_note: "off" } }), "CUDA");
  assert.equal(auditEngineLabel({ provider: "CUDA" }), "CUDA");
});

test("an audit renders its outcome, targets, models, stage and model timings, checks, and download", () => {
  const html = renderToStaticMarkup(createElement(AuditRecord, { record: audit, open: true, onToggle: () => {} }));
  const text = html.replace(/<[^>]+>/g, "");

  assert.match(html, /data-outcome="done"/);
  assert.match(html, /job-audit-outcome is-done">Done</);
  assert.match(text, /Clip A\.mp4/);
  assert.match(text, /1,200 \/ 1,500 frames · 300 saved/);
  assert.match(text, /Wall time1 min 1 s/);
  assert.match(text, /Engine\s*TensorRT requested · mixed · latest note on · per-model status unknown/);
  assert.match(text, /Swap threads\s*5/);
  assert.match(text, /Face model\s*hyperswap_zero/);
  assert.match(text, /Detail model\s*gpen_zero/);
  assert.match(text, /Mask model\s*xseg_zero/);
  assert.match(html, /aria-label="Pipeline stage wall times"/);
  assert.match(text, /Scan2\.00 s3%/);
  assert.match(text, /Swap45\.00 s74%/);
  assert.match(text, /Measured processor time · 37\.20 s total/);
  assert.match(text, /Face swap model30\.00 s81%/);
  assert.match(text, /25 ms average per call/);
  assert.match(text, /no average/);
  assert.match(text, /Wall time around model processor calls\./);
  assert.match(text, /Output checks: Not verified/);
  assert.equal(text.split("Audio was not kept").length - 1, 1, "a repeated warning is shown once");
  assert.match(text, /Frame 12 late/);
  assert.match(text, /Result files: clip-a\.mp4/);
  assert.match(text, /Download audit JSON/);
});

test("a compact audit uses the phone layout class and leaves out nothing", () => {
  const html = renderToStaticMarkup(createElement(AuditRecord, { record: audit, open: false, compact: true }));
  assert.match(html, /job-audit-details is-compact/);
  assert.match(html, /Download audit JSON/);
  assert.match(html, /Pipeline stage wall times/);
});

test("a run that never started shows an unknown wall time and no stage shares", () => {
  const html = renderToStaticMarkup(createElement(AuditRecord, {
    record: { ...audit, started: null, outcome: "cancelled", stage_wall_s: {}, model_timings_ms: {}, model_calls: {}, results: [] },
    open: false,
  }));
  const text = html.replace(/<[^>]+>/g, "");
  assert.match(text, /Wall time\s*Not recorded/);
  assert.doesNotMatch(html, /Pipeline stage wall times/);
  assert.doesNotMatch(html, /Measured processor time/);
  assert.match(html, /job-audit-outcome is-cancelled">Stopped</);
});
