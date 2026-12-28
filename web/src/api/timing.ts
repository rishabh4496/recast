// Frames and seconds for playing and seeking. An evenly timed file counts frame / fps. A file whose frames come at their own
// times (phones) has `times`: the start of every frame in seconds from the start of the file, the same clock as <video>.currentTime.
// Every conversion between a frame and a time goes through these three functions.
import type { Target } from "./types";

type Timing = Pick<Target, "fps" | "times">;

/** When frame `frame` starts, in seconds from the start of the file. Frames past the list follow fps. */
export function frameStart(target: Timing, frame: number): number {
  const { fps, times } = target;
  if (!times?.length) return fps > 0 ? frame / fps : 0;
  if (frame < 0) return times[0] + frame / fps;
  if (frame < times.length) return times[frame];
  return times[times.length - 1] + (frame - times.length + 1) / fps;
}

/** The middle of frame `frame`: where to seek to show it, and its place in an edit. */
export function timeOf(target: Timing, frame: number): number {
  return (frameStart(target, frame) + frameStart(target, frame + 1)) / 2;
}

/** The frame on screen at `seconds`: the one that starts nearest, and the earlier one when exactly halfway. */
export function frameAt(target: Timing, seconds: number): number {
  if (!(target.fps > 0)) return 0;
  const frame = target.times?.length ? lastNotAfter(target.times, seconds) : Math.floor(seconds * target.fps);
  const tolerance = 1e-6 / target.fps;
  return seconds - frameStart(target, frame) <= frameStart(target, frame + 1) - seconds + tolerance ? frame : frame + 1;
}

/** The index of the last time that is not after `seconds`, or -1 when every time is after it. */
function lastNotAfter(times: number[], seconds: number) {
  let low = 0, high = times.length;
  while (low < high) {
    const middle = (low + high) >> 1;
    if (times[middle] <= seconds) low = middle + 1;
    else high = middle;
  }
  return low - 1;
}
