import assert from "node:assert/strict";
import test from "node:test";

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
globalThis.localStorage = {
  getItem: () => null,
  setItem: () => {},
};
globalThis.sessionStorage = {
  getItem: () => null,
  setItem: () => {},
  removeItem: () => {},
};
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
const { api, ApiError, listen } = await import("../src/api/client.ts");

const hex = (n) => n.toString(16).padStart(32, "0");
const makeTarget = (id, name = `${id}.mp4`, frames = 10) => ({
  id, name, kind: "video", width: 64, height: 48, frames, fps: 30, duration: frames / 30,
});
const makeSource = (id, name = `Face ${id}`, faceset_id = null) => ({
  id, name, pictures: 1, thumb: "", faceset_id,
});
const makeFace = (id, person) => ({
  id, person, box: [0, 0, 10, 10], score: 0.9, thumb: "", to_face: [1, 0, 0, 0, 1, 0],
});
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
const makeStatus = (version, downloadState = "idle") => ({
  current_version: "0.5.0",
  install_mode: "standalone",
  can_install_in_app: true,
  update: version ? { version, method: "patch", size: 100, release_url: "https://example.com", notes: "" } : null,
  download: { state: downloadState, done: 0, total: 0, filename: null, message: null },
});

test("saveProject does not overwrite a project opened while saving is in flight", async () => {
  const priorSave = api.saveProject;
  const priorOpen = api.openProject;
  const priorProjects = api.projects;
  let finishSave;
  api.saveProject = () => new Promise((resolve) => { finishSave = resolve; });
  api.openProject = async () => ({
    id: hex(2), name: "Project B", sources: [], targets: [makeTarget("t2", "b.mp4")], state: { version: 1 },
  });
  api.projects = async () => [];
  useStore.setState({
    catalogue: makeCatalogue(),
    projectId: hex(1), projectName: "Project A", projectDirty: true,
    sources: [], targets: [makeTarget("t1", "a.mp4")], targetId: "t1",
    trims: { t1: [0, 10] }, shared: { options: makeDefaults(), sourceId: null }, setups: {},
    toasts: [],
  });
  try {
    const saving = useStore.getState().saveProject();
    await useStore.getState().openProject(hex(2));
    assert.equal(useStore.getState().projectId, hex(2));
    assert.equal(useStore.getState().projectName, "Project B");

    finishSave({ id: hex(1), name: "Project A", created: 1, updated: 2 });
    await saving;
    assert.equal(useStore.getState().projectId, hex(2));
    assert.equal(useStore.getState().projectName, "Project B");
  } finally {
    api.saveProject = priorSave;
    api.openProject = priorOpen;
    api.projects = priorProjects;
  }
});

test("renameProject returns false on error and ignores stale rename after project switch", async () => {
  const priorRename = api.renameProject;
  const priorProjects = api.projects;
  api.projects = async () => [];
  try {
    useStore.setState({ projectId: hex(1), projectName: "Alpha", projectDirty: false, toasts: [] });
    api.renameProject = async () => { throw new ApiError("Name rejected", 400); };
    assert.equal(await useStore.getState().renameProject("Bad"), false);
    assert.equal(useStore.getState().projectName, "Alpha");

    let finishRename;
    api.renameProject = () => new Promise((resolve) => { finishRename = resolve; });
    const pending = useStore.getState().renameProject("Alpha 2");
    useStore.setState({ projectId: hex(2), projectName: "Beta" });
    finishRename({ id: hex(1), name: "Alpha 2", created: 1, updated: 2 });
    assert.equal(await pending, true);
    assert.equal(useStore.getState().projectName, "Beta");
  } finally {
    api.renameProject = priorRename;
    api.projects = priorProjects;
  }
});

test("openProject ignores a slow earlier response after a newer project opens", async () => {
  const priorOpen = api.openProject;
  const priorProjects = api.projects;
  let finishFirst;
  api.projects = async () => [];
  api.openProject = (id) => id === hex(1)
    ? new Promise((resolve) => { finishFirst = resolve; })
    : Promise.resolve({ id: hex(2), name: "Second", sources: [], targets: [], state: { version: 1 } });
  useStore.setState({ catalogue: makeCatalogue(), toasts: [] });
  try {
    const first = useStore.getState().openProject(hex(1));
    await useStore.getState().openProject(hex(2));
    finishFirst({ id: hex(1), name: "First", sources: [], targets: [], state: { version: 1 } });
    await first;
    assert.equal(useStore.getState().projectId, hex(2));
    assert.equal(useStore.getState().projectName, "Second");
  } finally {
    api.openProject = priorOpen;
    api.projects = priorProjects;
  }
});

test("duplicateTarget preserves paintPeople and defaults missing trims", async () => {
  const priorCopy = api.copyTarget;
  const person = hex(9);
  const face = makeFace(hex(8), person);
  const paintData = [{ person, keys: [{ frame: 0, strokes: [{ kind: "original", size: 0.1, points: [[0, 0]] }] }] }];
  api.copyTarget = async () => makeTarget("t1-copy", "clip-copy.mp4", 12);
  useStore.setState({
    targets: [makeTarget("t1", "clip.mp4", 12)],
    trims: {},
    shared: { options: makeDefaults(), sourceId: null },
    setups: {},
    paint: { t1: paintData },
    paintPeople: {},
    people: { t1: [face] },
    toasts: [],
  });
  try {
    await useStore.getState().duplicateTarget("t1");
    assert.deepEqual(useStore.getState().trims["t1-copy"], [0, 12]);
    assert.deepEqual(useStore.getState().paint["t1-copy"], paintData);
    assert.equal(useStore.getState().paintPeople["t1-copy"]?.[0]?.person, person);
  } finally {
    api.copyTarget = priorCopy;
  }
});

test("loadUpdates clears updateLoading when non-silent call ends during silent read and ignores stale status", async () => {
  const priorUpdates = api.updates;
  const priorCheck = api.checkUpdates;
  let finishRead;
  let finishCheck;
  api.updates = () => new Promise((resolve) => { finishRead = resolve; });
  api.checkUpdates = () => new Promise((resolve) => { finishCheck = resolve; });
  useStore.setState({ updateStatus: null, updateError: null, updateLoading: false, updateBusy: false });
  try {
    const silentRead = useStore.getState().loadUpdates(false, true);
    const loudCheck = useStore.getState().loadUpdates(true, false);
    assert.equal(useStore.getState().updateLoading, true);

    finishCheck(makeStatus("0.6.0", "downloading"));
    await loudCheck;
    assert.equal(useStore.getState().updateLoading, false);
    assert.equal(useStore.getState().updateStatus?.update?.version, "0.6.0");

    finishRead(makeStatus("0.5.0", "idle"));
    await silentRead;
    assert.equal(useStore.getState().updateStatus?.update?.version, "0.6.0");
    assert.equal(useStore.getState().updateStatus?.download.state, "downloading");
  } finally {
    api.updates = priorUpdates;
    api.checkUpdates = priorCheck;
  }
});

test("moveSource ignores missing source and does not roll back concurrent changes on error", async () => {
  const priorOrder = api.orderSources;
  const s1 = makeSource("s1"), s2 = makeSource("s2"), s3 = makeSource("s3");
  useStore.setState({ sources: [s1, s2], toasts: [] });
  try {
    await useStore.getState().moveSource("missing", 0);
    assert.deepEqual(useStore.getState().sources.map((s) => s.id), ["s1", "s2"]);

    let rejectOrder;
    api.orderSources = () => new Promise((_resolve, reject) => { rejectOrder = reject; });
    const moving = useStore.getState().moveSource("s2", 0);
    assert.deepEqual(useStore.getState().sources.map((s) => s.id), ["s2", "s1"]);
    useStore.setState({ sources: [s3] });
    rejectOrder(new ApiError("Boom", 500));
    await moving;
    assert.deepEqual(useStore.getState().sources.map((s) => s.id), ["s3"]);
  } finally {
    api.orderSources = priorOrder;
  }
});

test("useFaceset deduplicates source if WS event already added it and does not delete matching id", async () => {
  const priorUse = api.useFaceset;
  const priorDelete = api.deleteSource;
  const priorOrder = api.orderSources;
  let deleted = 0;
  try {
    const existing = makeSource("s1", "A", "fs1");
    useStore.setState({
      catalogue: makeCatalogue(),
      shared: { options: makeDefaults(), sourceId: "s1" },
      setups: {}, assignments: {},
      sources: [existing],
      targets: [], targetId: null, toasts: [],
    });
    api.useFaceset = async () => existing;
    api.deleteSource = async () => { deleted += 1; };
    api.orderSources = async (ids) => ids.map((id) => makeSource(id));
    await useStore.getState().useFaceset("fs1");
    assert.equal(deleted, 0);

    const added = makeSource("s2", "B", "fs2");
    useStore.setState({ sources: [] });
    api.useFaceset = async () => {
      useStore.setState({ sources: [added] });
      return added;
    };
    await useStore.getState().useFaceset("fs2");
    assert.deepEqual(useStore.getState().sources.map((s) => s.id), ["s2"]);
  } finally {
    api.useFaceset = priorUse;
    api.deleteSource = priorDelete;
    api.orderSources = priorOrder;
  }
});

test("findFaces deduplicates assigned faces and ignores older frame results; findPaintFaces skips deleted targets", async () => {
  const priorFind = api.findFaces;
  const f1 = makeFace(hex(1), hex(10));
  const f2 = makeFace(hex(2), hex(20));
  let finishFrame1;
  let finishFrame2;
  useStore.setState({
    targets: [makeTarget("t1", "a.mp4", 30)],
    targetId: "t1", frame: 1,
    people: { t1: [f1] },
    peopleFrame: { t1: 1 },
    assignments: { [f1.id]: "s1" },
    paintPeople: {},
    paintFaces: null,
    shared: { options: makeDefaults(), sourceId: null },
    setups: {}, toasts: [],
  });
  try {
    api.findFaces = (_id, frame) => frame === 1
      ? new Promise((resolve) => { finishFrame1 = resolve; })
      : new Promise((resolve) => { finishFrame2 = resolve; });
    const p1 = useStore.getState().findFaces();
    useStore.setState({ frame: 2 });
    const p2 = useStore.getState().findFaces();

    finishFrame2([f1, f2]);
    await p2;
    finishFrame1([makeFace(hex(3), hex(30))]);
    await p1;
    assert.deepEqual(useStore.getState().people.t1.map((f) => f.id), [f1.id, f2.id]);
    assert.equal(useStore.getState().peopleFrame.t1, 2);

    let finishPaint;
    api.findFaces = () => new Promise((resolve) => { finishPaint = resolve; });
    const pp = useStore.getState().findPaintFaces();
    useStore.setState({ targets: [] });
    finishPaint([f2]);
    await pp;
    assert.equal(useStore.getState().paintPeople.t1, undefined);
  } finally {
    api.findFaces = priorFind;
  }
});

test("listen handles synchronous WebSocket constructor errors and schedules reconnect", () => {
  const OriginalWebSocket = globalThis.WebSocket;
  const originalSetTimeout = window.setTimeout;
  const connections = [];
  let scheduled = 0;
  globalThis.WebSocket = class {
    constructor() { throw new Error("blocked"); }
  };
  window.setTimeout = () => { scheduled += 1; return 1; };
  try {
    const stop = listen(() => {}, (connected) => connections.push(connected));
    assert.deepEqual(connections, [false]);
    assert.equal(scheduled, 1);
    assert.doesNotThrow(() => stop());
  } finally {
    globalThis.WebSocket = OriginalWebSocket;
    window.setTimeout = originalSetTimeout;
  }
});

test("reconnect load ignores stale older response and preserves loaded facesets", async () => {
  const OriginalWebSocket = globalThis.WebSocket;
  const prior = {
    options: api.options, sources: api.sources, targets: api.targets,
    results: api.results, presets: api.presets, settings: api.settings,
    projects: api.projects, session: api.session, facesets: api.facesets,
  };
  let socket;
  globalThis.WebSocket = class {
    constructor() { socket = this; }
    close() {}
  };
  const fs = [{ id: "fs1", name: "Alice", created: 1, updated: 1, pictures: [], favourite: false, tags: [], note: "", used: 0, in_cast: false, folder: "", quality: null }];
  let resolveFirstTargets;
  let targetCalls = 0;
  api.options = async () => makeCatalogue();
  api.sources = async () => [];
  api.targets = () => {
    targetCalls += 1;
    if (targetCalls === 1) return new Promise((resolve) => { resolveFirstTargets = resolve; });
    return Promise.resolve([makeTarget("t-new", "new.mp4")]);
  };
  api.results = async () => [];
  api.presets = async () => [];
  api.settings = async () => ({
    threads: 2, keep_models: true, output_dir: "", output_folder: "C:\\out",
    engine: "cuda", precision: "mixed", converter_profile: "a", auto_convert: false,
    faster_installed: false, faster_busy: false, faster_note: "off", faster_can_remove: false,
  });
  api.projects = async () => [];
  api.session = async () => ({ state: null });
  api.facesets = async () => fs;
  useStore.setState({ facesets: fs, targets: [], targetId: null, toasts: [] });
  useStore.setState({ frame: 0 });
  const stop = useStore.getState().init();
  try {
    const hello = { type: "hello", engine: { state: "ready", message: "Ready", provider: "CUDA" }, jobs: [], queue: { paused: false, order: [] }, edits: [] };
    socket.onmessage({ data: JSON.stringify(hello) });
    socket.onmessage({ data: JSON.stringify(hello) });
    await new Promise((resolve) => setTimeout(resolve, 20));
    resolveFirstTargets([makeTarget("t-old", "old.mp4")]);
    await new Promise((resolve) => setTimeout(resolve, 20));
    assert.deepEqual(useStore.getState().targets.map((t) => t.id), ["t-new"]);
    assert.deepEqual(useStore.getState().facesets, fs);
  } finally {
    stop();
    globalThis.WebSocket = OriginalWebSocket;
    Object.assign(api, prior);
  }
});

test("changeSettings still saves settings when refreshing results fails", async () => {
  const priorChange = api.changeSettings;
  const priorResults = api.results;
  const saved = {
    threads: 2, keep_models: true, output_dir: "D:\\out", output_folder: "D:\\out",
    engine: "cuda", precision: "mixed", converter_profile: "a", auto_convert: false,
    faster_installed: false, faster_busy: false, faster_note: "off", faster_can_remove: false,
  };
  api.changeSettings = async () => saved;
  api.results = async () => { throw new ApiError("Disk offline", 500); };
  useStore.setState({ settings: null, viewing: "old.mp4", results: [{ name: "old.mp4", size: 1, created: 1, kind: "video", draft: false }], toasts: [] });
  try {
    await useStore.getState().changeSettings({ output_dir: "D:\\out" });
    assert.deepEqual(useStore.getState().settings, saved);
    assert.equal(useStore.getState().viewing, null);
    assert.equal(useStore.getState().toasts.some((t) => t.kind === "error"), true);
  } finally {
    api.changeSettings = priorChange;
    api.results = priorResults;
  }
});

test("keepSource handles api.sources failure without rejecting and still confirms save", async () => {
  const priorKeep = api.keepSource;
  const priorFacesets = api.facesets;
  const priorSources = api.sources;
  api.keepSource = async () => ({ id: "fs1", name: "Alice", created: 1, updated: 1, pictures: [], favourite: false, tags: [], note: "", used: 0, in_cast: true, folder: "", quality: null });
  api.facesets = async () => [];
  api.sources = async () => { throw new ApiError("Temporary read error", 500); };
  useStore.setState({ toasts: [] });
  try {
    await assert.doesNotReject(() => useStore.getState().keepSource("s1"));
    assert.equal(useStore.getState().toasts.some((t) => t.kind === "success" && t.text.includes("Alice")), true);
    assert.equal(useStore.getState().toasts.some((t) => t.kind === "error"), true);
  } finally {
    api.keepSource = priorKeep;
    api.facesets = priorFacesets;
    api.sources = priorSources;
  }
});

test("session save while hidden is flushed on visibility restore and non-urgent saves are serialized", async () => {
  const OriginalWebSocket = globalThis.WebSocket;
  const originalSetTimeout = window.setTimeout;
  const prior = {
    options: api.options, sources: api.sources, targets: api.targets,
    results: api.results, presets: api.presets, settings: api.settings,
    projects: api.projects, session: api.session, saveSession: api.saveSession,
  };
  let socket;
  globalThis.WebSocket = class {
    constructor() { socket = this; }
    close() {}
  };
  const timers = [];
  window.setTimeout = (fn, ms) => {
    if (ms === 800) { timers.push(fn); return timers.length; }
    return originalSetTimeout(fn, ms);
  };
  const calls = [];
  const resolvers = [];
  api.options = async () => makeCatalogue();
  api.sources = async () => [];
  api.targets = async () => [makeTarget("t1", "a.mp4", 10), makeTarget("t2", "b.mp4", 10)];
  api.results = async () => [];
  api.presets = async () => [];
  api.settings = async () => ({
    threads: 2, keep_models: true, output_dir: "", output_folder: "C:\\out",
    engine: "cuda", precision: "mixed", converter_profile: "a", auto_convert: false,
    faster_installed: false, faster_busy: false, faster_note: "off", faster_can_remove: false,
  });
  let resolveLoaded;
  const loaded = new Promise((resolve) => { resolveLoaded = resolve; });
  api.projects = async () => { resolveLoaded(); return []; };
  api.session = async () => ({ state: null });
  api.saveSession = (state, urgent) => new Promise((resolve) => {
    calls.push({ frame: state.project.frame, urgent });
    resolvers.push(resolve);
  });
  useStore.setState({ frame: 0 });
  const stop = useStore.getState().init();
  try {
    const hello = { type: "hello", engine: { state: "ready", message: "Ready", provider: "CUDA" }, jobs: [], queue: { paused: false, order: [] }, edits: [] };
    socket.onmessage({ data: JSON.stringify(hello) });
    await loaded;
    await new Promise((resolve) => originalSetTimeout(resolve, 10));

    // Change 1 starts a save; Change 2 happens before Save 1 finishes and must wait.
    useStore.setState({ frame: 2 });
    assert.equal(timers.length, 1);
    timers.pop()();
    assert.equal(calls.length, 1);
    assert.equal(calls[0].frame, 2);

    useStore.setState({ frame: 5 });
    assert.equal(timers.length, 1);
    timers.pop()();
    assert.equal(calls.length, 1, "second non-urgent save must wait for the first");

    resolvers.shift()({ ok: true });
    await new Promise((resolve) => originalSetTimeout(resolve, 10));
    assert.equal(calls.length, 2);
    assert.equal(calls[1].frame, 5);
    resolvers.shift()({ ok: true });
    await new Promise((resolve) => originalSetTimeout(resolve, 10));

    // Change while hidden must be flushed when tab returns.
    globalThis.document.hidden = true;
    useStore.setState({ frame: 7 });
    globalThis.document.hidden = false;
    for (const fn of docListeners.get("visibilitychange") ?? []) fn();
    assert.equal(calls.length, 3);
    assert.equal(calls[2].frame, 7);
    resolvers.shift()({ ok: true });
  } finally {
    globalThis.document.hidden = false;
    stop();
    globalThis.WebSocket = OriginalWebSocket;
    window.setTimeout = originalSetTimeout;
    Object.assign(api, prior);
  }
});

test("done job does not hijack viewing after navigating away from Studio", async () => {
  const OriginalWebSocket = globalThis.WebSocket;
  const priorResults = api.results;
  let socket;
  globalThis.WebSocket = class {
    constructor() { socket = this; }
    close() {}
  };
  let resolveResults;
  api.results = () => new Promise((resolve) => { resolveResults = resolve; });
  const runningJob = {
    id: "j1", state: "running", message: "Swapping", done: 5, total: 10, progress: 0.5,
    fps: 5, elapsed: 1, seconds_left: 1, targets: ["clip.mp4"], results: [], created: 1,
    items: [], batch: null, kind: "swap", can_resume: false, kept: 0, can_cancel: true,
    preview_frames: 0, partial_result: null, stages: null, stage: "swap", report: null,
  };
  useStore.setState({
    page: "studio", viewing: "existing.mp4", jobs: [runningJob],
    prefs: { ...useStore.getState().prefs, showResults: true, chime: false, notify: false },
    queue: { paused: false, order: [] }, toasts: [],
  });
  useStore.setState({ frame: 0 });
  const stop = useStore.getState().init();
  try {
    socket.onmessage({ data: JSON.stringify({ type: "job", job: { ...runningJob, state: "done", message: "Finished", done: 10, progress: 1, results: ["new.mp4"] } }) });
    useStore.setState({ page: "batch" });
    resolveResults([{ name: "new.mp4", size: 1, created: 2, kind: "video", draft: false }]);
    await Promise.resolve();
    await Promise.resolve();
    assert.equal(useStore.getState().viewing, "existing.mp4");
  } finally {
    stop();
    globalThis.WebSocket = OriginalWebSocket;
    api.results = priorResults;
  }
});

