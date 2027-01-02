import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

const root = new URL("../src/", import.meta.url);
const readSrc = (path) => readFile(new URL(path, root), "utf8");

// Minimal browser globals needed by store/phone modules.
const stored = new Map();
globalThis.localStorage = {
  getItem: (key) => stored.get(key) ?? null,
  setItem: (key, value) => stored.set(key, value),
};
globalThis.location = new URL("http://localhost/");
globalThis.matchMedia = () => ({ matches: false });

test("history pushBackStep defers new pushState until in-flight history.back settles and ignores late popstate", async () => {
  const listeners = new Map();
  const calls = [];
  let state = null;
  let pendingBacks = 0;

  globalThis.window = {
    history: {
      get state() { return state; },
      pushState(next) {
        state = next;
        calls.push(["push", next?.recastBack ?? null]);
      },
      back() {
        pendingBacks += 1;
        calls.push(["back"]);
      },
    },
    addEventListener(type, fn) {
      listeners.set(type, fn);
    },
    setTimeout(fn) {
      // Never auto-expire in this test: simulate a slow WebView (>120ms).
      this._lastTimer = fn;
      return 1;
    },
    clearTimeout() {},
  };

  const { pushBackStep } = await import("../src/phone/history.ts");
  const popstate = () => listeners.get("popstate")?.({});

  const popped = [];
  // 1. Open A, then close A programmatically, then immediately open B before popstate fires.
  const leaveA = pushBackStep(() => popped.push("A"));
  leaveA();
  assert.equal(pendingBacks, 1);
  const leaveB = pushBackStep(() => popped.push("B"));
  // B's pushState must be deferred while A's history.back() is still in flight.
  assert.deepEqual(calls, [["push", 1], ["back"]]);

  // Simulate A's delayed popstate arriving after 250ms: B must stay open and now push its own entry.
  popstate();
  pendingBacks -= 1;
  assert.deepEqual(popped, []);
  assert.deepEqual(calls, [["push", 1], ["back"], ["push", 2]]);

  // Now a real system Back closes B.
  popstate();
  assert.deepEqual(popped, ["B"]);
  leaveB(); // already popped, no extra back()
  assert.equal(pendingBacks, 0);

  // 2. Open C, close C, immediately open D and close D before C's popstate arrives: D must never push.
  calls.length = 0;
  const leaveC = pushBackStep(() => popped.push("C"));
  leaveC();
  const leaveD = pushBackStep(() => popped.push("D"));
  leaveD();
  popstate();
  assert.deepEqual(calls, [["push", 3], ["back"]]);
  assert.deepEqual(popped, ["B"]);
});

test("trapTabWithin skips controls hidden via ancestor hidden, aria-hidden, disabled fieldset, or CSS", async () => {
  const { trapTabWithin } = await import("../src/phone/modalFocus.ts");

  let focused = null;
  const makeItem = (name, { tabIndex = 0, attrs = {}, closestMatch = false, display = "block", visibility = "visible" } = {}) => ({
    name,
    tabIndex,
    hasAttribute: (attr) => Boolean(attrs[attr]),
    getAttribute: (attr) => attrs[attr] ?? null,
    closest: () => (closestMatch ? {} : null),
    focus() { focused = name; },
    ownerDocument: {
      activeElement: null,
      defaultView: {
        getComputedStyle: () => ({ display, visibility }),
      },
    },
  });

  const visibleFirst = makeItem("first");
  const hiddenAncestor = makeItem("hidden-ancestor", { closestMatch: true });
  const cssHidden = makeItem("css-hidden", { display: "none" });
  const cssInvisible = makeItem("css-invisible", { visibility: "hidden" });
  const visibleLast = makeItem("last");
  const all = [visibleFirst, hiddenAncestor, cssHidden, cssInvisible, visibleLast];

  const doc = { activeElement: visibleLast };
  for (const item of all) item.ownerDocument.activeElement = doc.activeElement;

  const dialog = {
    ownerDocument: doc,
    querySelectorAll: () => all,
    contains: (el) => all.includes(el),
    focus() { focused = "dialog"; },
  };

  let prevented = false;
  trapTabWithin({ key: "Tab", shiftKey: false, preventDefault() { prevented = true; } }, dialog);
  assert.equal(prevented, true);
  assert.equal(focused, "first");

  doc.activeElement = visibleFirst;
  for (const item of all) item.ownerDocument.activeElement = doc.activeElement;
  focused = null;
  prevented = false;
  trapTabWithin({ key: "Tab", shiftKey: true, preventDefault() { prevented = true; } }, dialog);
  assert.equal(prevented, true);
  assert.equal(focused, "last");
});

test("resultViewerKeyAction ignores navigation and Escape while covered by a sheet", async () => {
  const { resultViewerKeyAction } = await import("../src/phone/ResultsTab.tsx");
  assert.equal(resultViewerKeyAction("ArrowLeft", false, false, true), null);
  assert.equal(resultViewerKeyAction("ArrowRight", false, false, true), null);
  assert.equal(resultViewerKeyAction("Escape", false, false, true), null);
  assert.equal(resultViewerKeyAction("ArrowRight", false, false, false), "next");
  assert.equal(resultViewerKeyAction("Escape", false, true, false), "close");
});

test("terminal press('s') tracks server confirmation text and loadLauncher guards stale/transient responses", async () => {
  const realFetch = globalThis.fetch;
  globalThis.window = {
    setTimeout: () => 1,
    clearTimeout: () => {},
  };
  try {
    const { useTerminal } = await import("../src/terminal/store.ts");
    useTerminal.setState({ local: true, stopArmed: false, repairing: false, launcher: null, launcherError: null });

    const realNow = Date.now;
    let fakeNow = 10_000;
    Date.now = () => fakeNow;
    try {
      // First S arms.
      globalThis.fetch = async () => new Response(JSON.stringify({ ok: true, message: "Press S once more to stop this one" }), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
      await useTerminal.getState().press("s");
      assert.equal(useTerminal.getState().stopArmed, true);

      // Second S arrives after server window expired or job changed: server asks again -> client MUST remain armed.
      fakeNow += 1000;
      await useTerminal.getState().press("s");
      assert.equal(useTerminal.getState().stopArmed, true);

      // Third S succeeds and cancels.
      fakeNow += 1000;
      globalThis.fetch = async () => new Response(JSON.stringify({ ok: true, message: "Stopping" }), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
      await useTerminal.getState().press("s");
      assert.equal(useTerminal.getState().stopArmed, false);
    } finally {
      Date.now = realNow;
    }

    // Transient /api/me failure must NOT escalate local: false back to local: true.
    useTerminal.setState({ local: false });
    globalThis.fetch = async (url) => {
      if (String(url).includes("/api/launcher")) {
        return new Response(JSON.stringify({ standalone: true, actions: [{ id: "repair", label: "Install again", enabled: true, confirm: null }] }), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      }
      return new Response("", { status: 503 });
    };
    await useTerminal.getState().loadLauncher();
    assert.equal(useTerminal.getState().local, false);

    // Stale loadLauncher response must NOT overwrite newer repairing state.
    let resolveOld;
    let call = 0;
    globalThis.fetch = (url) => {
      if (String(url).includes("/api/launcher")) {
        call += 1;
        if (call === 1) {
          return new Promise((resolve) => { resolveOld = resolve; });
        }
        return Promise.resolve(new Response(JSON.stringify({
          standalone: true,
          actions: [{ id: "repair", label: "Install again", enabled: true, confirm: null }],
        }), { status: 200, headers: { "content-type": "application/json" } }));
      }
      return Promise.resolve(new Response(JSON.stringify({ computer: "PC", local: true }), {
        status: 200,
        headers: { "content-type": "application/json" },
      }));
    };
    const oldReq = useTerminal.getState().loadLauncher();
    await useTerminal.getState().loadLauncher();
    assert.equal(useTerminal.getState().repairing, false);
    resolveOld(new Response(JSON.stringify({
      standalone: true,
      actions: [{ id: "repair", label: "Install again", enabled: false, confirm: null }],
    }), { status: 200, headers: { "content-type": "application/json" } }));
    await oldReq;
    assert.equal(useTerminal.getState().repairing, false);
  } finally {
    globalThis.fetch = realFetch;
  }
});

test("terminal key buttons expose accessible labels and mobile CSS preserves status note and 44px targets", async () => {
  const { TerminalKeys } = await import("../src/terminal/Live.tsx");
  const html = renderToStaticMarkup(createElement(TerminalKeys));
  for (const label of ["Open Recast (O)", "Pause (P)", "Stop this one (S)", "Results (R)", "Colours (T)", "Details (D)"]) {
    assert.ok(html.includes(`aria-label="${label}"`), `Missing aria-label for ${label}`);
  }
  assert.match(html, /<kbd aria-hidden="true">/);

  const css = await readSrc("terminal/terminal.css");
  assert.match(css, /@media \(max-width: 560px\)[\s\S]*\.term-drawer \.term-key\s*\{[^}]*min-height:\s*44px;/);
  assert.doesNotMatch(css, /\.term-drawer \.term-key span,\s*\.term-note\s*\{\s*display:\s*none;\s*\}/);
  assert.match(css, /\.term-note:empty\s*\{\s*display:\s*none;\s*\}/);
});

test("phone remote unpairing, async sheet guards, and 360px layout fixes are wired", async () => {
  const phoneApp = await readSrc("phone/PhoneApp.tsx");
  const convertSheet = await readSrc("phone/ConvertSheet.tsx");
  const filesTab = await readSrc("phone/FilesTab.tsx");
  const resultsTab = await readSrc("phone/ResultsTab.tsx");
  const swapTab = await readSrc("phone/SwapTab.tsx");
  const queueTab = await readSrc("phone/QueueTab.tsx");
  const phoneCss = await readSrc("phone/phone.css");

  // PhoneApp cancels uploads on all remote-unpair paths and guards disconnected poll.
  assert.match(phoneApp, /const unpaired = \(\) => \{\s*cancelUpload\(\);/);
  assert.match(phoneApp, /let active = true;[\s\S]*if \(active && !me\.local && !me\.device\)\s*\{\s*cancelUpload\(\);/);

  // ConvertSheet skips estimates for invalid targets, keeps edits on background profile change, guards submit close.
  assert.match(convertSheet, /if \(!targetReady\)\s*\{[\s\S]*setEstimate\(null\);/);
  assert.match(convertSheet, /\}, \[open, sourceKind, sourceId\]\);/);
  assert.match(convertSheet, /if \(sessionRef\.current === session\) onClose\(\);/);

  // FilesTab guards stale openShared/loadFolders and flashes loading instead of empty state on retry.
  assert.match(filesTab, /const stillViewing = viewingKeyRef\.current === requestedKey;/);
  assert.match(filesTab, /if \(!res\.target\) throw new Error\("Could not open that file\."\);/);
  assert.match(filesTab, /if \(!res\.sources\?\.length\) throw new Error\("Could not find a face in that file\."\);/);
  assert.match(filesTab, /const seq = \+\+foldersSeq\.current;\s*setFolders\(null\);/);

  // ResultsTab uses useResult before closing viewer, guards fullQualityPending, and avoids clobbering results on mount refresh.
  assert.match(resultsTab, /const target = await useResult\(active\.name\);\s*if \(!target\) return;/);
  assert.match(resultsTab, /disabled=\{fullQualityPending\}/);
  assert.match(resultsTab, /if \(force \|\| useStore\.getState\(\)\.results === before\)/);

  // SwapTab guards CaptureAnglesSheet state updates with scan.current === controller and uses beforeIds in onStart.
  assert.match(swapTab, /if \(scan\.current === controller\)\s*\{\s*setNote\(/);
  assert.match(swapTab, /if \(scan\.current === controller\)\s*\{\s*scan\.current = null;\s*setBusy\(false\);/);
  assert.match(swapTab, /const beforeIds = new Set\(useStore\.getState\(\)\.jobs\.map/);

  // QueueTab & phone.css 360px layout fixes.
  assert.match(queueTab, /<div className="ph-row-actions ph-wrap">/);
  assert.match(phoneCss, /\.ph-computer-label\s*\{[^}]*flex:\s*0 1 auto;[^}]*min-width:\s*0;/);
  assert.match(phoneCss, /\.ph-upload-top > span\s*\{[^}]*min-width:\s*0;[^}]*overflow-wrap:\s*anywhere;/);
  assert.match(phoneCss, /\.ph-partial-link\s*\{[^}]*min-height:\s*44px;/);
  assert.match(phoneCss, /\.ph-pair-screen[\s\S]*justify-content:\s*safe center;/);
  assert.match(phoneCss, /\.ph-pair-card\s*\{[^}]*margin-block:\s*auto;/);
});

test("the Android app is told which picked files reached the computer and which did not", async () => {
  const { reportUpload } = await import("../src/phone/bridge.ts");
  const told = [];
  globalThis.window = { ...globalThis.window, RecastApp: {
    uploaded: (names) => told.push(["uploaded", JSON.parse(names)]),
    notUploaded: (names) => told.push(["notUploaded", JSON.parse(names)]),
  } };
  try {
    reportUpload([{ name: "photo_1.jpg" }], true);
    reportUpload([{ name: "video_2.mp4" }, { name: "holiday.jpg" }], false);
    assert.deepEqual(told, [["uploaded", ["photo_1.jpg"]], ["notUploaded", ["video_2.mp4", "holiday.jpg"]]]);
  } finally {
    delete globalThis.window.RecastApp;
  }
});
