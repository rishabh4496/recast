/// <reference types="node" />
import assert from "node:assert/strict";
import test from "node:test";
import { isStandaloneMode, runtimeCopy } from "./standalone-copy";

test("isStandaloneMode defaults to false when engine flag and userAgent marker are absent", () => {
  assert.equal(isStandaloneMode(undefined, ""), false);
  assert.equal(isStandaloneMode(null, ""), false);
  assert.equal(isStandaloneMode({}, "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"), false);
  assert.equal(isStandaloneMode({ standalone: false }, "Mozilla/5.0 Chrome/130.0.0.0"), false);
  assert.equal(isStandaloneMode(null), false);
});

test("isStandaloneMode returns true when engine.standalone is true or userAgent contains RecastDesktop", () => {
  assert.equal(isStandaloneMode({ standalone: true }, ""), true);
  assert.equal(isStandaloneMode({ standalone: true }, "Mozilla/5.0 Chrome/130.0.0.0"), true);
  assert.equal(isStandaloneMode({ standalone: false }, "Mozilla/5.0 RecastDesktop/0.4.4"), true);
  assert.equal(isStandaloneMode(null, "RecastDesktop"), true);
  assert.equal(isStandaloneMode(undefined, "Mozilla/5.0 (Windows NT 10.0) RecastDesktop/0.4.4"), true);
});

test("runtimeCopy(false) preserves exact legacy Pinokio alert strings", () => {
  const copy = runtimeCopy(false);
  assert.equal(
    copy.unauthorized,
    "This browser address is not authorized by Recast. Open Recast through Pinokio on this computer.",
  );
  assert.equal(
    copy.connectionLost,
    "Connection to Recast was lost. This is the last reported progress; the job may still be running in Pinokio.",
  );
  assert.equal(
    copy.jobStale,
    "No job update has arrived for two minutes. Model loading or finalization can take longer; check Pinokio before stopping it.",
  );
  assert.equal(
    copy.phoneAccessUnavailable,
    "Stop Recast in Pinokio and click Update. If Pinokio then shows Install Python 3.12, click it to rebuild Recast before starting again.",
  );
});

test("runtimeCopy(true) returns standalone desktop strings without mentioning Pinokio", () => {
  const copy = runtimeCopy(true);
  assert.equal(
    copy.unauthorized,
    "This browser address is not authorized by Recast. Open Recast from the Recast desktop app on this computer.",
  );
  assert.equal(
    copy.connectionLost,
    "Connection to Recast was lost. This is the last reported progress; the job may still be running in the background.",
  );
  assert.equal(
    copy.jobStale,
    "No job update has arrived for two minutes. Model loading or finalization can take longer; check the Recast window before stopping it.",
  );
  assert.equal(
    copy.phoneAccessUnavailable,
    "Restart the Recast desktop app, or install the latest standalone release if phone access remains unavailable.",
  );
  for (const text of Object.values(copy)) {
    assert.doesNotMatch(text, /pinokio/i);
  }
});
