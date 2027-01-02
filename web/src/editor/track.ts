// Pure layout and time<->x coordinate math for the editor parts strip.
import type { Target } from "../api/types";
import { clamp } from "../timeline/view";
import { seconds, type Clip, type Targets } from "./model";

export const MIN_CLIP_PX = 28;
export const TRACK_H = 72;
const PHOTO_PX = 96;
const MIN_SCALE = 0.5;
const DEFAULT_SCALE = 80;
const NICE_STEPS = [0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600];

export type PartLayout = {
  key: string; index: number; clip: Clip; target: Target; isPhoto: boolean;
  start: number; dur: number; x: number; width: number;
};

export type TrackLayout = {
  parts: PartLayout[]; totalSec: number; totalWidth: number;
  scale: number; fitScale: number; minScale: number; maxScale: number; photoOnly: boolean;
};

export type RulerTick = { key: string; x: number; major: boolean; label: string | null };

export function formatClock(sec: number, subsec = false): string {
  const s = Number.isFinite(sec) ? Math.max(0, sec) : 0;
  if (!subsec) {
    const mins = Math.floor(s / 60), whole = Math.floor(s % 60);
    return `${mins}:${String(whole).padStart(2, "0")}`;
  }
  const tenths = Math.floor(s * 10 + 1e-6);
  const totalWhole = Math.floor(tenths / 10);
  const mins = Math.floor(totalWhole / 60), whole = totalWhole % 60, frac = tenths % 10;
  return `${mins}:${String(whole).padStart(2, "0")}.${frac}`;
}

function fitScaleFor(clips: Clip[], targets: Targets, viewportWidth: number): { fit: number; maxFps: number; photoOnly: boolean } {
  let photoPx = 0, maxFps = 30, hasTimed = false;
  const durs: number[] = [];
  for (const clip of clips) {
    const t = targets.get(clip.target_id);
    if (!t) continue;
    if (t.kind === "image" || !t.fps) photoPx += PHOTO_PX;
    else { hasTimed = true; durs.push(seconds(clip, targets)); maxFps = Math.max(maxFps, t.fps); }
  }
  const total = durs.reduce((a, b) => a + b, 0);
  if (total <= 0) return { fit: DEFAULT_SCALE, maxFps, photoOnly: clips.length > 0 && !hasTimed };

  const avail = Math.max(1, viewportWidth - photoPx), clamped = new Set<number>();
  let fit = avail / total;
  for (;;) {
    let rem = 0, fixed = 0;
    for (let i = 0; i < durs.length; i++) if (clamped.has(i)) fixed += MIN_CLIP_PX; else rem += durs[i];
    if (rem <= 0) { fit = MIN_SCALE; break; }
    fit = Math.max(MIN_SCALE, (avail - fixed) / rem);
    let added = false;
    for (let i = 0; i < durs.length; i++) if (!clamped.has(i) && durs[i] * fit < MIN_CLIP_PX) { clamped.add(i); added = true; }
    if (!added) break;
  }
  return { fit: clamp(fit, MIN_SCALE, Math.max(maxFps * 48, 400)), maxFps, photoOnly: false };
}

export function buildLayout(clips: Clip[], targets: Targets, zoom: number | null, viewportWidth: number): TrackLayout {
  const { fit: fitScale, maxFps, photoOnly } = fitScaleFor(clips, targets, viewportWidth);
  const maxScale = Math.max(fitScale, maxFps * 48, 400), minScale = Math.min(fitScale, MIN_SCALE);
  const scale = zoom === null ? fitScale : clamp(zoom, minScale, maxScale);
  const parts: PartLayout[] = [];
  let tAcc = 0, xAcc = 0;
  for (let index = 0; index < clips.length; index++) {
    const clip = clips[index], target = targets.get(clip.target_id);
    if (!target) continue;
    const isPhoto = target.kind === "image" || !target.fps, dur = isPhoto ? 0 : seconds(clip, targets);
    const width = isPhoto ? PHOTO_PX : Math.max(MIN_CLIP_PX, dur * scale);
    parts.push({ key: clip.key, index, clip, target, isPhoto, start: tAcc, dur, x: xAcc, width });
    tAcc += dur; xAcc += width;
  }
  return { parts, totalSec: tAcc, totalWidth: xAcc, scale, fitScale, minScale, maxScale, photoOnly };
}

/** Finished-video seconds -> track CSS px, honoring min-width parts. */
export function timeToX(layout: TrackLayout, time: number): number {
  const { parts, totalSec } = layout;
  if (!parts.length || time <= 0) return 0;
  const last = parts[parts.length - 1];
  if (time >= totalSec) return last.x + last.width;
  for (const p of parts) if (time < p.start + p.dur) return p.dur > 0 ? p.x + ((time - p.start) / p.dur) * p.width : p.x;
  return last.x + last.width;
}

/** Inverse of `timeToX`. */
export function xToTime(layout: TrackLayout, x: number): number {
  const { parts, totalSec, totalWidth } = layout;
  if (!parts.length || x <= 0) return 0;
  if (x >= totalWidth) return totalSec;
  for (const p of parts) if (x < p.x + p.width) return p.dur > 0 ? p.start + ((x - p.x) / p.width) * p.dur : p.start;
  return totalSec;
}

export function buildTicks(layout: TrackLayout, visStart: number, visEnd: number): RulerTick[] {
  if (!layout.parts.length || layout.totalSec <= 0) return [];
  const step = NICE_STEPS.find((s) => s * layout.scale >= 72) ?? 3600;
  const minor = step >= 10 ? step / 5 : step >= 0.5 ? step / 2 : 0, subsec = step < 1;
  const tStart = Math.max(0, xToTime(layout, Math.max(0, visStart - 60)));
  const tEnd = Math.min(layout.totalSec, xToTime(layout, visEnd + 60));
  const ticks: RulerTick[] = [];
  let lastLabel = -Infinity;
  for (let t = Math.max(0, Math.floor(tStart / step) * step); t <= tEnd + 1e-6; t += step) {
    if (t > layout.totalSec + 1e-6) break;
    const x = timeToX(layout, t);
    if (x < visStart - 60 || x > visEnd + 60) continue;
    const rightEdge = layout.totalWidth > 96 && x > layout.totalWidth - 52;
    const label = x - lastLabel >= (rightEdge ? 102 : 60) ? formatClock(t, subsec) : null;
    if (label) lastLabel = x;
    ticks.push({ key: `M${t.toFixed(3)}`, x, major: true, label });
  }
  if (minor > 0) {
    let lastX = -Infinity;
    for (let t = Math.max(0, Math.floor(tStart / minor) * minor); t <= Math.min(tEnd, layout.totalSec) - 1e-4; t += minor) {
      const rem = t % step;
      if (rem < 1e-4 || step - rem < 1e-4) continue;
      const x = timeToX(layout, t);
      if (x < visStart - 16 || x > visEnd + 16 || x - lastX < 10) continue;
      lastX = x;
      ticks.push({ key: `m${t.toFixed(3)}`, x, major: false, label: null });
    }
  }
  return ticks;
}
