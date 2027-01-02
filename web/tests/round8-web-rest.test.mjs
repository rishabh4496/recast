import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const root = new URL("../src/", import.meta.url);
const readSrc = (path) => readFile(new URL(path, root), "utf8");

const docListeners = new Map();
const winListeners = new Map();
globalThis.window = {
  clearInterval,
  clearTimeout,
  setInterval,
  setTimeout,
  addEventListener: (event, fn) => {
    const list = winListeners.get(event) ?? [];
    list.push(fn);
    winListeners.set(event, list);
  },
  removeEventListener: (event, fn) => {
    winListeners.set(event, (winListeners.get(event) ?? []).filter((item) => item !== fn));
  },
  dispatchEvent: () => true,
};
globalThis.localStorage = { getItem: () => null, setItem: () => {} };
globalThis.sessionStorage = { getItem: () => null, setItem: () => {}, removeItem: () => {} };
globalThis.location = new URL("http://localhost/");
globalThis.matchMedia = () => ({ matches: false });
globalThis.document = {
  hidden: false,
  addEventListener: (event, fn) => {
    const list = docListeners.get(event) ?? [];
    list.push(fn);
    docListeners.set(event, list);
  },
  removeEventListener: (event, fn) => {
    docListeners.set(event, (docListeners.get(event) ?? []).filter((item) => item !== fn));
  },
};

const { useStore } = await import("../src/store.ts");
const { api, ApiError } = await import("../src/api/client.ts");
const { useTerminal } = await import("../src/terminal/store.ts");
const { setNameFrom } = await import("../src/facesets/name.ts");

const hex = (n) => n.toString(16).padStart(32, "0");
const makeDefaults = () => ({
  mode: "all", max_face_distance: 0.6, detection_threshold: 0.5, auto_rotate: false,
  no_face: "keep", skip_faceless: false, swapper: "hyperswap_zero", enhancer: "gpen_zero",
  enhancer_blend: 1, match_light: 0, steady_video: false, resolution: 256, swap_steps: 1,
  mask: "xseg_zero", mask_text: "", mask_top: 0, mask_bottom: 0, mask_left: 0, mask_right: 0,
  face_edge_blend: 20, restore_mouth: false, mouth_edge_blend: 20, mouth_top: 0, mouth_bottom: 0,
  mouth_left: 0, mouth_right: 0, inner_mouth_blend: 0.5, expression: "none", expression_strength: 0.5,
  match_pose: false, source_bank: false, image_format: "png", video_format: "mp4",
  video_codec: "h264_nvenc", video_quality: 20, keep_audio: true,
});
const makeCatalogue = () => ({
  defaults: makeDefaults(),
  swappers: [], enhancers: [], masks: [],
  codecs: { mp4: ["h264_nvenc", "libx264"], mkv: ["h264_nvenc"], webm: ["libvpx-vp9"] },
});
const makeSource = (id, name = `Face ${id}`, faceset_id = null) => ({
  id, name, pictures: 1, thumb: "", faceset_id,
});
const makeTarget = (id, name = `${id}.mp4`, frames = 10) => ({
  id, name, kind: "video", width: 64, height: 48, frames, fps: 30, duration: frames / 30,
});
const makeFace = (id, person) => ({
  id, person, box: [0, 0, 10, 10], score: 0.9, thumb: "", to_face: [1, 0, 0, 0, 1, 0],
});

test("useFaceset keeps the new source and assignments when WS replaced or removed old.id in flight", async () => {
  const priorUse = api.useFaceset;
  const priorDelete = api.deleteSource;
  const priorOrder = api.orderSources;
  let deleted = 0;
  try {
    const oldSource = makeSource("s-old", "Anna", "fs1");
    const newSource = makeSource("s-new", "Anna", "fs1");
    const faceId = hex(1);
    useStore.setState({
      catalogue: makeCatalogue(),
      shared: { options: makeDefaults(), sourceId: "s-old" },
      setups: {},
      assignments: { [faceId]: "s-old" },
      sources: [oldSource],
      targets: [], targetId: null, toasts: [],
    });
    api.useFaceset = async () => {
      // Simulate a WS sources event already delivering newSource and dropping oldSource.
      useStore.setState({ sources: [newSource] });
      return newSource;
    };
    api.deleteSource = async () => { deleted += 1; };
    api.orderSources = async (ids) => ids.map((id) => makeSource(id, "Anna", "fs1"));

    await useStore.getState().useFaceset("fs1");
    assert.deepEqual(useStore.getState().sources.map((s) => s.id), ["s-new"]);
    assert.equal(useStore.getState().shared?.sourceId, "s-new");
    assert.equal(useStore.getState().assignments[faceId], "s-new");
    assert.equal(deleted, 0, "must not delete old.id when it is already gone");
  } finally {
    api.useFaceset = priorUse;
    api.deleteSource = priorDelete;
    api.orderSources = priorOrder;
  }
});

test("acceptTargets and acceptSources deduplicate already-present ids", () => {
  const t1 = makeTarget("t1"), t2 = makeTarget("t2");
  const s1 = makeSource("s1"), s2 = makeSource("s2");
  useStore.setState({
    catalogue: makeCatalogue(),
    shared: { options: makeDefaults(), sourceId: "s1" },
    setups: {},
    targets: [t1], trims: { t1: [0, 10] }, targetId: "t1",
    sources: [s1], sourceId: "s1",
  });
  useStore.getState().acceptTargets([t1, t2, t2]);
  useStore.getState().acceptSources([s1, s2]);
  assert.deepEqual(useStore.getState().targets.map((t) => t.id), ["t1", "t2"]);
  assert.deepEqual(useStore.getState().sources.map((s) => s.id), ["s1", "s2"]);
});

test("concurrent addSources and uploadTargets keep uploading set until the last upload finishes", async () => {
  const priorAddSources = api.addSources;
  const priorAddTargets = api.addTargets;
  const resolvers = [];
  try {
    api.addSources = () => new Promise((resolve) => { resolvers.push(resolve); });
    useStore.setState({
      catalogue: makeCatalogue(),
      shared: { options: makeDefaults(), sourceId: null },
      setups: {}, sources: [], uploading: null, toasts: [],
    });
    const fakeFile = new File(["x"], "face.png", { type: "image/png" });
    const p1 = useStore.getState().addSources([fakeFile]);
    const p2 = useStore.getState().addSources([fakeFile]);
    assert.equal(useStore.getState().uploading, "sources");

    resolvers.shift()([makeSource("s1")]);
    await p1;
    assert.equal(useStore.getState().uploading, "sources", "must stay uploading while second request is in flight");

    resolvers.shift()([makeSource("s2")]);
    await p2;
    assert.equal(useStore.getState().uploading, null);

    const tResolvers = [];
    api.addTargets = () => new Promise((resolve) => { tResolvers.push(resolve); });
    const vid = new File(["x"], "clip.mp4", { type: "video/mp4" });
    const tp1 = useStore.getState().uploadTargets([vid]);
    const tp2 = useStore.getState().uploadTargets([vid]);
    assert.equal(useStore.getState().uploading, "targets");

    tResolvers.shift()([makeTarget("t1")]);
    await tp1;
    assert.equal(useStore.getState().uploading, "targets");

    tResolvers.shift()([makeTarget("t2")]);
    await tp2;
    assert.equal(useStore.getState().uploading, null);
  } finally {
    api.addSources = priorAddSources;
    api.addTargets = priorAddTargets;
  }
});

test("findPaintFaces ignores a stale failure for the same targetId:frame", async () => {
  const priorFind = api.findFaces;
  let rejectFirst;
  let resolveSecond;
  let call = 0;
  try {
    api.findFaces = () => {
      call += 1;
      if (call === 1) return new Promise((_r, reject) => { rejectFirst = reject; });
      return new Promise((resolve) => { resolveSecond = resolve; });
    };
    useStore.setState({
      targets: [makeTarget("t1", "a.mp4", 10)],
      targetId: "t1", frame: 0,
      paintFaces: null, paintPeople: {}, toasts: [],
    });
    const first = useStore.getState().findPaintFaces();
    const second = useStore.getState().findPaintFaces();
    resolveSecond([makeFace(hex(2), hex(20))]);
    await second;
    assert.equal(useStore.getState().paintFaces?.state, "ready");

    rejectFirst(new ApiError("Old failure", 500));
    await first;
    assert.equal(useStore.getState().paintFaces?.state, "ready");
  } finally {
    api.findFaces = priorFind;
  }
});

test("saveSession checks UTF-8 byte length instead of UTF-16 code units for keepalive", async () => {
  const realFetch = globalThis.fetch;
  const seen = [];
  try {
    globalThis.fetch = async (_url, init) => {
      seen.push(init);
      return new Response(JSON.stringify({ ok: true }), { status: 200, headers: { "content-type": "application/json" } });
    };
    // 20,000 emoji = 40,000 UTF-16 code units (< 48 KB) but 80,000 UTF-8 bytes (> 64 KB limit).
    await api.saveSession({ text: "😀".repeat(20_000) }, true);
    assert.equal(seen[0].keepalive, false);
    await api.saveSession({ text: "ok" }, true);
    assert.equal(seen[1].keepalive, true);
  } finally {
    globalThis.fetch = realFetch;
  }
});

test("terminal launch('repair') invalidates an in-flight loadLauncher response", async () => {
  const realFetch = globalThis.fetch;
  let resolveOldLauncher;
  try {
    useTerminal.setState({ local: true, working: null, outage: null, repairing: false, launcher: null, launcherError: null });
    useStore.setState({ toasts: [] });
    globalThis.fetch = (url) => {
      const target = String(url);
      if (target.includes("/api/launcher/repair")) {
        return Promise.resolve(new Response(JSON.stringify({ ok: true, message: "Started" }), {
          status: 200, headers: { "content-type": "application/json" },
        }));
      }
      if (target.includes("/api/launcher")) {
        return new Promise((resolve) => { resolveOldLauncher = resolve; });
      }
      return Promise.resolve(new Response(JSON.stringify({ computer: "PC", local: true }), {
        status: 200, headers: { "content-type": "application/json" },
      }));
    };

    const pendingLoad = useTerminal.getState().loadLauncher();
    await useTerminal.getState().launch("repair");
    assert.equal(useTerminal.getState().repairing, true);

    resolveOldLauncher(new Response(JSON.stringify({
      standalone: true,
      actions: [{ id: "repair", label: "Install again", enabled: true, confirm: null }],
    }), { status: 200, headers: { "content-type": "application/json" } }));
    await pendingLoad;

    assert.equal(useTerminal.getState().repairing, true, "stale loadLauncher must not clear repairing");
    assert.equal(useStore.getState().toasts.some((t) => /ended/i.test(t.text)), false);
  } finally {
    globalThis.fetch = realFetch;
  }
});

test("store status poll skips identical updates and ignores stale responses after unmount", async () => {
  const OriginalWebSocket = globalThis.WebSocket;
  const realSetInterval = window.setInterval;
  const priorStatus = api.status;
  let pollFn;
  let resolveStatus;
  let sets = 0;
  globalThis.WebSocket = class {
    constructor() {}
    close() {}
  };
  window.setInterval = (fn, ms) => {
    if (ms === 3000) { pollFn = fn; return 99; }
    return realSetInterval(fn, ms);
  };
  const sameEngine = { state: "ready", message: "Ready", provider: "CUDA" };
  const sameGpu = { name: "RTX", memory_used: 100, memory_total: 1000 };
  useStore.setState({ connected: true, engine: sameEngine, gpu: sameGpu });
  const unsub = useStore.subscribe((s, prev) => {
    if (s.engine !== prev.engine || s.gpu !== prev.gpu) sets += 1;
  });
  const stop = useStore.getState().init();
  try {
    api.status = async () => ({ engine: { ...sameEngine }, gpu: { ...sameGpu } });
    pollFn();
    await Promise.resolve();
    await Promise.resolve();
    assert.equal(sets, 0, "identical status poll must not trigger store updates");

    api.status = () => new Promise((resolve) => { resolveStatus = resolve; });
    pollFn();
    stop();
    resolveStatus({ engine: { state: "error", message: "Stale", provider: null }, gpu: null });
    await Promise.resolve();
    await Promise.resolve();
    assert.equal(useStore.getState().engine.message, "Ready");
  } finally {
    unsub();
    globalThis.WebSocket = OriginalWebSocket;
    window.setInterval = realSetInterval;
    api.status = priorStatus;
  }
});

test("setNameFrom keeps emoji intact and both angle-capture forms use it", async () => {
  const name = setNameFrom(`${"a".repeat(59)}😀.mp4 · Person 1`);
  assert.equal(/[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/.test(name), false);
  assert.ok(Array.from(name).length <= 60);

  const library = await readSrc("library/Library.tsx");
  const swapTab = await readSrc("phone/SwapTab.tsx");
  assert.match(library, /setCaptureName\(setNameFrom\(`\$\{target\?\.name \?\? "Video"\} · \$\{label\}`\)\);/);
  assert.match(swapTab, /setName\(setNameFrom\(`\$\{targetName\} · Person \$\{personNumber\}`\)\);/);
});

test("round 8 wiring guards across app.css, TopBar, settings, facesets, library, scene, terminal, and phone", async () => {
  const appCss = await readSrc("app.css");
  const topBar = await readSrc("TopBar.tsx");
  const backup = await readSrc("settings/BackupSection.tsx");
  const phoneSec = await readSrc("settings/PhoneSection.tsx");
  const setEditor = await readSrc("facesets/SetEditor.tsx");
  const shelf = await readSrc("facesets/Shelf.tsx");
  const library = await readSrc("library/Library.tsx");
  const libraryCss = await readSrc("library/library.css");
  const scene = await readSrc("scene/Scene.tsx");
  const logs = await readSrc("terminal/Logs.tsx");
  const logLines = await readSrc("terminal/LogLines.tsx");
  const swapTab = await readSrc("phone/SwapTab.tsx");
  const settingsTab = await readSrc("phone/SettingsTab.tsx");
  const resultsTab = await readSrc("phone/ResultsTab.tsx");

  // Desktop 390px .pages responsive grid.
  assert.match(appCss, /\.pages \{ display: grid; grid-template-columns: repeat\(auto-fit, minmax\(76px, 1fr\)\); \}/);
  // GpuMeter zero total guard.
  assert.match(topBar, /gpu\.memory_total > 0/);
  // BackupSection: hello never auto-downloads, currentBackup sequence guard, drop guarded during restore.
  assert.match(backup, /\(event\.type === "backup" \|\| asked\.has\(backup\.id\)\)/);
  assert.match(backup, /backupSeq\.current === mountSeq/);
  assert.match(backup, /if \(checkingRef\.current \|\| restoreBusy\.current\) return;/);
  assert.match(backup, /if \(restoreBusy\.current\) return;\s*const file = event\.dataTransfer\.files\[0\];/);
  // PhoneSection: separate refreshTicket, stopPairing on late startPairing, rename/folderPath guards.
  assert.match(phoneSec, /myRefresh === refreshTicket\.current\) setLoading\(false\)/);
  assert.match(phoneSec, /stopAtStart !== pairingStopSeq\.current/);
  assert.match(phoneSec, /editingRef\.current === id/);
  assert.match(phoneSec, /setFolderPath\(\(current\) => \(current === path \? "" : current\)\)/);
  // SetEditor: Escape cancels rename without saving, TagsEditor disabled & keeps text on error.
  assert.match(setEditor, /nameCancelled\.current = true;/);
  assert.match(setEditor, /maxLength=\{24\} aria-label="Add a tag"/);
  assert.match(setEditor, /if \(await onSave\(\[\.\.\.tags, value\]\)\)/);
  // Shelf: ref counter for busy.
  assert.match(shelf, /pendingRef\.current \+= 1;/);
  assert.match(shelf, /if \(pendingRef\.current > 0\) return;\s*void run\(\(\) => api\.changeFaceset/);
  // Library: waiting resets on targetId, scan.current guards, confirmation spans full row.
  assert.match(library, /useEffect\(\(\) => \{ setWaiting\(null\); \}, \[targetId\]\);/);
  assert.match(library, /if \(scan\.current === controller\) setCaptureNote/);
  assert.match(libraryCss, /\.lib-row > \.lib-remove-confirm \{ grid-column: 1 \/ -1; \}/);
  // Scene: busy effects show immediately and hidden prop re-paints on tab return.
  assert.match(scene, /if \(calm \|\| busy\) \{\s*target\.fade\.current = 1;/);
  assert.match(scene, /<SceneHost stage=\{stage\} hidden=\{hidden\} \/>/);
  // Logs & LogLines: reqSeq guard, warning count matches filter, scroll dep includes text.
  assert.match(logs, /wanted\.current !== name \|\| seq !== reqSeq\.current/);
  assert.match(logs, /const count = all\?\.filter\(\(line\) => line\.level !== "plain"\)\.length \?\? 0;/);
  assert.match(logLines, /\[lastId, lastText, lines\.length\]/);
  // Phone tabs: SwapTab abort checks + running disables refresh; SettingsTab uses currentTarget.value; ResultsTab guards delete/refresh/pointercancel.
  assert.match(swapTab, /await loadFacesets\(\);\s*if \(controller\.signal\.aborted \|\| scan\.current !== controller\) return;/);
  assert.match(swapTab, /Boolean\(running\)/);
  assert.match(settingsTab, /onPointerUp=\{\(e\) => applySize\(Number\(e\.currentTarget\.value\)\)\}/);
  assert.match(resultsTab, /if \(seq !== refreshSeq\.current\) return;/);
  assert.match(resultsTab, /onPointerCancel=\{\(\) => \{ swipeStart\.current = null; \}\}/);
  assert.match(resultsTab, /if \(!useStore\.getState\(\)\.results\.some\(\(r\) => r\.name === targetName\)\) setOpenName\(\(open\) => \(open === targetName \? next : open\)\);/);
});
