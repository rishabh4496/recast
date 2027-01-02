import assert from "node:assert/strict";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import test from "node:test";

globalThis.window = { clearInterval, clearTimeout, setInterval, setTimeout };
globalThis.localStorage = { getItem: () => null, setItem: () => {} };
globalThis.location = new URL("http://localhost/");
globalThis.matchMedia = () => ({ matches: false });
globalThis.document = { addEventListener: () => {}, hidden: false, removeEventListener: () => {} };

const { stageViews, swapSteps, stageSpans, series, liveJobs, outputChecks, clockTime, swapSpeed } = await import("../src/jobs/audit-model.ts");
const { AuditView } = await import("../src/jobs/AuditView.tsx");
const { AuditLive } = await import("../src/jobs/AuditLive.tsx");

const running = {
  id: "job-1", created: 1000, started: 1010, finished: 1040, outcome: "running", kind: "swap", batch: null,
  targets: [{ name: "Clip A.mp4", kind: "video", start: 0, end: 3000, frames: 3000 }],
  frame_counts: { done: 600, total: 3000, saved: 0 },
  models: { swapper: "hyperswap_zero", enhancer: "gpen_zero", mask: "xseg_zero" },
  provider: "CUDA", runtime: { engine_choice: "tensorrt", precision: "mixed", threads: 5, faster_note: "on" }, settings: {},
  prepare_s: 6, stage_wall_s: { scan: 2, prepass: 5, swap: 20 }, stage_spans: { scan: [6, 8], swap: [8, 30] },
  active_step: "enhancer", model_timings_ms: {}, model_calls: {}, results: [], report: {},
  pipeline: { decode: { calls: 600, ms: 1200, avg_ms: 2 }, wait_gpu: { calls: 600, ms: 60, avg_ms: 0.1 } },
  stage_details: [
    { id: "scan", label: "Scan", state: "done", progress: 1 },
    { id: "prepass", label: "Prepass", state: "done", progress: 1 },
    { id: "swap", label: "Swap", state: "running", progress: 0.2, rate: 30, eta_s: 80, detail: "600 of 3000 frames" },
    { id: "finalize", label: "Finalize", state: "pending", progress: 0 },
  ],
  telemetry: { interval_s: 1, columns: ["t", "fps", "gpu", "vram_gb", "temp"], rows: [[1, null, 10, 4, 50], [2, 28, 90, 7, 60], [3, 31, 95, 7, 61]] },
  host: { gpu_name: "Test GPU", vram_total_gb: 12 },
  analysis: {
    models: [{ id: "enhancer", label: "Enhancer model", model: "gpen_zero", calls: 600, total_ms: 9000, avg_ms: 15, p50_ms: 14,
      p95_ms: 22, max_ms: 90, usual_ms: 6, ratio: 2.6, verdict: "very_slow", share: 0.4 }],
    bottleneck: { id: "models", label: "The models", detail: "Healthy runs look like this.", share: 0.9, workers_busy: 0.9,
      shares: { decode: 0.05, tracking: 0, encode: 0.01 } },
    findings: [{ level: "bad", id: "slow_enhancer", title: "Enhancer model ran 2.6× slower than usual",
      detail: "A typical call took 14.0 ms.", action: "Close other programs." }],
    usual: { runs: 3, fps: 41 },
    forecast: { eta_s: 95, total_s: 125, parts: { swap: 80, convert: 15 }, unknown: ["finalize"], basis: "the speed of the last 15 seconds" },
    live: { t: 30, done: 600, fps: 30, stalled_s: 0 },
  },
};

test("every step is listed in order, with the load and the conversion the engine does not report", () => {
  const views = stageViews(running);
  assert.deepEqual(views.map((one) => one.id), ["load", "scan", "prepass", "swap", "finalize", "convert"]);
  assert.deepEqual(views.map((one) => one.state), ["done", "done", "done", "running", "pending", "pending"]);
  assert.equal(views[0].seconds, 6);
  assert.equal(views[3].eta, 80);
  assert.equal(stageViews({ ...running, stage_details: [] }).length, 0);
});

test("a conversion that runs is the last step, and an ended one keeps its time", () => {
  const convert = { state: "running", progress: 0.5, message: "Converting" };
  assert.deepEqual(stageViews({ ...running, outcome: "done" }, convert).at(-1).progress, 0.5);
  const ended = stageViews({ ...running, outcome: "done", conversion: [{ seconds: 40, input_bytes: 2048, output_bytes: 1024, vmaf: 95.53 }] }).at(-1);
  assert.deepEqual([ended.id, ended.state, ended.seconds], ["convert", "done", 40]);
  assert.match(ended.detail, /became .*95\.5 of 100/);
});

test("a finished swap stays live while its result is converted", () => {
  const jobs = [{ id: "a", state: "done", results: ["a.mp4"] }, { id: "b", state: "done", results: ["b.mp4"] },
    { id: "c", state: "queued", results: [] }, { id: "d", state: "running", results: [] }];
  const converts = [{ source_kind: "result", source_id: "a.mp4", replaces: "a.mp4", state: "running" }, { source_kind: "result", source_id: "b.mp4", replaces: null, state: "done" }];
  assert.deepEqual(liveJobs(jobs, converts).map((job) => job.id), ["a", "d"]);
});

test("the steps of a frame use the typical time and leave out a wait that is not there", () => {
  const steps = swapSteps(running);
  assert.deepEqual(steps.map((one) => [one.id, one.ms]), [["decode", 2], ["enhancer", 14]]);
  assert.equal(steps[1].active, true);
});

test("stage times, samples, checks and clock times read as expected", () => {
  assert.deepEqual(stageSpans(running).map((one) => [one.id, one.from, one.to]), [["load", 0, 6], ["scan", 6, 8], ["swap", 8, 30]]);
  assert.deepEqual(series(running, "fps"), [[2, 28], [3, 31]]);
  assert.deepEqual(series(running, "nothing"), []);
  assert.deepEqual(outputChecks({ finalize: { checks: { colour_tags: false, duration: true } } }).map((one) => [one.label, one.passed]),
    [["Same colour settings", false], ["Same length", true]]);
  assert.match(clockTime(1000, 1000 * 1000), /\d/);
});

test("the view shows what is wrong, how long is left and every stage with its explanation", () => {
  const html = renderToStaticMarkup(createElement(AuditView, { record: running, now: 1040 * 1000 }));
  for (const words of ["Enhancer model ran 2.6× slower than usual", "Close other programs.", "Time left", "1 min 35 s",
    "Not counting finalize", "plus converting", "30.0 fps average", "Usually 41.0 fps", "Get the models ready", "Puts the new face into each frame", "What limits the speed",
    "Much slower", "Graphics card load", "When each stage ran"]) assert.ok(html.includes(words), words);
});

test("while the result is converted the headline says how long that still takes", () => {
  const convert = { state: "running", progress: 0.25, elapsed: 20, message: "Encoding" };
  const html = renderToStaticMarkup(createElement(AuditView, { record: { ...running, outcome: "done" }, convert, now: 1040 * 1000 }));
  for (const words of ["To convert, from its progress so far", "1 min 0 s", "The swap took"]) assert.ok(html.includes(words), words);
});

test("an old or picture record renders without crashing", () => {
  const html = renderToStaticMarkup(createElement(AuditView, { record: { ...running, outcome: "done", stage_details: [], pipeline: {},
    telemetry: undefined, analysis: { models: [], bottleneck: null, findings: [], usual: { runs: 0, fps: null } } } }));
  assert.ok(html.includes("Total time"));
  assert.ok(!html.includes("Pipeline stages"));
});

test("with no job running the live part says so", () => {
  assert.ok(renderToStaticMarkup(createElement(AuditLive)).includes("Nothing is running"));
});

test("a resumed swap's speed counts only the frames of its last attempt", () => {
  const done = { ...running, outcome: "done", frame_counts: { done: 3000, total: 3000, saved: 3000 }, stage_wall_s: { swap: 20 } };
  assert.equal(swapSpeed({ ...done, run_frame_counts: { done: 600, total: 600 } }), 30);
  assert.equal(swapSpeed(done), 150); // an older record has only the job's counts
});
