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
