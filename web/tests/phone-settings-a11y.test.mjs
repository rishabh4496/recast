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

test("phone text size slider exposes its percentage to screen readers", () => {
  const html = renderToStaticMarkup(createElement(SettingsTab, {
    me: { computer: "Recast computer", local: true },
    onDisconnected: () => {},
  }));

  assert.match(html, /id="ph-text-size"[^>]*aria-valuetext="120%"/);
});

test("phone header Lite mode toggle exposes its on state", () => {
  const html = renderToStaticMarkup(createElement(PhoneLiteToggle, {
    enabled: true,
    onChange: () => {},
  }));

  assert.match(html, /aria-pressed="true"/);
  assert.match(html, />Lite mode</);
});
