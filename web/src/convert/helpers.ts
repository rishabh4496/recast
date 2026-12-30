import type { ConvertGoal, ConvertJob, ConvertPreset, ConvertRequest } from "../api/types";

export type ConvertSourceRef = { kind: "target" | "result"; id: string };

export const PRESETS: { value: ConvertPreset; title: string; detail: string }[] = [
  { value: "everywhere", title: "Plays everywhere", detail: "Best for TVs, phones, tablets, and projectors. High quality 10-bit video." },
  { value: "smallest", title: "Smallest file", detail: "Maximum savings for modern phones, TVs, and browsers." },
  { value: "older", title: "Older screens", detail: "Guaranteed playback on older USB projectors and legacy TVs." },
];

export const GOALS: { value: ConvertGoal; title: string; detail: string }[] = [
  { value: "auto", title: "Auto quality", detail: "Targets visually lossless quality" },
  { value: "target_size", title: "Target size", detail: "Aim for a file size you choose" },
  { value: "max_quality", title: "Max quality", detail: "Extra detail for big projectors" },
];

export function clampTargetMb(value: number | string, fallback = 200): number {
  if (typeof value === "string" && !value.trim()) return fallback;
  const parsed = typeof value === "number" ? value : Number(value);
  return Number.isFinite(parsed) ? Math.min(50_000, Math.max(1, Math.round(parsed))) : fallback;
}

export function formatDuration(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return "0:00";
  const total = Math.round(seconds);
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
}

export function stageLabel(job: Pick<ConvertJob, "state" | "stage" | "message">): string {
  if (job.state === "queued") return "Waiting to start";
  if (job.state === "done") return "Finished";
  if (job.state === "error") return job.message || "Conversion did not finish.";
  if (job.state === "cancelled") return job.message || "Stopped";
  if (job.stage === "waiting") return "Waiting to start";
  if (job.stage === "analyzing") return "Finding best quality…";
  if (job.stage === "encoding") return "Compressing video…";
  if (job.stage === "verifying") return "Checking quality…";
  return "Compressing video…";
}

export function formatConvertRatio(inputBytes: number, outputBytes: number): string {
  if (!Number.isFinite(inputBytes) || !Number.isFinite(outputBytes) || inputBytes <= 0 || outputBytes <= 0) return "Size unavailable";
  const ratio = inputBytes / outputBytes;
  return ratio >= 1 ? `${ratio.toFixed(1)}× smaller` : `${(1 / ratio).toFixed(1)}× larger`;
}

export function isVideoFileName(name: string): boolean {
  return /\.(?:mp4|m4v|mkv|mov|webm|avi|mpeg|mpg|wmv|ts)$/i.test(name);
}

export function makeConvertRequest(source: ConvertSourceRef, preset: ConvertPreset, goal: ConvertGoal, targetMb: string,
  maxShrink: boolean, smoothGradients: boolean): ConvertRequest {
  return {
    source_kind: source.kind,
    source_id: source.id,
    preset,
    goal,
    ...(goal === "target_size" ? { target_mb: clampTargetMb(targetMb) } : {}),
    max_shrink: preset === "smallest" && maxShrink,
    smooth_gradients: smoothGradients,
  };
}
