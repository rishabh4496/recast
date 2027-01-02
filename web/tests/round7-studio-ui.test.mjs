import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { Viewport } from "../src/stage/viewport.ts";
import { Segmented, Slider, Toggle } from "../src/ui/ui.tsx";

const read = (path) => readFileSync(new URL(path, import.meta.url), "utf8");

test("stage.css wraps top toolbar before 1280x720 clips Full screen or Download", () => {
  const css = read("../src/stage/stage.css");
  assert.match(css, /\.stage-bar\s*\{[^}]*max-width:\s*100%/);
  assert.match(css, /\.stage-top,\s*\.stage-bottom\s*\{[^}]*min-width:\s*0/);
  assert.match(css, /\.stage-result-name\s*\{[^}]*max-width:\s*240px/);
  assert.match(css, /@container stage \(max-width:\s*780px\)\s*\{[^}]*flex-wrap:\s*wrap/);
});

test("controls.css allows scrolling when the panel is shorter than header plus body", () => {
  const css = read("../src/controls/controls.css");
  assert.match(css, /\.ctl-panel\s*\{[^}]*overflow-y:\s*auto/);
  assert.match(css, /\.ctl-stage\s*\{[^}]*min-height:\s*220px/);
});

test("Stage guards peek against modifiers, overlays, and pointercancel", () => {
  const src = read("../src/stage/Stage.tsx");
  assert.match(src, /isContentEditable/);
  assert.match(src, /hasOverlay\(\)/);
  assert.match(src, /event\.ctrlKey \|\| event\.metaKey \|\| event\.altKey \|\| hasOverlay\(\)/);
  assert.match(src, /onPointerCancel=\{\(\) => setPeek\(false\)\}/);
  assert.match(src, /onBlur=\{\(\) => setPeek\(false\)\}/);
});

test("Picture clears failedKey on success and feature-detects requestVideoFrameCallback", () => {
  const src = read("../src/stage/Picture.tsx");
  assert.match(src, /if \(failedKey\.current === key\) failedKey\.current = null;/);
  assert.match(src, /typeof element\.requestVideoFrameCallback === "function"/);
  assert.match(src, /if \(supportsVfc\) element\.cancelVideoFrameCallback\(request\);/);
});

test("ResultView guards jump duration, clears playUntil on manual controls, and disables dead controls on error", () => {
  const src = read("../src/stage/ResultView.tsx");
  assert.match(src, /if \(!Number\.isFinite\(dur\) \|\| dur <= 0\)/);
  assert.match(src, /onChange=\{\(event\) => \{ playUntil\.current = null;/);
  assert.match(src, /disabled=\{failed\} onClick=\{toggle\}/);
  assert.match(src, /disabled=\{failed\} aria-label="Position"/);
});

test("FaceBoxes guards pointer target, stops Escape propagation, and restores focus", () => {
  const src = read("../src/stage/FaceBoxes.tsx");
  assert.match(src, /event\.target instanceof Element/);
  assert.match(src, /event\.stopPropagation\(\)/);
  assert.match(src, /triggers\.current\[id\]\?\.focus\(\)/);
});

test("Viewport.setRoom recomputes rest offset even when zoomed in", () => {
  const prevCancel = globalThis.cancelAnimationFrame;
  const prevReq = globalThis.requestAnimationFrame;
  globalThis.cancelAnimationFrame = () => {};
  globalThis.requestAnimationFrame = () => 0;
  try {
    const viewport = new Viewport();
    viewport.calm = true;
    viewport.box = { width: 800, height: 600 };
    viewport.setMedia(1600, 900);
    viewport.zoomTo(2);
    assert.equal(viewport.atFit, false);
    viewport.setRoom(0, 200);
    assert.equal(viewport.rest.x, -100);
    viewport.setRoom(0, 0);
    assert.equal(viewport.rest.x, 0);
  } finally {
    globalThis.cancelAnimationFrame = prevCancel;
    globalThis.requestAnimationFrame = prevReq;
  }
});

test("Expression measures rendered CSS grid columns for ArrowUp/ArrowDown", () => {
  const src = read("../src/controls/Expression.tsx");
  assert.match(src, /getComputedStyle\(gridRef\.current\)\.gridTemplateColumns/);
  assert.match(src, /expressionArrowIndex\(index, event\.key, CHOICES\.length, measured > 0 \? measured : COLUMNS\)/);
});

test("MaskTextInput flushes pending mask_text edits on unmount", () => {
  const src = read("../src/controls/sections.tsx");
  assert.match(src, /latestText\.current !== pushed\.current/);
  assert.match(src, /latestSetOption\.current\("mask_text", latestText\.current\)/);
});

test("Studio prevents inverted Splitter max < min and Splitter cleans up data-resizing on unmount", () => {
  const studio = read("../src/layout/Studio.tsx");
  assert.match(studio, /Math\.max\(LIMITS\.left\[0\], Math\.min\(LIMITS\.left\[1\]/);
  assert.match(studio, /Math\.max\(LIMITS\.right\[0\], Math\.min\(LIMITS\.right\[1\]/);
  assert.match(studio, /Math\.max\(LIMITS\.jobs\[0\], Math\.min\(LIMITS\.jobs\[1\]/);
  const splitter = read("../src/layout/Splitter.tsx");
  assert.match(splitter, /delete document\.documentElement\.dataset\.resizing;/);
  assert.match(splitter, /Math\.min\(Math\.max\(min, max\), Math\.max\(min, next\)\)/);
});

test("OverviewBar handles lost pointer capture and Timeline clamps trim frames and restores focus on Escape", () => {
  const ov = read("../src/timeline/OverviewBar.tsx");
  assert.match(ov, /onLostPointerCapture=\{handlePointerEnd\}/);
  const tl = read("../src/timeline/Timeline.tsx");
  assert.match(tl, /clamp\(useStore\.getState\(\)\.frame, 0, Math\.max\(0, target\.frames - 1\)\)/);
  assert.match(tl, /buttonRef\.current\?\.focus\(\)/);
  const css = read("../src/timeline/timeline.css");
  assert.match(css, /\.tl-chips\s*\{[^}]*overflow-y:\s*hidden;[^}]*padding:\s*5px 5px 6px/);
});

test("Slider guards zero-span ranges and Segmented uses roving tabIndex", () => {
  const sliderHtml = renderToStaticMarkup(createElement(Slider, {
    label: "Test",
    value: 5,
    min: 5,
    max: 5,
    onChange: () => {},
  }));
  assert.match(sliderHtml, /--fill:0%/);
  assert.doesNotMatch(sliderHtml, /NaN/);

  const segHtml = renderToStaticMarkup(createElement(Segmented, {
    label: "Scope",
    value: "b",
    options: [
      { value: "a", label: "A" },
      { value: "b", label: "B" },
    ],
    onChange: () => {},
  }));
  assert.match(segHtml, /aria-checked="false"[^>]*tabindex="-1"/i);
  assert.match(segHtml, /aria-checked="true"[^>]*tabindex="0"/i);

  const toggleHtml = renderToStaticMarkup(createElement(Toggle, {
    label: "Disabled switch",
    checked: true,
    disabled: true,
    onChange: () => {},
  }));
  assert.match(toggleHtml, /disabled=""/);
  const uiCss = read("../src/ui/ui.css");
  assert.match(uiCss, /:is\(button, input, select, textarea, summary, a, \[tabindex\]\):focus-visible/);
  assert.match(uiCss, /\.toggle:has\(input:disabled\)/);
});
