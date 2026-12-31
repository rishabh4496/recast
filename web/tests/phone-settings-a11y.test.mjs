import assert from "node:assert/strict";
import test from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

globalThis.window = {};
const stored = new Map([["recast.prefs", JSON.stringify({ textSize: 1.2 })]]);
globalThis.localStorage = {
  getItem: (key) => stored.get(key) ?? null,
  setItem: (key, value) => stored.set(key, value),
};
globalThis.location = new URL("http://localhost/");
globalThis.matchMedia = () => ({ matches: false });

const { SettingsTab } = await import("../src/phone/SettingsTab.tsx");
const { PhoneLiteToggle } = await import("../src/phone/PhoneLiteToggle.tsx");
const { Icon } = await import("../src/ui/Icons.tsx");
const { pairErrorMessage } = await import("../src/phone/PairScreen.tsx");
const { isPartial, resultViewerKeyAction } = await import("../src/phone/ResultsTab.tsx");
const { NightCard } = await import("../src/phone/QueueTab.tsx");
const { ApiError } = await import("../src/api/client.ts");
const { SettingInfo } = await import("../src/ui/SettingInfo.tsx");
const { badgeText, QUICK_LOOKS, RESOLUTIONS } = await import("../src/controls/modelInfo.ts");

test("phone text size slider exposes its percentage to screen readers", () => {
  const html = renderToStaticMarkup(createElement(SettingsTab, {
    me: { computer: "Recast computer", local: true },
    onDisconnected: () => {},
  }));

  assert.match(html, /id="ph-text-size"[^>]*aria-valuetext="120%"/);
});

test("converter choices and information controls have usable group and disclosure semantics", () => {
  const html = renderToStaticMarkup(createElement(SettingsTab, {
    me: { computer: "Recast computer", local: true },
    onDisconnected: () => {},
  }));
  assert.match(html, /class="ph-converter-options" role="radiogroup" aria-label="Default video converter"/);
  assert.match(html, /class="ph-converter-radio" type="radio"[^>]*id="ph-converter-a"[^>]*checked=""/);
  assert.match(html, /label for="ph-converter-a" class="ph-converter-choice"/);
  assert.match(html, /class="ph-converter-default" aria-hidden="true">Default/);
  assert.doesNotMatch(html, /aria-pressed="true" class="ph-converter-choice"/);
  assert.match(html, /class="ph-converter-info"[^>]*aria-expanded="false"/);
  assert.match(html, /class="cvt-profile-details" role="region"/);
});

test("resolution and CLIP notes describe actual model and download limits", () => {
  assert.match(RESOLUTIONS[0].hint, /256-native swappers use their 256px minimum/);
  assert.match(QUICK_LOOKS[0].description, /256-native swappers stay at 256/);
  assert.equal(badgeText({ id: "clip", installed: true, download_mb: 5 }), "Mask ready · base model may download on first use");
  assert.match(badgeText({ id: "clip", installed: false, download_mb: 5 }), /5 MB mask \+ ~351 MB base model/);
});

test("setting information is keyboard-operable native disclosure with a clear name", () => {
  const html = renderToStaticMarkup(createElement(SettingInfo, {
    label: "Parallel work",
    what: "Frame worker concurrency.",
    benefits: ["Can overlap pipeline work."],
    tradeoffs: ["Uses more memory."],
  }));
  assert.match(html, /<details class="setting-info">/);
  assert.match(html, /<summary aria-label="More about Parallel work">/);
  assert.match(html, /Can help/);
  assert.match(html, /Costs or limits/);
});

test("phone header Lite mode toggle exposes its on state", () => {
  const html = renderToStaticMarkup(createElement(PhoneLiteToggle, {
    enabled: true,
    onChange: () => {},
  }));

  assert.match(html, /aria-pressed="true"/);
  assert.match(html, />Lite mode</);
});

test("phone Lite mode toggle uses a crisp SVG icon, not an emoji or broken text", () => {
  const html = renderToStaticMarkup(createElement(PhoneLiteToggle, { enabled: false, onChange: () => {} }));

  assert.match(html, /<svg[^>]*aria-hidden="true"/);
  assert.match(html, /stroke-width="1.75"/);
  assert.match(html, /aria-pressed="false"/);
  assert.doesNotMatch(html, /[\u00c3\u00c2\u00f0\u0178]/, "no mojibake such as ðŸ§˜");
  assert.doesNotMatch(html, /\p{Extended_Pictographic}/u, "no emoji left in the button");
});

test("every navigation icon is a decorative 1.75px single-stroke SVG", () => {
  const names = ["studio", "editor", "batch", "facesets", "settings", "lite", "layout", "effect", "theme", "swap", "files", "queue", "results"];
  for (const name of names) {
    const html = renderToStaticMarkup(createElement(Icon, { name }));
    assert.match(html, /aria-hidden="true"/, name);
    assert.match(html, /stroke-width="1.75"/, name);
    assert.match(html, /stroke="currentColor"/, name);
    assert.match(html, new RegExp(`data-icon="${name}"`), name);
  }
});

test("pairing errors are mapped by status and never show the raw server message", () => {
  const raw = "raw-server-detail";
  assert.equal(pairErrorMessage(new ApiError(raw, 410)), "That code has expired. Make a new code in Settings → Phone.");
  assert.equal(pairErrorMessage(new ApiError(raw, 409)), "Phone access is off or already at its 20-phone limit.");
  assert.match(pairErrorMessage(new ApiError(raw, 429)), /Too many tries/);
  assert.match(pairErrorMessage(new ApiError(raw, 401)), /isn't valid/);
  assert.match(pairErrorMessage(new ApiError(raw, 0)), /Cannot reach your computer/);
  // a message that merely contains "rate" or "used" must not change the answer
  assert.match(pairErrorMessage(new ApiError("generate rate used", 500)), /Pairing didn't work/);
  for (const status of [0, 400, 401, 403, 404, 409, 410, 429, 500, 502]) {
    assert.doesNotMatch(pairErrorMessage(new ApiError(raw, status)), new RegExp(raw));
  }
});

test("partial output detection follows the server's result file name", () => {
  assert.equal(isPartial("Clip partial recast 20260102-030405.mp4"), true);
  assert.equal(isPartial("Clip partial recast 20260102-030405 (2).mp4"), true);
  assert.equal(isPartial("My partial recast notes.mp4"), false);
  assert.equal(isPartial("Clip recast 20260102-030405.mp4"), false);
  assert.equal(isPartial("Clip draft 20260102-030405.mp4"), false);
});

test("result viewer Escape always closes while arrow keys leave media controls alone", () => {
  assert.equal(resultViewerKeyAction("Escape", false, true), "close");
  assert.equal(resultViewerKeyAction("ArrowLeft", false, true), null);
  assert.equal(resultViewerKeyAction("ArrowRight", false, false), "next");
  assert.equal(resultViewerKeyAction("ArrowLeft", true, false), null);
});

test("overnight time fields show Off when empty and have readable names", () => {
  const night = {
    after: "nothing", keep_awake: false, stop_at: null, stop_how: "finish", start_at: null,
    can: { sleep: true, shutdown: false },
  };
  const html = renderToStaticMarkup(createElement(NightCard, { night, onChange: async () => {} }));

  assert.match(html, /aria-label="Pause at \(time of day\)"/);
  assert.match(html, /aria-label="Start again at \(time of day\)"/);
  assert.equal((html.match(/class="ph-time-off"[^>]*>Off</g) ?? []).length, 2);
  assert.match(html, /<label for="ph-stop-at">Pause at<\/label>/);
  assert.doesNotMatch(html, /aria-label="ph-(stop|start)-at"/);
});
