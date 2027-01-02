import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

import { cleanNoteText, firstNoteLine } from "../src/updates/helpers.ts";

const root = new URL("../src/", import.meta.url);
const source = (path) => readFile(new URL(path, root), "utf8");

test("release note cleaner strips markdown headings and formatting consistently", () => {
  const notes = "## Highlight line\n- **Bold** item with `code`\n\nThird *emphasis* line";
  assert.equal(cleanNoteText(notes), "Highlight line\nBold item with code\nThird emphasis line");
  assert.equal(firstNoteLine(notes), "Highlight line");
});

test("Convert checks HEAD ok status, validates target size, and avoids duplicate Stopped", async () => {
  const tsx = await source("convert/Convert.tsx");
  const css = await source("convert/convert.css");
  assert.match(tsx, /if \(!response\.ok\)/);
  assert.match(tsx, /validTargetMb\(targetMb\) === null/);
  assert.match(tsx, /disabled=\{!selected \|\| targetSizeInvalid \|\| submitting\}/);
  assert.match(tsx, /moveInGroup\(event, "\[role=tab\]"\)/);
  assert.match(tsx, /moveInGroup\(event, "\[role=radio\]"\)/);
  assert.match(tsx, /detail !== stage/);
  assert.match(css, /\.cvt-estimate-ratio\.is-larger\s*\{\s*color:\s*var\(--ink-2\)/);
});

test("Batch long filenames truncate inside flex containers and toasts wrap", async () => {
  const batchCss = await source("batch/batch.css");
  const appCss = await source("app.css");
  assert.match(batchCss, /\.bat-clip-title\s*\{[^}]*min-width:\s*0;/);
  assert.match(batchCss, /\.bat-job-title\s*\{[^}]*min-width:\s*0;/);
  assert.match(appCss, /\.toast\s*\{[^}]*overflow-wrap:\s*anywhere;/);
  assert.match(appCss, /@media \(max-width: 1000px\)[\s\S]*\.studio\s*\{[^}]*flex:\s*none;\s*min-height:\s*auto;/);
});

test("ProjectMenu preserves rename draft, captures Escape, and traps Tab in dialog", async () => {
  const tsx = await source("projects/ProjectMenu.tsx");
  assert.match(tsx, /if \(!renameName\) setRenameName\(name\)/);
  assert.match(tsx, /event\.stopPropagation\(\);/);
  assert.match(tsx, /addEventListener\("keydown", onKeyDown, true\)/);
  assert.match(tsx, /event\.key === "Tab" && dialog\.current/);
});

test("Editor preserves locked aspect ratio, ProblemFinder sticks redo footer, Settings updates aria-orientation", async () => {
  const tools = await source("editor/Tools.tsx");
  const pf = await source("problems/ProblemFinder.tsx");
  const pfCss = await source("problems/problems.css");
  const about = await source("settings/AboutSection.tsx");
  const backup = await source("settings/BackupSection.tsx");
  const settings = await source("settings/Settings.tsx");
  assert.match(tools, /lockedRatio = useRef<number \| null>\(null\)/);
  assert.doesNotMatch(pf, /onClick=\{\(\) => void find\(result\.name\)\}/);
  assert.match(pfCss, /\.problem-redo\s*\{[^}]*position:\s*sticky;\s*bottom:\s*0;/);
  assert.match(about, /cleanNoteText\(updates\.update\.notes\)/);
  assert.match(backup, /onClick=\{\(\) => void loadSummary\(\)\}>Try again</);
  assert.match(settings, /aria-orientation=\{horizontal \? "horizontal" : "vertical"\}/);
});
