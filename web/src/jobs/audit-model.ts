/* What the audit screen says about a record. No drawing here, so it can be tested without a browser. */
import type { AuditTiming, ConvertJob, Job, SwapAudit } from "../api/types";
import { formatBytes } from "../settings/format";

export type StageView = {
  id: string; label: string; icon: string; about: string;
  state: "pending" | "running" | "done" | "skipped" | "failed";
  progress: number; seconds: number | null; eta: number | null; rate: number | null; detail: string;
};

const ABOUT: Record<string, { label: string; icon: string; about: string }> = {
  load: { label: "Get the models ready", icon: "📦", about: "Loads the face, mask and enhancer models onto the graphics card and warms them up. Mostly the first job after a start pays for this." },
  scan: { label: "Scan", icon: "🔭", about: "Looks through the video for the frames that have a face to swap and for the cuts between shots. The other frames are copied as they are." },
  prepass: { label: "Find and follow faces", icon: "🧭", about: "Finds every face and follows each person from frame to frame, so the right face goes on the right person." },
  swap: { label: "Swap", icon: "🎭", about: "Puts the new face into each frame: read it, swap, mask, enhance, paste back, write it." },
  finalize: { label: "Check the result", icon: "🔎", about: "Joins the parts, brings back the sound and compares the finished file with the original." },
  convert: { label: "Convert", icon: "🗜️", about: "Makes the file smaller without visible loss, checks it, and puts it in place of the swap." },
};
const STATES = new Set(["pending", "running", "done", "skipped", "failed"]);
const finite = (value: unknown): value is number => typeof value === "number" && Number.isFinite(value);
const clamp01 = (value: number) => (finite(value) ? Math.min(1, Math.max(0, value)) : 0);

/** The conversion that takes the place of one of these results, if one waits or runs. */
export function activeConvert(results: readonly string[], converts: readonly ConvertJob[]): ConvertJob | null {
  const names = new Set(results);
  return converts.find((one) => one.source_kind === "result" && Boolean(one.replaces) && names.has(one.source_id)
    && (one.state === "queued" || one.state === "running")) ?? null;
}

/** Seconds a running conversion still needs, judged from how far it came; null while that is too early to say. */
export function convertEta(convert: ConvertJob | null): number | null {
  if (!convert || convert.state !== "running" || !finite(convert.elapsed) || !(convert.progress >= 0.1)) return null;
  return (convert.elapsed * (1 - clamp01(convert.progress))) / clamp01(convert.progress);
}

/** The jobs to show live: the running ones, and finished swaps whose result is still being converted. */
export function liveJobs(jobs: readonly Job[], converts: readonly ConvertJob[]): Job[] {
  return jobs.filter((job) => job.state === "running" || (job.state === "done" && activeConvert(job.results, converts) !== null));
}

function converted(one: NonNullable<SwapAudit["conversion"]>[number]): string {
  if (one.kept_original) return "Kept the swap as it was: converting would not have made it smaller.";
  const quality = finite(one.vmaf) ? ` Picture quality ${one.vmaf.toFixed(1)} of 100 against the swap.` : "";
  return `${formatBytes(one.input_bytes)} became ${formatBytes(one.output_bytes)}.${quality}`;
}

/** Every step of a job in the order it happens, also the ones the engine does not report on its own. */
export function stageViews(record: SwapAudit, convert: ConvertJob | null = null): StageView[] {
  const details = new Map((record.stage_details ?? []).map((one) => [one.id, one] as const));
  if (!details.size) return [];       // pictures have no stages
  const running = record.outcome === "running";
  const started = (record.stage_details ?? []).some((one) => one.state !== "pending");
  const view = (id: string, extra: Partial<StageView>): StageView => ({
    id, ...ABOUT[id], state: "pending", progress: 0, seconds: null, eta: null, rate: null, detail: "", ...extra,
  });
  const out = [view("load", started || finite(record.prepare_s)
    ? { state: "done", progress: 1, seconds: record.prepare_s ?? null }
    : { state: running ? "running" : "pending" })];
  for (const id of ["scan", "prepass", "swap", "finalize"]) {
    const one = details.get(id);
    if (!one) continue;
    const state = (STATES.has(one.state) ? one.state : "pending") as StageView["state"];
    const seconds = record.stage_wall_s?.[id];
    const eta = id === "swap" && state === "running" ? record.analysis?.forecast?.parts.swap ?? one.eta_s : one.eta_s;
    out.push(view(id, {
      state, progress: state === "done" ? 1 : clamp01(one.progress), detail: one.detail ?? "",
      seconds: finite(seconds) && seconds > 0 ? seconds : null,
      eta: state === "running" && finite(eta) ? eta : null, rate: finite(one.rate) ? one.rate : null,
    }));
  }
  const done = record.conversion ?? [];
  const expected = record.analysis?.forecast;
  if (done.length) {
    const seconds = done.reduce((sum, one) => sum + (one.seconds ?? 0), 0);
    out.push(view("convert", { state: "done", progress: 1, seconds: seconds > 0 ? seconds : null,
      detail: done.map(converted).join(" ") }));
  } else if (convert) {
    out.push(view("convert", { state: convert.state === "running" ? "running" : "pending",
      progress: clamp01(convert.progress), eta: convertEta(convert), detail: convert.message }));
  } else if (expected && ("convert" in expected.parts || expected.unknown.includes("convert"))) {
    out.push(view("convert", { eta: null }));
  }
  return out;
}

export type StepView = { id: string; label: string; ms: number; per: "frame" | "face" | "turn"; about: string; active: boolean };

const STEPS: [string, string, StepView["per"], string][] = [
  ["decode", "Read frame", "frame", "Decoding the next picture of the video."],
  ["wait_gpu", "Wait for the card", "turn", "Waiting for a turn on the graphics card: the faster engine works on one frame at a time."],
  ["swapper", "Swap face", "face", "The model that draws the new face."],
  ["mask", "Mask", "face", "Keeps hands, hair and objects in front of the face."],
  ["enhancer", "Enhance", "face", "Brings back detail in the new face."],
  ["composite", "Paste back", "face", "Blends the new face into the picture, on the processor."],
  ["write", "Write frame", "frame", "Hands the finished picture to the video encoder."],
];

/** What one frame of the swap goes through, with the typical time of each step. */
export function swapSteps(record: SwapAudit): StepView[] {
  const models = new Map((record.analysis?.models ?? []).map((one) => [one.id, one] as const));
  return STEPS.flatMap(([id, label, per, about]) => {
    const model = models.get(id);
    const timing: AuditTiming | undefined = record.pipeline?.[id];
    const ms = model ? model.p50_ms ?? model.avg_ms : timing?.avg_ms;
    if (!finite(ms) || (id === "wait_gpu" && ms < 0.5)) return [];
    return [{ id, label, per, about, ms, active: record.outcome === "running" && record.active_step === id }];
  });
}

export type Span = { id: string; label: string; from: number; to: number };
/** When each stage ran, in seconds from the start of the job. Stages overlap, which a list of durations hides. */
export function stageSpans(record: SwapAudit): Span[] {
  const spans = record.stage_spans ?? {};
  const out: Span[] = [];
  const add = (id: string, from: number, to: number) => { if (to > from) out.push({ id, label: ABOUT[id].label, from, to }); };
  if (finite(record.prepare_s)) add("load", 0, record.prepare_s);
  for (const id of ["scan", "prepass", "swap", "finalize"]) if (spans[id]) add(id, spans[id][0], spans[id][1]);
  const converting = (record.conversion ?? []).reduce((sum, one) => sum + (one.seconds ?? 0), 0);
  const end = Math.max(0, ...out.map((one) => one.to));
  if (converting > 0) add("convert", end, end + converting);
  return out;
}

/** [seconds, value] of one column of the samples, without the gaps. */
export function series(record: SwapAudit, column: string): [number, number][] {
  const columns = record.telemetry?.columns ?? [];
  const t = columns.indexOf("t"), at = columns.indexOf(column);
  if (t < 0 || at < 0) return [];
  return (record.telemetry?.rows ?? []).flatMap((row) => {
    const x = row[t], y = row[at];
    return finite(x) && finite(y) ? [[x, y] as [number, number]] : [];
  });
}

/** Frames a second of a finished swap. A resumed job is timed for its last attempt, so only that attempt's frames count. */
export function swapSpeed(record: SwapAudit): number | null {
  const seconds = record.stage_wall_s?.swap ?? 0;
  const done = (record.run_frame_counts ?? record.frame_counts).done;
  return seconds >= 1 && done ? done / seconds : null;
}

/** The speed while frames were still being swapped: finishing the file afterwards is not a slow swap. */
export function speedSeries(record: SwapAudit): [number, number][] {
  const done = series(record, "done"), total = record.frame_counts.total;
  const until = total > 0 ? (done.find(([, frames]) => frames >= total)?.[0] ?? Number.POSITIVE_INFINITY) : Number.POSITIVE_INFINITY;
  return series(record, "fps").filter(([t]) => t <= until);
}

export const CHECK_LABELS: Record<string, string> = {
  source_probe: "The original could be read", output_probe: "The result could be read", video_stream: "It has a picture track",
  dimensions: "Same picture size", duration: "Same length", frame_count: "Every frame is there", tail_decode: "The end plays",
  audio_present: "Sound is there", audio_tracks: "Every sound track is there", av_alignment: "Sound and picture stay together",
  colour_tags: "Same colour settings", packet_count: "Nothing missing between frames", packet_pts: "Frame times are in order",
  copy_lossless: "Copied parts are unchanged", seams: "Joins between parts are clean",
};

export function outputChecks(report: Record<string, unknown>): { key: string; label: string; passed: boolean }[] {
  const finalize = report.finalize && typeof report.finalize === "object" ? report.finalize as Record<string, unknown> : null;
  const checks = finalize?.checks && typeof finalize.checks === "object" ? finalize.checks as Record<string, unknown> : {};
  return Object.entries(checks).map(([key, value]) => ({ key, label: CHECK_LABELS[key] ?? key.replace(/_/g, " "), passed: value === true }));
}

/** "2:05 PM", or with the day when that is not today. */
export function clockTime(seconds: number, now = Date.now()): string {
  const when = new Date(seconds * 1000);
  const time = when.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  return when.toDateString() === new Date(now).toDateString() ? time : `${when.toLocaleDateString()} ${time}`;
}
