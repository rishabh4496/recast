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
const { api, ApiError } = await import("../src/api/client.ts");
const { validTargetMb } = await import("../src/convert/helpers.ts");

test("a problem check that cannot start reports failure and stores no scan", async () => {
  const prior = api.findProblems;
  api.findProblems = async () => { throw new ApiError("Engine is busy", 409); };
  try {
    const started = await useStore.getState().findProblems("clip partial.mp4");
    assert.equal(started, false);
    assert.equal(useStore.getState().problems["clip partial.mp4"], undefined);
  } finally {
    api.findProblems = prior;
  }
});

test("a problem check that starts stores its scan and reports success", async () => {
  const prior = api.findProblems;
  const scan = {
    result: "round4 clip.mp4", state: "running", message: "Checking", progress: 0, frames: 10, fps: 25,
    problems: [], options: null, can_redo: false, why_not: null, compared: false,
  };
  api.findProblems = async () => scan;
  try {
    assert.equal(await useStore.getState().findProblems("round4 clip.mp4"), true);
    assert.equal(useStore.getState().problems["round4 clip.mp4"], scan);
  } finally {
    api.findProblems = prior;
  }
});

test("a typed target size is used only when it is a real size from 1 to 50,000 MB", () => {
  assert.equal(validTargetMb(""), null);
  assert.equal(validTargetMb("   "), null);
  assert.equal(validTargetMb("0"), null);
  assert.equal(validTargetMb("-5"), null);
  assert.equal(validTargetMb("1e9"), null);
  assert.equal(validTargetMb("abc"), null);
  assert.equal(validTargetMb("200"), 200);
  assert.equal(validTargetMb("350.6"), 351);
  assert.equal(validTargetMb("50000"), 50000);
});
