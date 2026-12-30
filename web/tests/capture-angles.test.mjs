import assert from "node:assert/strict";
import test from "node:test";

import { ApiError, api, captureAnglesProgressText, captureFailureText, isAbortError } from "../src/api/client.ts";

const running = (overrides = {}) => ({
  id: "job-1", faceset_id: "set-1", state: "running", stage: "detect_faces", message: "Finding faces",
  scanned: 3, total: 24, progress: 0.125, elapsed: 12, seconds_left: 41, ...overrides,
});

/** Serves `replies` to the scan requests in order. A cancel request is answered without using a reply. */
async function withFetch(replies, run) {
  const originalFetch = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, init = {}) => {
    calls.push({ url: String(url), init });
    if (String(url).endsWith("/cancel")) return Response.json({ id: "cancel-reply", state: "cancelled" });
    return Response.json(replies.shift());
  };
  try {
    return await run(calls);
  } finally {
    globalThis.fetch = originalFetch;
  }
}

/** Timers fire at once, so the polling runs without waiting. */
async function withImmediateTimers(run) {
  const originalSetTimeout = globalThis.setTimeout;
  globalThis.setTimeout = (callback) => { queueMicrotask(callback); return 1; };
  try {
    return await run();
  } finally {
    globalThis.setTimeout = originalSetTimeout;
  }
}

const describeCall = ({ url, init }) => `${init.method ?? "GET"} ${url}`;

test("angle capture posts once, reports progress, polls until done, and returns the result", async () => {
  const originalFetch = globalThis.fetch;
  const originalSetTimeout = globalThis.setTimeout;
  const calls = [], delays = [], progress = [];
  const result = { scanned: 24, added: 3, views: ["front", "left", "right"], missing: ["up", "down"], timed_out: false };
  const replies = [
    running(),
    running({ scanned: 24, elapsed: 48, seconds_left: 0 }),
    { ...running({ state: "done", stage: "complete", message: "Angle capture complete", scanned: 24, elapsed: 49, seconds_left: 0 }), result },
  ];
  globalThis.fetch = async (url, init = {}) => {
    calls.push({ url: String(url), init });
    return Response.json(replies.shift());
  };
  globalThis.setTimeout = (callback, delay) => { delays.push(delay); queueMicrotask(callback); return 1; };
  try {
    const answer = await api.captureFacesetAngles("set /1", "target-2", "face-3", (job) => progress.push(job));
    assert.deepEqual(answer, result);
  } finally {
    globalThis.fetch = originalFetch;
    globalThis.setTimeout = originalSetTimeout;
  }

  assert.deepEqual(calls.map(describeCall), [
    "POST /api/facesets/set%20%2F1/capture-angles",
    "GET /api/facesets/set%20%2F1/capture-angles/job-1",
    "GET /api/facesets/set%20%2F1/capture-angles/job-1",
  ]);
  assert.deepEqual(JSON.parse(calls[0].init.body), {
    target_id: "target-2", face_id: "face-3", max_frames: 24,
  });
  assert.deepEqual(delays, [500, 500]);
  assert.deepEqual(progress.map((job) => job.scanned), [3, 24, 24]);
  assert.equal(captureAnglesProgressText(progress[0]), "Finding faces · 3 of 24 frames · 21 frames to go · 0:12 elapsed · about 0:41 left");
});

test("angle capture surfaces a terminal server error immediately, with the default 422", async () => {
  const progress = [];
  await withFetch([{
    id: "job-2", faceset_id: "set-1", state: "error", stage: "identify", message: "Could not identify the selected person",
    scanned: 6, total: 24, progress: 0.25, elapsed: 8, seconds_left: null, error: "Could not identify the selected person", error_status: null,
  }], async () => {
    await assert.rejects(
      api.captureFacesetAngles("set-1", "target-1", "face-1", (job) => progress.push(job)),
      (error) => error instanceof ApiError && error.status === 422 && /Could not identify the selected person/.test(error.message),
    );
  });
  assert.equal(progress.length, 1);
  assert.equal(captureAnglesProgressText(progress[0]), "Matching the person: Could not identify the selected person · 6 of 24 frames · 0:08 elapsed");
});

test("a failed scan keeps the server's 409 (engine busy) instead of turning it into 422", async () => {
  await withFetch([{
    id: "job-3", faceset_id: "set-1", state: "error", stage: "detect", message: "", scanned: 0, total: 24, progress: 0,
    elapsed: 0, seconds_left: null, error: "", error_status: 409,
  }], async () => {
    await assert.rejects(
      api.captureFacesetAngles("set-1", "target-1", "face-1"),
      (error) => error instanceof ApiError && error.status === 409 && captureFailureText(error).startsWith("The engine is busy"),
    );
  });
});

test("a 409 error keeps its own message when the server sends one", async () => {
  await withFetch([{
    id: "job-4", faceset_id: "set-1", state: "error", stage: "scan", message: "Busy", scanned: 0, total: 24, progress: 0,
    elapsed: 0, seconds_left: null, error: "The engine is running a swap.", error_status: 409,
  }], async () => {
    await assert.rejects(
      api.captureFacesetAngles("set-1", "target-1", "face-1"),
      (error) => error instanceof ApiError && error.status === 409 && error.message === "The engine is running a swap.",
    );
  });
});

test("aborting mid-poll stops polling at once and asks the server to cancel the scan", async () => {
  const originalSetTimeout = globalThis.setTimeout;
  const originalClearTimeout = globalThis.clearTimeout;
  const timers = new Map(), cleared = [];
  let nextTimer = 1;
  globalThis.setTimeout = (callback) => { const id = nextTimer++; timers.set(id, callback); return id; };
  globalThis.clearTimeout = (id) => { cleared.push(id); timers.delete(id); };
  const waitForTimer = async () => {
    for (let tries = 0; tries < 500 && timers.size === 0; tries++) await new Promise((resolve) => setImmediate(resolve));
  };
  const controller = new AbortController();
  try {
    await withFetch([running({ id: "job-5" }), running({ id: "job-5", scanned: 6 })], async (calls) => {
      const pending = api.captureFacesetAngles("set-5", "target-5", "face-5", undefined, controller.signal);

      // Wait out the first delay, which lets one poll run; then abort during the second delay.
      await waitForTimer();
      const [firstId, fireFirst] = timers.entries().next().value;
      timers.delete(firstId);
      fireFirst();
      await waitForTimer();
      assert.equal(timers.size, 1);
      const [secondId] = timers.keys();

      controller.abort();
      await assert.rejects(pending, (error) => isAbortError(error));
      assert.deepEqual(cleared, [secondId]);
      assert.equal(timers.size, 0);

      assert.deepEqual(calls.map(describeCall), [
        "POST /api/facesets/set-5/capture-angles",
        "GET /api/facesets/set-5/capture-angles/job-5",
        "POST /api/facesets/set-5/capture-angles/job-5/cancel",
      ]);
      assert.equal(calls[2].init.keepalive, true);
    });
  } finally {
    globalThis.setTimeout = originalSetTimeout;
    globalThis.clearTimeout = originalClearTimeout;
  }
});

test("a scan the server reports as cancelled throws a clean abort error", async () => {
  const progress = [];
  await withImmediateTimers(() => withFetch([
    running({ id: "job-6" }),
    running({ id: "job-6", state: "cancelled", stage: "scan", message: "", scanned: 9 }),
  ], async (calls) => {
    await assert.rejects(
      api.captureFacesetAngles("set-6", "target-6", "face-6", (job) => progress.push(job)),
      (error) => isAbortError(error) && error.message === "Face-angle capture was cancelled.",
    );
    // The page did not cancel, so no cancel request is sent.
    assert.equal(calls.length, 2);
  }));
  assert.equal(progress.length, 2);
});

test("polling gives up after the client cap, asks the server to stop, and throws 504", async () => {
  const originalNow = Date.now;
  let clock = 1_000_000;
  Date.now = () => clock;
  try {
    await withImmediateTimers(() => withFetch([running({ id: "job-7" }), running({ id: "job-7", scanned: 4 })], async (calls) => {
      await assert.rejects(
        api.captureFacesetAngles("set-7", "target-7", "face-7", (job) => {
          // The server answers, but the scan has run past the cap on the page's clock.
          if (job.scanned === 4) clock += 180_001;
        }),
        (error) => error instanceof ApiError && error.status === 504
          && error.message === "Face-angle capture took too long to respond.",
      );
      assert.deepEqual(calls.map(describeCall), [
        "POST /api/facesets/set-7/capture-angles",
        "GET /api/facesets/set-7/capture-angles/job-7",
        "POST /api/facesets/set-7/capture-angles/job-7/cancel",
      ]);
    }));
  } finally {
    Date.now = originalNow;
  }
});

test("cancelCaptureAngles posts to the encoded cancel path and returns the job", async () => {
  await withFetch([], async (calls) => {
    const job = await api.cancelCaptureAngles("set 1", "job/9");
    assert.equal(job.state, "cancelled");
    assert.equal(calls.length, 1);
    assert.equal(describeCall(calls[0]), "POST /api/facesets/set%201/capture-angles/job%2F9/cancel");
  });
});

test("isAbortError recognises only abort errors", () => {
  assert.equal(isAbortError(new DOMException("Face-angle capture was cancelled.", "AbortError")), true);
  assert.equal(isAbortError(new Error("network down")), false);
  assert.equal(isAbortError(new ApiError("Engine busy", 409)), false);
  assert.equal(isAbortError(undefined), false);
});

test("captureFailureText spells out a busy engine and passes other messages through", () => {
  assert.equal(captureFailureText(new ApiError("anything", 409)), "The engine is busy with a swap. Try again when it has finished.");
  assert.equal(captureFailureText(new ApiError("Face-angle capture failed.", 422)), "Face-angle capture failed.");
  assert.equal(captureFailureText(new Error("Choose a face set first.")), "Choose a face set first.");
});

test("progress text for the prepare stage has no time left", () => {
  const text = captureAnglesProgressText(running({
    stage: "prepare", message: "Opening the video", scanned: 0, total: 24, elapsed: 2, seconds_left: 30,
  }));
  assert.equal(text, "Preparing: Opening the video · 0:02 elapsed");
  assert.doesNotMatch(text, /left|ETA/);
});

test("progress text for the detect stage shows the frames still to go", () => {
  assert.equal(
    captureAnglesProgressText(running({
      stage: "detect", message: "Looking at each frame", scanned: 9, total: 24, elapsed: 14, seconds_left: 20,
    })),
    "Finding faces: Looking at each frame · 9 of 24 frames · 15 frames to go · 0:14 elapsed · about 0:20 left",
  );
});

test("progress text for the save stage has no time left", () => {
  const text = captureAnglesProgressText(running({
    stage: "save", message: "Saving the clearest views", scanned: 24, total: 24, elapsed: 49, seconds_left: 0,
  }));
  assert.equal(text, "Saving views: Saving the clearest views · 24 of 24 frames · 0:49 elapsed");
  assert.doesNotMatch(text, /left|ETA/);
});

test("progress text says the ETA is calculating while a stage is still running without one", () => {
  assert.equal(
    captureAnglesProgressText(running({ stage: "scan", message: "", scanned: 0, total: 24, elapsed: 1, seconds_left: null })),
    "Scanning frames · 0 of 24 frames · 24 frames to go · 0:01 elapsed · ETA calculating",
  );
});
