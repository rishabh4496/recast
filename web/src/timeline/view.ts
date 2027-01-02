/** Pure coordinate, zoom, formatting and tick math for the timeline. */

export type TimelineView = {
  frames: number; // total frames (>= 1)
  fps: number; // frames per second (> 0; use 30 if unknown)
  width: number; // viewport width in CSS px (>= 1)
  start: number; // continuous frame at x = 0, in [0, max(0, frames - span)]
  span: number; // continuous frames across `width`, in [minSpan, frames]
};

export type TimelineTick = {
  frame: number;
  x: number;
  major: boolean;
  label: string | null;
};

export type FilmstripSlot = {
  slot: number; // stable index on the quantized tile grid
  frame: number; // representative integer frame in [0, frames - 1]
  x: number; // left edge in viewport px (may be slightly outside [0, width])
  width: number; // rendered width in px
};

export type FilmstripLayout = {
  framesPerTile: number;
  slots: FilmstripSlot[];
};

const MAX_PX_PER_FRAME = 64;
const DEFAULT_FPS = 30;

export const clamp = (value: number, low: number, high: number) =>
  Math.min(high, Math.max(low, value));

export const safeFps = (fps: number) => (Number.isFinite(fps) && fps > 0 ? fps : DEFAULT_FPS);

export const safeFrames = (frames: number) => Math.max(1, Math.round(frames || 1));

export const safeWidth = (width: number) => Math.max(1, width || 1);

/** Smallest visible span (most zoomed in): never zoom past 64 px per frame. */
export function minSpanFor(frames: number, width: number): number {
  const n = safeFrames(frames);
  const w = safeWidth(width);
  return Math.min(n, Math.max(1, w / MAX_PX_PER_FRAME));
}

export function maxZoomFor(frames: number, width: number): number {
  const n = safeFrames(frames);
  return n / minSpanFor(n, width);
}

export function makeFullView(frames: number, fps: number, width: number): TimelineView {
  const n = safeFrames(frames);
  return { frames: n, fps: safeFps(fps), width: safeWidth(width), start: 0, span: n };
}

export function clampView(view: TimelineView): TimelineView {
  const frames = safeFrames(view.frames);
  const fps = safeFps(view.fps);
  const width = safeWidth(view.width);
  const minSpan = minSpanFor(frames, width);
  const span = clamp(Number.isFinite(view.span) ? view.span : frames, minSpan, frames);
  const maxStart = Math.max(0, frames - span);
  const start = clamp(Number.isFinite(view.start) ? view.start : 0, 0, maxStart);
  return { frames, fps, width, start, span };
}

export function pxPerFrame(view: TimelineView): number {
  return safeWidth(view.width) / Math.max(1e-6, view.span);
}

export function zoomRatio(view: TimelineView): number {
  return safeFrames(view.frames) / Math.max(1e-6, view.span);
}

/** Continuous frame coordinate (0..frames, exclusive end) -> CSS px relative to viewport left. */
export function frameToX(view: TimelineView, frame: number): number {
  return ((frame - view.start) / Math.max(1e-6, view.span)) * safeWidth(view.width);
}

/** CSS px relative to viewport left -> continuous frame coordinate clamped to [0, frames]. */
export function xToFrame(view: TimelineView, x: number): number {
  const raw = view.start + (x / safeWidth(view.width)) * view.span;
  return clamp(raw, 0, safeFrames(view.frames));
}

/** CSS px relative to viewport left -> integer frame index in [0, frames - 1]. */
export function xToFrameIndex(view: TimelineView, x: number): number {
  const frames = safeFrames(view.frames);
  return clamp(Math.floor(xToFrame(view, x)), 0, frames - 1);
}

/** Position the playhead line: dead center of a frame when zoomed in, left edge when tiny. */
export function playheadToX(view: TimelineView, frame: number): number {
  const ppf = pxPerFrame(view);
  const anchor = ppf >= 4 ? frame + 0.5 : frame;
  return frameToX(view, anchor);
}

/** Zoom by a multiplier (>1 zooms in, <1 zooms out) while keeping the frame under `anchorX` still. */
export function zoomAt(view: TimelineView, factor: number, anchorX: number): TimelineView {
  const w = safeWidth(view.width);
  const x = clamp(anchorX, 0, w);
  const anchorFrame = xToFrame(view, x);
  const minSpan = minSpanFor(view.frames, w);
  const nextSpan = clamp(view.span / Math.max(0.01, factor), minSpan, view.frames);
  const nextStart = anchorFrame - (x / w) * nextSpan;
  return clampView({ ...view, span: nextSpan, start: nextStart });
}

/** Jump to an absolute zoom ratio (1 = full clip) keeping the frame under `anchorX` still. */
export function zoomToRatio(view: TimelineView, ratio: number, anchorX: number): TimelineView {
  const w = safeWidth(view.width);
  const x = clamp(anchorX, 0, w);
  const anchorFrame = xToFrame(view, x);
  const minSpan = minSpanFor(view.frames, w);
  const nextSpan = clamp(view.frames / Math.max(1, ratio), minSpan, view.frames);
  const nextStart = anchorFrame - (x / w) * nextSpan;
  return clampView({ ...view, span: nextSpan, start: nextStart });
}

export function panBy(view: TimelineView, deltaFrames: number): TimelineView {
  return clampView({ ...view, start: view.start + deltaFrames });
}

export function setViewStart(view: TimelineView, start: number): TimelineView {
  return clampView({ ...view, start });
}

/** Resize viewport while keeping the zoom ratio (or full fit if previously at full fit). */
export function resizeView(view: TimelineView, frames: number, fps: number, width: number): TimelineView {
  const nextFrames = safeFrames(frames);
  const nextFps = safeFps(fps);
  const nextWidth = safeWidth(width);
  if (view.frames !== nextFrames) return makeFullView(nextFrames, nextFps, nextWidth);
  const wasFull = view.span >= view.frames - 1e-3;
  if (wasFull) return makeFullView(nextFrames, nextFps, nextWidth);
  const keepRatio = zoomRatio(view);
  return clampView({
    frames: nextFrames,
    fps: nextFps,
    width: nextWidth,
    span: nextFrames / keepRatio,
    start: view.start,
  });
}

/** If `frame` is outside the visible window, slide the window to show it with slight padding. */
export function ensureFrameVisible(view: TimelineView, frame: number): TimelineView {
  const target = clamp(frame, 0, safeFrames(view.frames) - 1);
  if (view.span >= view.frames - 1e-3) return view;
  const edgePad = Math.min(view.span * 0.08, 4);
  if (target < view.start) return setViewStart(view, target - edgePad);
  if (target + 1 > view.start + view.span) return setViewStart(view, target + 1 - view.span + edgePad);
  return view;
}

/** Format a frame index as clock time, e.g. "0:04", "0:04.2", "1:02:15". */
export function formatTime(frame: number, fps: number, precision: "auto" | "sec" | "tenths" | "frames" = "auto"): string {
  const rate = safeFps(fps);
  const safeFrame = Number.isFinite(frame) ? Math.max(0, frame) : 0;
  const totalSeconds = safeFrame / rate;
  const hours = Math.floor(totalSeconds / 3600);
  const mins = Math.floor((totalSeconds % 3600) / 60);
  const secs = Math.floor(totalSeconds % 60);
  const frac = totalSeconds - Math.floor(totalSeconds);
  const clock = hours > 0
    ? `${hours}:${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`
    : `${mins}:${String(secs).padStart(2, "0")}`;

  if (precision === "sec") return clock;
  if (precision === "frames") {
    const f = Math.floor(safeFrame % Math.max(1, Math.round(rate)));
    return `${clock}:${String(f).padStart(2, "0")}`;
  }
  const tenths = Math.floor(frac * 10);
  if (precision === "tenths") return `${clock}.${tenths}`;
  return totalSeconds >= 3600 ? clock : `${clock}.${tenths}`;
}

/** Friendly duration label for total or selected length. */
export function formatDuration(frameCount: number, fps: number): string {
  const count = Number.isFinite(frameCount) ? Math.max(0, Math.round(frameCount)) : 0;
  if (count === 1) return "1 frame";
  const secs = count / safeFps(fps);
  if (secs < 1) return `${Math.round(secs * 1000)} ms`;
  if (secs < 59.95) return `${secs.toFixed(1)} s`;
  const whole = Math.round(secs);
  const hours = Math.floor(whole / 3600);
  const mins = Math.floor((whole % 3600) / 60);
  const rem = whole % 60;
  if (hours > 0) return `${hours}h ${mins}m ${rem}s`;
  return `${mins}:${String(rem).padStart(2, "0")}`;
}

const NICE_FRAME_STEPS = [1, 2, 5, 10, 15, 20, 25, 30, 50];
const NICE_SECOND_STEPS = [0.1, 0.2, 0.25, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200];

/** Choose adaptive major/minor ruler ticks that never overlap, even for 200,000 frames. */
export function buildTicks(view: TimelineView, minLabelPx = 88): TimelineTick[] {
  const { frames, fps, width, start, span } = clampView(view);
  const ppf = width / span;

  if (frames === 1) {
    return [{ frame: 0, x: frameToX(view, 0.5), major: true, label: "Frame 0" }];
  }

  let majorStep = 1;
  let minorStep = 0;
  let mode: "frame" | "subsec" | "sec" | "min" = "sec";

  const minFramesPerLabel = minLabelPx / ppf;
  const minSecondsPerLabel = minFramesPerLabel / fps;

  if (ppf >= 14) {
    // Frame-level scale
    const picked = NICE_FRAME_STEPS.find((s) => s >= minFramesPerLabel) ?? Math.ceil(minFramesPerLabel / 10) * 10;
    majorStep = picked;
    minorStep = picked >= 10 ? Math.max(1, picked / 5) : picked >= 4 ? 1 : 0;
    mode = "frame";
  } else {
    const pickedSec = NICE_SECOND_STEPS.find((s) => s >= minSecondsPerLabel)
      ?? Math.ceil(minSecondsPerLabel / 3600) * 3600;
    majorStep = Math.max(1, pickedSec * fps);
    if (pickedSec >= 60) {
      minorStep = pickedSec >= 600 ? (pickedSec / 5) * fps : pickedSec >= 120 ? (pickedSec / 4) * fps : (pickedSec / 6) * fps;
      mode = "min";
    } else if (pickedSec < 1) {
      minorStep = (pickedSec / 2) * fps;
      mode = "subsec";
    } else {
      minorStep = pickedSec >= 10 ? (pickedSec / 5) * fps : pickedSec >= 2 ? (pickedSec / 2) * fps : (fps / 2);
      mode = "sec";
    }
  }

  // Ensure minor ticks stay comfortably separated (>= 12 px).
  if (minorStep > 0 && minorStep * ppf < 12) minorStep = 0;

  const ticks: TimelineTick[] = [];
  const viewEnd = start + span;

  // Hard cap safeguards against pathological inputs.
  const firstMajor = Math.floor(start / majorStep) * majorStep;
  let guard = 0;
  for (let f = Math.max(0, firstMajor); f <= Math.min(frames, viewEnd + majorStep) && guard < 120; f += majorStep, guard++) {
    const x = frameToX(view, f);
    if (x < -40 || x > width + 40) continue;
    const rounded = Math.round(f);
    let label: string;
    if (mode === "frame") {
      label = majorStep <= 5 ? `f${rounded}` : `${formatTime(rounded, fps, "tenths")} · f${rounded}`;
    } else if (mode === "subsec") {
      label = formatTime(rounded, fps, "tenths");
    } else {
      label = formatTime(rounded, fps, "sec");
    }
    ticks.push({ frame: rounded, x, major: true, label });
  }

  if (minorStep > 0) {
    const firstMinor = Math.floor(start / minorStep) * minorStep;
    let minorGuard = 0;
    for (let f = Math.max(0, firstMinor); f <= Math.min(frames, viewEnd + minorStep) && minorGuard < 300; f += minorStep, minorGuard++) {
      // Skip positions coinciding with a major tick.
      const rem = f % majorStep;
      if (rem < 1e-3 || majorStep - rem < 1e-3) continue;
      const x = frameToX(view, f);
      if (x < -4 || x > width + 4) continue;
      ticks.push({ frame: Math.round(f), x, major: false, label: null });
    }
  }

  ticks.sort((a, b) => a.x - b.x);
  return ticks;
}

/** Pick a stable quantized frame span per filmstrip tile so panning never swims thumbnails. */
function quantizeFramesPerTile(rawFramesPerTile: number): number {
  if (rawFramesPerTile <= 1) return 1;
  // Geometric 1-2-4-8 steps keep cached thumbnails reusable while zooming smoothly.
  const power = Math.pow(2, Math.round(Math.log2(rawFramesPerTile)));
  return Math.max(1, power);
}

/**
 * Compute visible thumbnail slots for the filmstrip.
 * Always O(viewportWidth / tileWidth), even for 200,000-frame clips.
 */
export function buildFilmstripLayout(view: TimelineView, desiredTileWidth = 104): FilmstripLayout {
  const { frames, width, start, span } = clampView(view);
  const targetW = Math.max(40, desiredTileWidth);

  if (frames === 1) {
    return {
      framesPerTile: 1,
      slots: [{ slot: 0, frame: 0, x: 0, width }],
    };
  }

  const ppf = width / span;
  const rawFpt = targetW / ppf;

  // When zoomed all the way in (ppf >= targetW), show one slot per frame.
  const framesPerTile = rawFpt <= 1 ? 1 : quantizeFramesPerTile(rawFpt);
  const tileW = framesPerTile * ppf;

  const firstSlot = Math.max(0, Math.floor(start / framesPerTile));
  const lastSlot = Math.min(Math.ceil(frames / framesPerTile) - 1, Math.ceil((start + span) / framesPerTile));

  const slots: FilmstripSlot[] = [];
  for (let slot = firstSlot; slot <= lastSlot && slots.length < 80; slot++) {
    const slotStart = slot * framesPerTile;
    const slotEnd = Math.min(frames, slotStart + framesPerTile);
    const x = frameToX(view, slotStart);
    const renderedW = Math.max(1, frameToX(view, slotEnd) - x);
    const frame = clamp(Math.floor(slotStart + (slotEnd - slotStart) * 0.5), 0, frames - 1);
    slots.push({ slot, frame, x, width: Math.min(renderedW, tileW) });
  }

  return { framesPerTile, slots };
}
