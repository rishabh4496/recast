import assert from "node:assert/strict";
import test from "node:test";

import { SET_NAME_MAX, setNameFrom } from "../src/facesets/name.ts";
import { swapAuditFileUrl } from "../src/api/client.ts";

const lone = (text) => /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/.test(text);

test("a long name is cut to the server's limit, counted in characters", () => {
  assert.equal(setNameFrom("a".repeat(100)).length, SET_NAME_MAX);
  assert.equal(SET_NAME_MAX, 60);
});

test("an emoji on the cut is kept whole, never left as half a pair", () => {
  // The old `slice(0, 60)` cut the emoji after its high surrogate; the server then could not read the name.
  const name = setNameFrom("a".repeat(59) + "😀");
  assert.equal(name, "a".repeat(59) + "😀");
  assert.equal(lone(name), false);
});

test("sixty emoji are sixty characters and all stay", () => {
  const name = setNameFrom("😀".repeat(70));
  assert.equal(Array.from(name).length, SET_NAME_MAX);
  assert.equal(lone(name), false);
});

test("non-English names are kept as they are", () => {
  assert.equal(setNameFrom("日本語の顔"), "日本語の顔");
  assert.equal(setNameFrom("Ελληνικά"), "Ελληνικά");
});

test("a blank name falls back, and the text is trimmed", () => {
  assert.equal(setNameFrom("   "), "New face set");
  assert.equal(setNameFrom("", "Fallback"), "Fallback");
  assert.equal(setNameFrom("  Anna  "), "Anna");
});

test("a card named after a long file gives a name the server takes", () => {
  const name = setNameFrom(`${"Holiday video with a very long file name ".repeat(3)}· face 2`);
  assert.ok(name.length <= 60 && name.length > 0);
});

test("the audit file link points at the server's JSON file, for the phone and the computer", () => {
  assert.equal(swapAuditFileUrl("0123456789abcdef0123456789abcdef"), "/api/audits/0123456789abcdef0123456789abcdef/file");
});
