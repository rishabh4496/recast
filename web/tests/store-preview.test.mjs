import assert from "node:assert/strict";
import test from "node:test";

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

const { useStore } = await import("../src/store.ts");
const { api, ApiError, listen } = await import("../src/api/client.ts");
const { expressionArrowIndex } = await import("../src/controls/Expression.tsx");
const { handleModalKeyDown, trapTabWithin } = await import("../src/phone/modalFocus.ts");
const { validStrokePoints, validStrokeSize } = await import("../src/paint/strokes.ts");
const { finalizingStatus, formatSwapTimeLeft, isFinalizingJob, isJobStale, newestUnfinishedFailure } = await import("../src/jobs/job-status.ts");
const { backupFromEvent } = await import("../src/settings/backup-events.ts");

function job(overrides = {}) {
  return {
    id: "job", state: "running", message: "Swapping", done: 8, total: 10, progress: 0.8,
    fps: 4, elapsed: 3, seconds_left: 0.5, targets: [], results: [], created: 1,
    items: [], batch: null, kind: "swap", can_resume: false, kept: 0, can_cancel: true,
    preview_frames: 0, partial_result: null, stages: null, stage: "swap", report: null,
    ...overrides,
  };
}

test("finalizing jobs suppress frame-based ETA and preview state", () => {
  assert.equal(isFinalizingJob(job()), false);
  assert.equal(isFinalizingJob(job({ stage: "finalize", can_cancel: false })), true);
  assert.equal(isFinalizingJob(job({ done: 10, progress: 1 })), true);
  assert.equal(finalizingStatus(job({ message: "Verifying the result", stage: "finalize" })), "Verifying the result");
  assert.equal(finalizingStatus(job({ message: "Swapping", stage: "finalize" })), "Checking and saving the result");
});

test("time-left copy identifies its estimate as swap work", () => {
  assert.equal(formatSwapTimeLeft(null), "Working out the swap time");
  assert.equal(formatSwapTimeLeft(null, "Waiting to start"), "Waiting to start");
  assert.equal(formatSwapTimeLeft(5), "A few seconds of swap work left");
  assert.equal(formatSwapTimeLeft(62), "About 62 seconds of swap work left");
  assert.equal(formatSwapTimeLeft(600), "About 10 min of swap work left");
});

test("cancel action stays visible until the server responds", async () => {
  const priorCancel = api.cancelJob;
  const prior = useStore.getState();
  const active = job({ id: "pending-cancel-job" });
  let complete;
  api.cancelJob = () => new Promise((resolve) => { complete = resolve; });
  useStore.setState({ jobs: [active], cancelPending: {} });
  try {
    const pending = useStore.getState().cancelJob(active.id);
    assert.deepEqual(useStore.getState().cancelPending, { [active.id]: true });
    assert.equal(typeof complete, "function");
    complete(job({ id: active.id, state: "cancelled", message: "Stopped" }));
    await pending;
    assert.deepEqual(useStore.getState().cancelPending, {});
    assert.equal(useStore.getState().jobs[0].state, "cancelled");
  } finally {
    api.cancelJob = priorCancel;
    useStore.setState({ jobs: prior.jobs, cancelPending: prior.cancelPending });
  }
});

test("queue controls ignore a second pause or resume action while one is pending", async () => {
  const priorPause = api.pauseQueue;
  const prior = useStore.getState();
  let complete;
  let calls = 0;
  api.pauseQueue = () => {
    calls += 1;
    return new Promise((resolve) => { complete = resolve; });
  };
  useStore.setState({ queue: { paused: false, order: [] }, queueActionPending: null });
  try {
    const pending = useStore.getState().setPaused(true, true);
    assert.equal(useStore.getState().queueActionPending, "pause-now");
    await useStore.getState().setPaused(false);
    assert.equal(calls, 1);
    assert.equal(useStore.getState().queueActionPending, "pause-now");
    complete({ paused: true, order: [] });
    await pending;
    assert.deepEqual(useStore.getState().queue, { paused: true, order: [] });
    assert.equal(useStore.getState().queueActionPending, null);
  } finally {
    api.pauseQueue = priorPause;
    useStore.setState({ queue: prior.queue, queueActionPending: prior.queueActionPending });
  }
});

test("cancel and pause pending states clear after a timed out request", async () => {
  const priorCancel = api.cancelJob;
  const priorPause = api.pauseQueue;
  const prior = useStore.getState();
  api.cancelJob = async () => { throw new ApiError("Timed out", 0); };
  api.pauseQueue = async () => { throw new ApiError("Timed out", 0); };
  useStore.setState({ jobs: [job({ id: "timed-out-cancel" })], cancelPending: {}, queueActionPending: null, toasts: [] });
  try {
    await useStore.getState().cancelJob("timed-out-cancel");
    assert.deepEqual(useStore.getState().cancelPending, {});
    await useStore.getState().setPaused(true);
    assert.equal(useStore.getState().queueActionPending, null);
  } finally {
    api.cancelJob = priorCancel;
    api.pauseQueue = priorPause;
    useStore.setState({ jobs: prior.jobs, cancelPending: prior.cancelPending,
      queueActionPending: prior.queueActionPending, toasts: prior.toasts });
  }
});

test("a newer queued job does not hide the latest non-resumable failure", () => {
  const failed = job({ id: "failed", state: "error", message: "Could not save output", created: 1 });
  const newer = job({ id: "newer", state: "queued", created: 2 });
  assert.equal(newestUnfinishedFailure([failed, newer]), failed);
});

test("a running job becomes stale only after two minutes without an update", () => {
  assert.equal(isJobStale(100, 120_099), false);
  assert.equal(isJobStale(100, 120_100), true);
});

test("starting a swap is visible until the server accepts it", async () => {
  const priorStart = api.startJobs;
  const prior = useStore.getState();
  let complete;
  api.startJobs = () => new Promise((resolve) => { complete = resolve; });
  useStore.setState({
    starting: false, playing: false,
    sources: [{ id: "pending-start-face" }],
    targets: [{ id: "pending-start-target" }],
    shared: { options: { mode: "first" }, sourceId: "pending-start-face" },
    setups: {}, trims: { "pending-start-target": [0, 1] }, jobs: [],
  });
  try {
    const pending = useStore.getState().startBatch(["pending-start-target"]);
    assert.equal(useStore.getState().starting, true);
    assert.equal(typeof complete, "function");
    complete([]);
    assert.equal(await pending, true);
    assert.equal(useStore.getState().starting, false);
  } finally {
    api.startJobs = priorStart;
    useStore.setState({
      starting: prior.starting, playing: prior.playing,
      sources: prior.sources, targets: prior.targets, shared: prior.shared,
      setups: prior.setups, trims: prior.trims, jobs: prior.jobs,
    });
  }
});

test("timed out queue commands tell the user to check the queue before retrying", async () => {
  const originalFetch = globalThis.fetch;
  const requests = [];
  globalThis.fetch = async (url, init) => {
    requests.push({ url, signal: init?.signal });
    throw new DOMException("request timed out", "TimeoutError");
  };
  try {
    for (const command of [api.startJobs([]), api.pauseQueue(true), api.cancelJob("timeout-job")]) {
      await assert.rejects(command, /Check the queue before trying again/);
    }
    assert.deepEqual(requests.map((request) => request.url), ["/api/jobs/batch", "/api/queue", "/api/jobs/timeout-job/cancel"]);
    assert.equal(requests.every((request) => request.signal instanceof AbortSignal), true);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("a reconnect hello restores the current backup state", () => {
  const backup = { id: "backup", kind: "make", state: "making" };
  assert.equal(backupFromEvent({ type: "backup", backup }), backup);
  assert.equal(backupFromEvent({ type: "hello", engine: {}, jobs: [], queue: {}, edits: [], backup }), backup);
  assert.equal(backupFromEvent({ type: "hello", engine: {}, jobs: [], queue: {}, edits: [], backup: null }), null);
  assert.equal(backupFromEvent({ type: "hello", engine: {}, jobs: [], queue: {}, edits: [] }), undefined);
});

test("preview leaves missing swap timing unknown", async () => {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () => new Response(new Blob(["frame"]));
  try {
    const preview = await api.preview({}, "target", 0, new AbortController().signal);
    assert.equal(preview.seconds, undefined);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("HTTP 422 string detail is preserved while validation arrays use a readable fallback", async () => {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () => new Response(JSON.stringify({ detail: "Add a source face first" }), { status: 422 });
  try {
    await assert.rejects(api.status(), (error) => error instanceof ApiError && error.message === "Add a source face first");
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("HTTP 422 errors use a readable fallback instead of raw validation details", async () => {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () => new Response(JSON.stringify({ detail: [{ msg: "value_error: password=secret" }] }), { status: 422 });
  try {
    await assert.rejects(api.status(), (error) => error instanceof ApiError && error.message === "Please check your input and try again.");
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("HTTP 500 errors use a readable fallback instead of raw server details", async () => {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () => new Response(JSON.stringify({ detail: "RuntimeError: secret path" }), { status: 500 });
  try {
    await assert.rejects(api.status(), (error) => error instanceof ApiError && error.message === "Recast hit a problem while handling that request. Try again.");
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("event listener ignores malformed JSON and stops reconnecting after authorization closes", () => {
  const OriginalWebSocket = globalThis.WebSocket;
  const originalSetTimeout = window.setTimeout;
  let socket;
  let scheduled = 0;
  let unauthorized = 0;
  const connections = [];
  globalThis.WebSocket = class {
    constructor() { socket = this; }
    close() { this.onclose?.({ code: 1000 }); }
  };
  window.setTimeout = () => { scheduled += 1; return 1; };
  try {
    const stop = listen(() => assert.fail("malformed data must not emit an event"), (connected) => connections.push(connected), () => { unauthorized += 1; });
    assert.doesNotThrow(() => socket.onmessage({ data: "{" }));
    socket.onclose({ code: 1008 });
    assert.equal(unauthorized, 1);
    assert.deepEqual(connections, [false]);
    assert.equal(scheduled, 0);
    stop();
  } finally {
    globalThis.WebSocket = OriginalWebSocket;
    window.setTimeout = originalSetTimeout;
  }
});

test("expression arrow navigation stays within a partial final row", () => {
  const length = 11;
  assert.equal(expressionArrowIndex(9, "ArrowDown", length, 5), 10);
  assert.equal(expressionArrowIndex(10, "ArrowUp", length, 5), 5);
  assert.equal(expressionArrowIndex(10, "ArrowLeft", length, 5), 10);
  assert.equal(expressionArrowIndex(10, "ArrowRight", length, 5), 10);
  for (let index = 0; index < length; index += 1) {
    for (const key of ["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"]) {
      const next = expressionArrowIndex(index, key, length, 5);
      assert.ok(next >= 0 && next < length, `${key} from item ${index} must stay in the choices`);
    }
  }
});

test("persisted paint points must be finite two-coordinate points", () => {
  assert.equal(validStrokePoints([[0.1, 0.2], [-1, 4]]), true);
  for (const points of [[1], [null], [[0.1]], [[0.1, 0.2, 0.3]], [[0, Number.NaN]], [[0, Infinity]],
    [[4.01, 0]], [[0, -4.01]]]) {
    assert.equal(validStrokePoints(points), false);
  }
  assert.equal(validStrokeSize(0.01), true);
  assert.equal(validStrokeSize(0.5), true);
  for (const size of [0, -0.1, 0.501, 2, 1e100, Number.NaN, Infinity, "0.1"]) {
    assert.equal(validStrokeSize(size), false);
  }
});

test("dialog Tab navigation wraps at both ends and contains a dialog with no controls", () => {
  const first = { tabIndex: 0, focus() {}, hasAttribute: () => false, getAttribute: () => null };
  const last = { tabIndex: 0, focus() {}, hasAttribute: () => false, getAttribute: () => null };
  let selector;
  const dialog = {
    ownerDocument: { activeElement: first },
    querySelectorAll: (value) => { selector = value; return [first, last]; },
    contains: (item) => item === first || item === last,
    focus() {},
  };
  let prevented = false;
  trapTabWithin({ key: "Tab", shiftKey: true, preventDefault: () => { prevented = true; } }, dialog);
  assert.match(selector, /video\[controls\]/);
  assert.equal(prevented, true);
  assert.equal(dialog.ownerDocument.activeElement, first);
  let focused;
  last.focus = () => { focused = last; dialog.ownerDocument.activeElement = last; };
  trapTabWithin({ key: "Tab", shiftKey: true, preventDefault: () => {} }, dialog);
  assert.equal(focused, last);
  let focusedFirst;
  first.focus = () => { focusedFirst = first; dialog.ownerDocument.activeElement = first; };
  trapTabWithin({ key: "Tab", shiftKey: false, preventDefault: () => {} }, dialog);
  assert.equal(focusedFirst, first);
  dialog.querySelectorAll = () => [];
  let emptyPrevented = false;
  trapTabWithin({ key: "Tab", shiftKey: false, preventDefault: () => { emptyPrevented = true; } }, dialog);
  assert.equal(emptyPrevented, true);
});

test("Escape closes the topmost sheet and does not reach the result viewer", () => {
  const dialog = { querySelectorAll: () => [], focus() {}, contains: () => false };
  let closed = false, stopped = false, prevented = false;
  handleModalKeyDown({ key: "Escape", shiftKey: false,
    preventDefault: () => { prevented = true; }, stopPropagation: () => { stopped = true; } },
  dialog, () => { closed = true; });
  assert.equal(closed, true);
  assert.equal(stopped, true);
  assert.equal(prevented, true);
});

test("a cancelled preview clears loading without becoming a persistent error", async () => {
  const originalPreview = api.preview;
  useStore.setState({
    engine: { state: "ready", message: "Ready", provider: "test" },
    shared: { options: { mode: "all" }, sourceId: "source" },
    sources: [{ id: "source" }],
    targets: [{ id: "target", name: "clip.mp4", kind: "video", width: 64, height: 48, frames: 2, fps: 30, duration: 2 / 30 }],
    targetId: "target", frame: 0, jobs: [], livePreview: true, scrubbing: false,
    preview: { url: null, key: null, loading: false, error: null, seconds: null, timings: null },
  });
  api.preview = async () => { throw new ApiError("Preview cancelled", 499); };
  try {
    await useStore.getState().refreshPreview();
    assert.equal(useStore.getState().preview.loading, false);
    assert.equal(useStore.getState().preview.error, null);
  } finally {
    api.preview = originalPreview;
  }
});

test("scrubbing aborts an active preview and keeps new requests paused until it ends", async () => {
  const originalPreview = api.preview;
  let signal;
  let starts = 0;
  useStore.setState({
    engine: { state: "ready", message: "Ready", provider: "test" },
    shared: { options: { mode: "all" }, sourceId: "source" }, sources: [{ id: "source" }],
    targets: [{ id: "target", name: "clip.mp4", kind: "video", width: 64, height: 48, frames: 2, fps: 30, duration: 2 / 30 }],
    targetId: "target", frame: 0, jobs: [], livePreview: true, scrubbing: false,
    preview: { url: null, key: null, loading: false, error: null, seconds: null, timings: null },
  });
  api.preview = (_selection, _id, _frame, requestSignal) => {
    starts += 1;
    signal = requestSignal;
    return new Promise((_resolve, reject) => requestSignal.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")), { once: true }));
  };
  try {
    const pending = useStore.getState().refreshPreview();
    useStore.getState().setScrubbing(true);
    await pending;
    await useStore.getState().refreshPreview();
    assert.equal(signal.aborted, true);
    assert.equal(starts, 1);
    assert.equal(useStore.getState().preview.loading, false);
  } finally {
    api.preview = originalPreview;
    useStore.getState().setLivePreview(false);
    useStore.getState().setScrubbing(false);
  }
});

test("face detection merges current assignments and does not change another target's options", async () => {
  const originalFindFaces = api.findFaces;
  let finish;
  useStore.setState({
    targets: [
      { id: "first", name: "first.png", kind: "image", width: 64, height: 48, frames: 1, fps: 1, duration: 0 },
      { id: "second", name: "second.png", kind: "image", width: 64, height: 48, frames: 1, fps: 1, duration: 0 },
    ],
    targetId: "first", frame: 3, findingFaces: false,
    shared: { options: { mode: "all" }, sourceId: null }, setups: {},
    people: { first: [{ id: "kept", person: "A", box: [0, 0, 1, 1], score: 1, thumb: "", to_face: [0, 0, 0, 0, 0, 0] }] },
    assignments: {}, peopleFrame: {}, toasts: [],
  });
  api.findFaces = () => new Promise((resolve) => { finish = resolve; });
  try {
    const pending = useStore.getState().findFaces();
    useStore.setState({ targetId: "second", assignments: { kept: "source" } });
    finish([{ id: "found", person: "B", box: [0, 0, 1, 1], score: 1, thumb: "", to_face: [0, 0, 0, 0, 0, 0] }]);
    await pending;
    assert.deepEqual(useStore.getState().people.first.map((face) => face.id), ["kept", "found"]);
    assert.equal(useStore.getState().peopleFrame.first, 3);
    assert.equal(useStore.getState().shared.options.mode, "all");
    assert.equal(useStore.getState().toasts.length, 0);
  } finally {
    api.findFaces = originalFindFaces;
  }
});

test("backup settings render when browser storage is denied", async () => {
  const originalStorage = globalThis.localStorage;
  const { createElement } = await import("react");
  const { renderToStaticMarkup } = await import("react-dom/server");
  const { BackupSection } = await import("../src/settings/BackupSection.tsx");
  globalThis.localStorage = {
    getItem() { throw new DOMException("Denied", "SecurityError"); },
    setItem() { throw new DOMException("Denied", "SecurityError"); },
  };
  try {
    assert.doesNotThrow(() => renderToStaticMarkup(createElement(BackupSection)));
  } finally {
    globalThis.localStorage = originalStorage;
  }
});

test("starting video playback aborts a running frame preview", async () => {
  useStore.setState({
    engine: { state: "ready", message: "Ready", provider: "test" },
    shared: { options: { mode: "all" }, sourceId: "source" },
    sources: [{ id: "source" }],
    targets: [{ id: "target", name: "clip.mp4", kind: "video", width: 64, height: 48, frames: 2, fps: 30, duration: 2 / 30 }],
    targetId: "target",
    frame: 0,
    jobs: [],
    livePreview: true,
    playing: false,
    preview: { url: null, key: null, loading: false, error: null, seconds: null, timings: null },
  });

  const originalFetch = globalThis.fetch;
  let signal;
  globalThis.fetch = (_url, init) => new Promise((_resolve, reject) => {
    signal = init.signal;
    signal.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")), { once: true });
  });

  try {
    const request = useStore.getState().refreshPreview();
    assert.ok(signal, "refresh should start an API request");
    assert.equal(signal.aborted, false);

    useStore.getState().setPlaying(true);

    assert.equal(signal.aborted, true, "playback must stop the in-flight preview immediately");
    await request;
    assert.equal(useStore.getState().preview.loading, false);
  } finally {
    globalThis.fetch = originalFetch;
    useStore.getState().setLivePreview(false);
  }
});
