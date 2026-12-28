// What an edit is made of, and the arithmetic around it. The sizes and frame counts match server/editor.py.
import type { EditPart, EditRequest, Sound, Target } from "../api/types";
import { frameAt, frameStart, timeOf as frameTime } from "../api/timing";

/** A part of the edit. `key` tells parts of the same file apart. Frames count from 0, `end` is exclusive. */
export type Clip = EditPart & { key: string };
export type SizeChoice = "original" | 2160 | 1440 | 1080 | 720 | 480 | "custom"; // numbers: the shorter side
export type Output = {
  size: SizeChoice; width: number; height: number; // width and height are for "custom"
  fit: "bars" | "fill"; format: "mp4" | "webm" | "gif"; photo: "png" | "jpg" | "webp"; quality: "high" | "medium" | "small";
  keepSound: boolean; music: { sound: Sound; volume: number; loop: boolean } | null;
};
export type Project = { clips: Clip[]; out: Output };
export type Targets = ReadonlyMap<string, Target>;
export type Crop = [left: number, top: number, width: number, height: number]; // shares of the turned picture

export const SPEEDS = [0.25, 0.5, 0.75, 1, 1.25, 1.5, 2, 4];
export const OUTPUT: Output = {
  size: "original", width: 1920, height: 1080, fit: "bars", format: "mp4", photo: "png", quality: "high", keepSound: true, music: null,
};

let keys = 0;
export const newKey = () => `part${++keys}`;
export const newClip = (target: Target): Clip => ({
  key: newKey(), target_id: target.id, start: 0, end: target.frames, speed: 1, volume: 1, turn: 0, mirror: false, flip: false, crop: null,
});
const limit = (value: number, low: number, high: number) => Math.min(high, Math.max(low, value));

/** Seconds a part takes in the finished video; 0 for a photo. */
export const seconds = (clip: Clip, targets: Targets) => {
  const target = targets.get(clip.target_id);
  return target?.fps ? (frameStart(target, clip.end) - frameStart(target, clip.start)) / clip.speed : 0;
};
export const totalSeconds = (clips: Clip[], targets: Targets) => clips.reduce((sum, clip) => sum + seconds(clip, targets), 0);
/** When a part begins in the finished video. */
export const startOf = (clips: Clip[], index: number, targets: Targets) => totalSeconds(clips.slice(0, index), targets);

/** The part and the frame of its file at a moment of the finished video. Past the end it is the very last frame. */
export function locate(clips: Clip[], time: number, targets: Targets): { index: number; clip: Clip; frame: number } | null {
  let rest = Math.max(0, time);
  for (const [index, clip] of clips.entries()) {
    const long = seconds(clip, targets), target = targets.get(clip.target_id);
    if (rest < long || index === clips.length - 1)
      return { index, clip, frame: limit(target ? frameAt(target, frameStart(target, clip.start) + rest * clip.speed) : clip.start, clip.start, clip.end - 1) };
    rest -= long;
  }
  return null;
}
/** The moment of the finished video in the middle of this frame of a part; `locate` finds the same frame again. */
export function timeOf(clips: Clip[], index: number, frame: number, targets: Targets) {
  const clip = clips[index], target = targets.get(clip.target_id);
  return startOf(clips, index, targets) + (target?.fps ? (frameTime(target, limit(frame, clip.start, clip.end - 1)) - frameStart(target, clip.start)) / clip.speed : 0);
}

export type Size = { width: number; height: number };
/** The picture after turning, before cropping. */
export const turnedSize = (clip: Pick<Clip, "turn">, target: Size): Size =>
  clip.turn % 180 ? { width: target.height, height: target.width } : { width: target.width, height: target.height };
/** The cropped rectangle in whole pixels of the turned picture. */
export function cropBox(clip: Pick<Clip, "turn" | "crop">, target: Size) {
  const { width, height } = turnedSize(clip, target);
  if (!clip.crop) return { x: 0, y: 0, width, height };
  const [left, top, w, h] = clip.crop;
  const x = Math.min(Math.round(left * width), width - 2), y = Math.min(Math.round(top * height), height - 2);
  return {
    x, y, width: Math.min(Math.max(Math.round((left + w) * width), x + 2), width) - x, height: Math.min(Math.max(Math.round((top + h) * height), y + 2), height) - y,
  };
}
const even = (value: number) => Math.max(2, 2 * Math.round(value / 2));
/** The size of the finished file. The first part gives the shape, unless a size was typed. */
export function outputSize({ clips, out }: Project, targets: Targets): Size | null {
  const target = clips[0] && targets.get(clips[0].target_id);
  if (!target) return null;
  const { width, height } = out.size === "custom" ? out : cropBox(clips[0], target);
  if (out.size === "custom" || out.size === "original")
    return target.kind === "image" ? { width, height } : { width: even(width), height: even(height) }; // videos cannot have odd sizes
  const scale = Math.min(out.size / Math.min(width, height), 7680 / Math.max(width, height));
  return { width: Math.max(16, even(width * scale)), height: Math.max(16, even(height * scale)) };
}

/** The largest crop of this shape (width / height in pixels) around the middle of the old one. */
export function cropToShape(clip: Pick<Clip, "turn" | "crop">, target: Size, shape: number): Crop | null {
  const picture = turnedSize(clip, target), [x, y, w, h] = clip.crop ?? [0, 0, 1, 1];
  const share = shape * (picture.height / picture.width); // the shape counted in shares
  const height = Math.min(1, 1 / share), width = Math.min(1, height * share);
  if (width > 0.999 && height > 0.999) return null;
  return [limit(x + w / 2 - width / 2, 0, 1 - width), limit(y + h / 2 - height / 2, 0, 1 - height), width, height];
}
/** Turn a quarter clockwise (1) or back (-1), as the picture is seen, taking the crop along. */
export function turnClip(clip: Clip, quarter: 1 | -1): Partial<Clip> {
  // Mirroring comes after turning, so a mirror image has to be turned the other way round.
  const way = clip.mirror === clip.flip ? quarter : -quarter;
  const [x, y, w, h] = clip.crop ?? [0, 0, 1, 1];
  const crop: Crop = quarter === 1 ? [1 - y - h, x, h, w] : [y, 1 - x - w, h, w];
  return { turn: ((clip.turn + way * 90 + 360) % 360) as Clip["turn"], crop: clip.crop && crop };
}
/** Mirror the picture as it is seen, with its crop. */
export const mirrorClip = (clip: Clip, way: "mirror" | "flip"): Partial<Clip> => {
  const [x, y, w, h] = clip.crop ?? [0, 0, 1, 1];
  return { [way]: !clip[way], crop: clip.crop && (way === "mirror" ? [1 - x - w, y, w, h] : [x, 1 - y - h, w, h]) };
};

export function toRequest(project: Project, targets: Targets): EditRequest {
  const { clips, out } = project, photo = targets.get(clips[0].target_id)?.kind === "image";
  const size = out.size === "original" ? null : outputSize(project, targets);
  return {
    parts: clips.map(({ key: _, ...part }) => part), width: size?.width ?? null, height: size?.height ?? null, fit: out.fit,
    keep_sound: out.keepSound, music: out.music && !photo ? { sound_id: out.music.sound.id, volume: out.music.volume, loop: out.music.loop } : null,
    format: photo ? out.photo : out.format, quality: out.quality,
  };
}

/** Where a cropped part sits in the finished picture, in its pixels. Same rules as `filters` and `fit_picture` on the server. */
export function fitBox(clip: Clip, target: Target, output: Size, fit: Output["fit"]) {
  const crop = cropBox(clip, target), across = output.width / crop.width, down = output.height / crop.height;
  const scale = (fit === "bars" ? Math.min : Math.max)(across, down), video = target.kind === "video";
  const side = (length: number) => (video ? even(length * scale) : Math.max(1, Math.round(length * scale)));
  const { width, height } = video && Math.abs(across / down - 1) < 0.02 ? output : { width: side(crop.width), height: side(crop.height) };
  return { x: (output.width - width) / 2, y: (output.height - height) / 2, width, height };
}
