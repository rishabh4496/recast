import type { TerminalKey } from "../api/types";

const ESC = "\u001b", RESET = `${ESC}[0m`;

/** What to write to the terminal for one picture: every line replaces the one before, so nothing flickers. */
export function paintFrame(frame: string, rows: number) {
  const lines = frame.replace(/(?:\r?\n)+$/, "").split(/\r?\n/).slice(0, Math.max(1, rows));
  // No cursor, no wrapping of long lines; then line by line from the top, and the rest of the screen is cleared.
  return `${ESC}[?25l${ESC}[?7l${ESC}[H${lines.map((line) => `${ESC}[2K${line}${RESET}`).join("\r\n")}${ESC}[J`;
}

const KEYS: readonly string[] = ["o", "p", "s", "r", "t", "d"];
/** The launcher key that was pressed, or null: shortcuts, typing and a key held down do not count. */
export function terminalKey(event: Pick<KeyboardEvent, "key" | "ctrlKey" | "metaKey" | "altKey" | "repeat">): TerminalKey | null {
  if (event.ctrlKey || event.metaKey || event.altKey || event.repeat) return null;
  const key = event.key.toLowerCase();
  return KEYS.includes(key) ? (key as TerminalKey) : null;
}

/** Cells a character takes, counted the way server/screen.py does, so the frames of the dashboard line up. */
const WIDE_SIGNS = new Set([
  0x231a, 0x231b, 0x25fd, 0x25fe, 0x2614, 0x2615, 0x267f, 0x2693, 0x26a1, 0x26aa, 0x26ab, 0x26bd, 0x26be, 0x26c4, 0x26c5, 0x26ce,
  0x26d4, 0x26ea, 0x26f2, 0x26f3, 0x26f5, 0x26fa, 0x26fd, 0x2705, 0x270a, 0x270b, 0x2728, 0x274c, 0x274e, 0x2753, 0x2754, 0x2755,
  0x2757, 0x2795, 0x2796, 0x2797, 0x27b0, 0x27bf, 0x2b1b, 0x2b1c, 0x2b50, 0x2b55,
]);
const WIDE: readonly (readonly [number, number])[] = [
  [0x1100, 0x115f], [0x23e9, 0x23f3], [0x23f8, 0x23fa], [0x2648, 0x2653], [0x2e80, 0x303e], [0x3041, 0x4dbf], [0x4e00, 0xa4cf],
  [0xa960, 0xa97f], [0xac00, 0xd7a3], [0xf900, 0xfaff], [0xfe30, 0xfe6f], [0xff00, 0xff60], [0xffe0, 0xffe6],
  [0x1f000, 0x1faff], [0x1fc00, 0x1fffd], [0x20000, 0x3fffd],
];
export function cellWidth(code: number): 0 | 1 | 2 {
  if (code < 0x300) return code >= 0x20 ? 1 : 0;
  if (/[\p{Mn}\p{Me}\p{Cf}]/u.test(String.fromCodePoint(code))) return 0;
  return WIDE_SIGNS.has(code) || WIDE.some(([low, high]) => code >= low && code <= high) ? 2 : 1;
}

/** A computed CSS colour, `rgb(1 2 3)` or `color(srgb 0.1 0.2 0.3)`, as the #rrggbb that xterm.js reads. */
export function hexColour(css: string): string | null {
  const numbers = (css.replace(/^color\(srgb/, "").match(/[\d.]+(?:e-?\d+)?/g) ?? []).slice(0, 3).map(Number);
  if (numbers.length < 3 || numbers.some(Number.isNaN)) return null;
  const scale = css.startsWith("color(srgb") ? 255 : 1;
  return `#${numbers.map((value) => Math.min(255, Math.round(value * scale)).toString(16).padStart(2, "0")).join("")}`;
}

// ── log lines ──────────────────────────────────────────────────────────────
export type Level = "error" | "warn" | "plain";

// eslint-disable-next-line no-control-regex
const CODES = /\u001b\[[0-9;?]*[ -/]*[@-~]|\u001b\][^\u0007\u001b]*(?:\u0007|\u001b\\)|\u001b[@-_]/g;
// eslint-disable-next-line no-control-regex
const CONTROLS = /[\u0000-\u0008\u000b-\u001f\u007f]/g;
/** A line as it ended up on the screen: no colour codes, and only the last state of a progress bar. */
export function cleanLine(text: string) {
  const plain = text.replace(CODES, "").replace(/[\r\n]+$/, "");
  return plain.slice(plain.lastIndexOf("\r") + 1).replace(CONTROLS, "");
}

const HARMLESS = /\b(?:no|0|zero|without(?: any)?) (?:errors?|failures?|problems?)\b|\berrors?\s*[:=]\s*(?:0|none|null)\b|\b0 failed\b/gi;
const ERROR = /\b(?:error|fatal|critical|traceback|failed|failure|panic(?:ked)?|exception|unhandled|access is denied)\b|out of memory/i;
const RAISED = /\w(?:Error|Exception)\b/; // ValueError, not terror
const WARN = /\bwarn(?:ing)?s?\b|\w+Warning\b|\bdeprecated\b/i;

/** Which lines are about a problem. Everything that belongs to a Python traceback counts as one. */
export function levels(lines: readonly string[]): Level[] {
  let inside = false;
  return lines.map((line) => {
    if (/^\s*Traceback \(most recent call last\)/.test(line)) { inside = true; return "error"; }
    if (inside) {
      if (/^\s/.test(line) || !line) return "error";
      inside = false;       // the line with the reason ends it
      return "error";
    }
    const text = line.replace(HARMLESS, "");
    return WARN.test(text) && !/\b(?:error|fatal|traceback)\b/i.test(text) ? "warn" : ERROR.test(text) || RAISED.test(text) ? "error" : "plain";
  });
}

/** Where `query` is in `text`, as pieces to show: [text, found]. */
export function pieces(text: string, query: string): [part: string, hit: boolean][] {
  if (!query) return [[text, false]];
  const low = text.toLowerCase(), wanted = query.toLowerCase(), found: [string, boolean][] = [];
  if (low.length !== text.length) return [[text, false]]; // a letter that changes its length: positions would be off
  let at = 0;
  for (let next = low.indexOf(wanted); next >= 0; next = low.indexOf(wanted, at)) {
    if (next > at) found.push([text.slice(at, next), false]);
    at = next + wanted.length;
    found.push([text.slice(next, at), true]);
  }
  if (at < text.length || !found.length) found.push([text.slice(at), false]);
  return found;
}
