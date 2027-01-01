import assert from "node:assert/strict";
import test from "node:test";
import { launcherMenu } from "../src/terminal/actions.ts";
import { describe as describeStatus, followOutage } from "../src/terminal/status.ts";
import { retryDelay, TerminalStream } from "../src/terminal/stream.ts";
import { cellWidth, cleanLine, hexColour, levels, paintFrame, pieces, terminalKey } from "../src/terminal/text.ts";

/** A stream with a clock and a server made by hand. */
function setup({ answer = 0 } = {}) {
  const sources = [], timers = new Map(), said = [], frames = [], lines = [];
  let id = 0;
  const world = {
    sources, said, frames, lines, answer,
    get last() { return sources.at(-1); },
    waits: () => [...timers.values()].map((timer) => timer.ms),
    /** Run what waits, as if the time had passed. */
    pass() { const due = [...timers.values()]; timers.clear(); for (const timer of due) timer.run(); },
    settle: () => new Promise((resolve) => setImmediate(resolve)),
  };
  world.stream = new TerminalStream({
    status: (status) => said.push(status),
    frame: (frame) => frames.push(frame),
    lines: (added, fresh) => lines.push([added.map((line) => line.text), fresh]),
  }, {
    open(cols, rows) {
      const listeners = {};
      const source = {
        size: [cols, rows], closed: false,
        addEventListener: (type, listener) => { listeners[type] = listener; },
        close() { source.closed = true; },
        send: (type, data) => listeners[type]?.({ data: typeof data === "string" ? data : JSON.stringify(data) }),
        fail: () => listeners.error?.({}),
      };
      sources.push(source);
      return source;
    },
    probe: async () => world.answer,
    later: (run, ms) => { timers.set(++id, { run, ms }); return id; },
    cancel: (timer) => timers.delete(timer),
  });
  return world;
}
const frame = { frame: "hello", cols: 90, rows: 20 };
const log = (...texts) => ({ lines: texts.map((text) => ({ t: 1, stream: "out", text })) });

test("the stream opens once, with the measured size", () => {
  const world = setup();
  world.stream.start();
  world.stream.resize(120, 40);
  world.stream.resize(90, 20);
  world.pass();
  assert.equal(world.sources.length, 1);
  assert.deepEqual(world.last.size, [90, 20]);
  world.last.send("frame", frame);
  assert.deepEqual(world.frames, [frame]);
  assert.deepEqual(world.said, ["connecting", "live"]);
});

test("the stream reconnects after a restart and replaces the lines instead of doubling them", async () => {
  const world = setup();
  world.stream.start();
  world.pass();
  world.last.send("log", log("one"));
  world.last.send("log", log("two"));
  world.last.fail();
  assert.equal(world.last.closed, true);
  await world.settle();
  assert.equal(world.said.at(-1), "reconnecting");
  world.pass();
  assert.equal(world.sources.length, 2);
  assert.equal(world.said.at(-1), "reconnecting", "still away until something arrives");
  world.last.send("log", log("one", "two", "three"));
  assert.equal(world.said.at(-1), "live");
  assert.deepEqual(world.lines, [[["one"], true], [["two"], false], [["one", "two", "three"], true]]);
});

test("the waits between tries grow and stop growing; asking by hand does not wait", async () => {
  const world = setup(), waits = [];
  world.stream.start();
  world.pass();
  for (let i = 0; i < 4; i++) {
    world.last.fail();
    await world.settle();
    waits.push(...world.waits());
    world.pass();
  }
  assert.deepEqual(waits, [1, 2, 3, 4].map(retryDelay));
  assert.ok(waits.every((wait, index) => !index || wait > waits[index - 1]));
  assert.equal(retryDelay(50), 8000);
  world.last.fail();
  await world.settle();
  const before = world.sources.length;
  world.stream.retry();
  assert.equal(world.sources.length, before + 1);
  assert.deepEqual(world.waits(), []);
});

test("a server without a terminal, or one that refuses, is not asked again and again", async () => {
  for (const [answer, status] of [[404, "missing"], [403, "refused"]]) {
    const world = setup({ answer });
    world.stream.start();
    world.pass();
    world.last.fail();
    await world.settle();
    assert.equal(world.said.at(-1), status);
    assert.deepEqual(world.waits(), []);
    world.stream.retry(); // the server was updated and is back
    world.last.send("frame", frame);
    assert.equal(world.said.at(-1), "live");
  }
});

test("nothing of a closed connection counts, and nobody looking means no connection", async () => {
  const world = setup();
  world.stream.start();
  world.pass();
  const old = world.last;
  old.fail();
  world.stream.stop();
  await world.settle();
  old.send("frame", frame);
  assert.deepEqual(world.frames, []);
  assert.deepEqual(world.waits(), []);
  assert.equal(world.said.at(-1), "idle");
});

test("a hidden page closes the connection and opens it again", () => {
  const world = setup();
  world.stream.start();
  world.pass();
  world.stream.pause(true);
  assert.equal(world.last.closed, true);
  world.stream.resize(50, 10);
  assert.deepEqual(world.waits(), []);
  world.stream.pause(false);
  assert.deepEqual(world.last.size, [50, 10]);
});

test("broken data from the server is ignored", () => {
  const world = setup();
  world.stream.start();
  world.pass();
  world.last.send("frame", "{");
  world.last.send("frame", "null");
  world.last.send("frame", { frame: 4 });
  world.last.send("log", { lines: [null, { text: 3 }, { t: 1, stream: "out", text: "ok" }] });
  assert.deepEqual(world.frames, []);
  assert.deepEqual(world.lines, [[["ok"], true]]);
});

test("a picture is painted line by line and never taller than the terminal", () => {
  const painted = paintFrame("one\r\ntwo\r\nthree\r\n", 2);
  assert.ok(painted.includes("\u001b[H\u001b[2Kone\u001b[0m\r\n\u001b[2Ktwo\u001b[0m\u001b[J"));
  assert.ok(!painted.includes("three"));
  assert.ok(!painted.endsWith("\n"), "a last line break would scroll the picture away");
});

test("only the six launcher keys count, and holding one does not press it twice", () => {
  const key = (name, rest = {}) => terminalKey({ key: name, ctrlKey: false, metaKey: false, altKey: false, repeat: false, ...rest });
  assert.deepEqual(["o", "P", "s", "R", "t", "D"].map((name) => key(name)), ["o", "p", "s", "r", "t", "d"]);
  assert.equal(key("s", { repeat: true }), null);
  assert.equal(key("s", { ctrlKey: true }), null);
  assert.equal(key("x"), null);
  assert.equal(key("Tab"), null);
});

test("characters are as wide as the server counts them", () => {
  const width = (sign) => cellWidth(sign.codePointAt(0));
  assert.deepEqual(["a", "é", "█", "─", "✓", "▸"].map(width), [1, 1, 1, 1, 1, 1]);
  assert.deepEqual(["⚡", "🎭", "漢", "한"].map(width), [2, 2, 2, 2]);
  assert.deepEqual(["\u0301", "\ufe0f", "\u200d"].map(width), [0, 0, 0]);
});

test("computed colours become what xterm.js reads", () => {
  assert.equal(hexColour("rgb(1, 2, 255)"), "#0102ff");
  assert.equal(hexColour("color(srgb 0 0.5 1)"), "#0080ff");
  assert.equal(hexColour("color(srgb 1e-7 0 0)"), "#000000");
  assert.equal(hexColour("transparent"), null);
});

test("log lines lose their colour codes and old progress", () => {
  assert.equal(cleanLine("\u001b[31mred\u001b[0m text\r\n"), "red text");
  assert.equal(cleanLine("10%\r50%\r100%"), "100%");
  assert.equal(cleanLine("\u001b]0;title\u0007hi\tthere"), "hi\tthere");
});

test("problems are found, harmless words are not, and a traceback counts as a whole", () => {
  assert.deepEqual(levels([
    "INFO: started", "Traceback (most recent call last):", '  File "a.py", line 3', "    go()", "ValueError: bad", "INFO: goes on",
    "UserWarning: old call", "0 errors, 0 failed", "errors: 0", "CUDA out of memory", "Download failed", "terror and mirrors",
  ]), ["plain", "error", "error", "error", "error", "plain", "warn", "plain", "plain", "error", "error", "plain"]);
});

test("search marks every hit whatever the case", () => {
  assert.deepEqual(pieces("Error and error", "ERROR"), [["Error", true], [" and ", false], ["error", true]]);
  assert.deepEqual(pieces("abc", ""), [["abc", false]]);
  assert.deepEqual(pieces("a.c", "."), [["a", false], [".", true], ["c", false]]);
});

const calm = {
  connected: true, everConnected: true, outage: null, working: null, engine: { state: "ready", message: "", provider: "CUDA" }, job: null,
  waiting: 0, paused: false, models: null, update: null, edits: [], converts: [],
};
const job = { items: [{ name: "a.mp4" }, { name: "b.mp4" }], targets: ["a.mp4"], total: 100, done: 40, progress: 0.4, fps: 28.44, seconds_left: 62, stages: [] };
const download = (state, done, total, speed) => ({ download: { state, done, total, speed } });

test("the status line says the most important thing", () => {
  assert.deepEqual(describeStatus(calm), { tone: "ok", text: "Ready", progress: null, speed: "" });
  const swap = describeStatus({ ...calm, job });
  assert.equal(swap.text, "Swapping: a.mp4 and 1 more · 1 min 2 s left");
  assert.equal(swap.progress, 0.4);
  assert.equal(swap.speed, "28.4 fps");
  assert.equal(describeStatus({ ...calm, job, connected: false }).text, "Recast is not answering. Reconnecting…");
  assert.equal(describeStatus({ ...calm, connected: false, everConnected: false }).text, "Connecting to Recast…");
  assert.equal(describeStatus({ ...calm, waiting: 2, paused: true }).text, "Paused · 2 swaps wait");
  assert.equal(describeStatus({ ...calm, engine: { state: "error", message: "No graphics card", provider: null } }).tone, "bad");
});

test("downloads are added up", () => {
  const MB = 2 ** 20;
  const models = { models: [download("downloading", 10 * MB, 100 * MB, 3 * MB), download("downloading", 40 * MB, 100 * MB, 2 * MB), download("waiting", 0, 0, 0), { download: null }] };
  const line = describeStatus({ ...calm, models });
  assert.equal(line.text, "Downloading 3 models · 50.0 MB of 200 MB");
  assert.equal(line.progress, 0.25);
  assert.equal(line.speed, "5.0 MB/s");
  assert.equal(describeStatus({ ...calm, models: { models: [download("waiting", 0, 0, 0)] } }).progress, "busy");
});

test("a restart is followed until the server is back", () => {
  const asked = { kind: "restart", since: 0, down: false, late: false };
  assert.deepEqual(followOutage(asked, true, 1000), { outage: asked, done: null });
  const down = followOutage(asked, false, 3000).outage;
  assert.equal(down.down, true);
  assert.equal(describeStatus({ ...calm, connected: false, outage: down }).text, "Restarting Recast…");
  assert.deepEqual(followOutage(down, true, 9000), { outage: null, done: "back" });
  assert.equal(followOutage(down, false, 9000).outage, down, "the same object, so nothing is drawn anew");
  const late = followOutage(down, false, 130_000).outage;
  assert.equal(describeStatus({ ...calm, connected: false, outage: late }).tone, "bad");
  assert.deepEqual(followOutage(late, true, 140_000), { outage: null, done: "back" });
  assert.deepEqual(followOutage(asked, true, 21_000), { outage: null, done: "ignored" });
});

test("the launcher menu only offers what works here, and asks before it stops anything", () => {
  const ids = ["open_browser", "open_results", "open_data", "restart", "repair", "reset"];
  const launcher = (standalone) => ({ standalone, actions: ids.map((id) => ({ id, label: id, enabled: true, confirm: null })) });
  const on = (menu) => menu.filter((item) => item.enabled).map((item) => item.id).sort();
  assert.deepEqual(on(launcherMenu(launcher(true), true, false)), [...ids].sort());
  assert.deepEqual(on(launcherMenu(launcher(false), true, false)), ["open_browser", "open_data", "open_results", "repair"]);
  assert.deepEqual(on(launcherMenu(launcher(true), false, false)), []);
  assert.deepEqual(on(launcherMenu(null, true, false)), []);
  assert.deepEqual(on(launcherMenu(launcher(true), true, true)), ["open_browser", "open_data", "open_results"], "the server refuses the others while it works");
  const asks = launcherMenu(launcher(true), true, false).filter((item) => item.confirm).map((item) => item.id).sort();
  assert.deepEqual(asks, ["repair", "reset", "restart"]);
});
