import type { ConvertGoal, ConvertPreset, ConvertRequest } from "../api/types";

export type ConvertSourceRef = { kind: "target" | "result"; id: string };

export function clampTargetMb(value: number | string, fallback = 200): number {
  const parsed = typeof value === "number" ? value : Number(value);
  return Number.isFinite(parsed) ? Math.min(100_000, Math.max(1, Math.round(parsed))) : fallback;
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
