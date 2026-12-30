import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

import { api } from "../src/api/client.ts";
import { clampTargetMb, CONVERT_PROFILES, converterProfileById, detectConverterProfile, formatConvertRatio, formatDuration, isVideoFileName, makeConvertRequest, PRESETS, GOALS } from "../src/convert/helpers.ts";

const root = new URL("../src/", import.meta.url);
const source = (path) => readFile(new URL(path, root), "utf8");

test("converter API helpers use the WS-1 routes and request fields", async () => {
  const originalFetch = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, init = {}) => {
    calls.push({ url: String(url), init });
    if (init.method === "DELETE") return new Response(null, { status: 204 });
    return new Response(JSON.stringify({ ok: true }), { status: 200, headers: { "Content-Type": "application/json" } });
  };
  const estimateController = new AbortController();
  try {
    await api.convertCapabilities();
    await api.convertEstimate({ source_kind: "result", source_id: "clip.mp4", preset: "everywhere", goal: "auto" }, estimateController.signal);
    await api.convertJobs();
    await api.startConvert({ source_kind: "target", source_id: "target 1", preset: "smallest", goal: "target_size", target_mb: 200 });
    await api.cancelConvert("job /1");
    await api.deleteConvert("job /1");
  } finally { globalThis.fetch = originalFetch; }

  assert.deepEqual(calls.map((call) => `${call.init.method ?? "GET"} ${call.url}`), [
    "GET /api/convert/capabilities",
    "POST /api/convert/estimate",
    "GET /api/convert/jobs",
    "POST /api/convert/jobs",
    "POST /api/convert/jobs/job%20%2F1/cancel",
    "DELETE /api/convert/jobs/job%20%2F1",
  ]);
  assert.deepEqual(JSON.parse(calls[1].init.body), { source_kind: "result", source_id: "clip.mp4", preset: "everywhere", goal: "auto" });
  assert.equal(calls[1].init.signal, estimateController.signal);
  assert.deepEqual(JSON.parse(calls[3].init.body), { source_kind: "target", source_id: "target 1", preset: "smallest", goal: "target_size", target_mb: 200 });
});

test("converter helpers clamp target sizes, format ratios, and recognize video names", () => {
  assert.equal(clampTargetMb("350"), 350);
  assert.equal(clampTargetMb(""), 200);
  assert.equal(clampTargetMb(-12), 1);
  assert.equal(clampTargetMb(99999), 50000);
  assert.equal(clampTargetMb("not a number"), 200);
  assert.equal(formatDuration(59.6), "1:00");
  assert.equal(formatDuration(Number.NaN), "0:00");
  assert.equal(formatConvertRatio(10485760, 2097152), "5.0× smaller");
  assert.equal(formatConvertRatio(2097152, 10485760), "5.0× larger");
  assert.equal(formatConvertRatio(0, 20), "Size unavailable");
  assert.equal(isVideoFileName("movie.MP4"), true);
  assert.equal(isVideoFileName("movie.webm"), true);
  assert.equal(isVideoFileName("movie.png"), false);
  assert.deepEqual(makeConvertRequest({ kind: "target", id: "target-1" }, "smallest", "target_size", "350", true, true), {
    source_kind: "target", source_id: "target-1", preset: "smallest", goal: "target_size", target_mb: 350,
    max_shrink: true, smooth_gradients: true,
  });
});

test("converter profiles define A as the default and detect the three profile settings", () => {
  assert.equal(converterProfileById().id, "a");
  assert.equal(converterProfileById("unknown").id, "a");
  assert.deepEqual(CONVERT_PROFILES.map((profile) => profile.id), ["a", "b", "c"]);
  for (const profile of CONVERT_PROFILES) {
    assert.ok(profile.sizeCut);
    assert.ok(profile.lengthGuide);
    assert.ok(profile.achieves.length > 0);
    assert.ok(profile.downgrades.length > 0);
    assert.equal(detectConverterProfile(profile.settings.preset, profile.settings.goal,
      profile.settings.maxShrink, profile.settings.smoothGradients), profile.id);
  }
});

test("converter profile sizes are framed as estimates and playback is not guaranteed", () => {
  for (const profile of CONVERT_PROFILES) {
    assert.match(profile.sizeCut, /^Typical estimate:/);
    assert.match(profile.lengthGuide, /^Typical estimate:/);
    assert.ok(profile.achieves.length > 0);
    assert.ok(profile.downgrades.length > 0);
  }
  assert.match(PRESETS.find((item) => item.value === "older").detail, /no format can guarantee playback/i);
  assert.doesNotMatch(CONVERT_PROFILES.map((profile) => [...profile.achieves, ...profile.downgrades].join(" ")).join(" "), /visually lossless|VMAF 9[5-7]\+|preserves every/i);
  assert.match(CONVERT_PROFILES[2].summary, /Extra-small mode on/);
  assert.match(CONVERT_PROFILES[2].achieves.join(" "), /If FFmpeg has VMAF/);
  assert.match(CONVERT_PROFILES[0].achieves.join(" "), /Auto target of 95/);
  assert.match(CONVERT_PROFILES[1].achieves.join(" "), /same Auto target of 95 as A/);
  assert.match(CONVERT_PROFILES[2].achieves.join(" "), /97 instead of Auto's 95/);
  assert.match(GOALS.find((item) => item.value === "max_quality").detail, /does not guarantee that score for the full clip/);
  assert.match(CONVERT_PROFILES[2].achieves.join(" "), /up to five short samples/);
  assert.match(CONVERT_PROFILES[2].downgrades.join(" "), /live estimate/);
});

test("desktop and phone converter wiring keeps conversion events separate from HDR", async () => {
  const icons = await source("ui/Icons.tsx");
  const topbar = await source("TopBar.tsx");
  const store = await source("store.ts");
  const results = await source("phone/ResultsTab.tsx");
  const files = await source("phone/FilesTab.tsx");
  assert.match(icons, /\| "studio" \| "editor" \| "batch" \| "convert"/);
  assert.match(icons, /convert:\s*<><path/);
  assert.match(topbar, /\{ id: "convert", icon: "convert", label: "Convert" \}/);
  assert.match(topbar, /s\.converts\.filter/);
  assert.match(store, /event\.type === "convert_job"/);
  assert.match(store, /event\.converts \?\? \[\]/);
  assert.match(store, /event\.type === "converting"\) return acceptHdrEvent\(event\)/);
  assert.match(results, /className="ph-convert-strip"/);
  assert.match(results, /<ConvertSheet/);
  assert.match(files, /api\.openShared\(viewing\.folder\.id, viewing\.path, "target"\)/);
  assert.match(files, /<ConvertSheet/);
});

test("converter styles use theme tokens and keep Lite mode surfaces readable", async () => {
  const phoneCss = await readFile(new URL("../src/phone/phone.css", import.meta.url), "utf8");
  const convertCss = await readFile(new URL("../src/convert/convert.css", import.meta.url), "utf8");
  assert.doesNotMatch(phoneCss, /#[0-9a-f]{3,8}\b/i);
  assert.doesNotMatch(convertCss, /#[0-9a-f]{3,8}\b/i);
  assert.doesNotMatch(phoneCss, /:root\[data-calm\][^{]*\.cvt-phone-(?:file|toggle|estimate)/);
  assert.match(phoneCss, /\.cvt-phone-file \{[^}]*background: var\(--raise\)/s);
  assert.match(phoneCss, /\.cvt-phone-toggle \{[^}]*background: var\(--raise\)/s);
  assert.match(phoneCss, /\.cvt-phone-estimate \{[^}]*background: var\(--raise\)/s);
  assert.doesNotMatch(convertCss, /\[data-calm\][^{]*\.cvt-(?:job|estimate)/);
  assert.match(convertCss, /\[data-calm\] \.cvt-panel/);
  assert.match(phoneCss, /\.cvt-phone-start \{ min-height: 48px/);
  assert.match(phoneCss, /\.ph-convert-cancel \{[^}]*min-height: 44px/s);
});
