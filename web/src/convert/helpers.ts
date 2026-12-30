import type { ConvertGoal, ConvertJob, ConvertPreset, ConvertProfileId, ConvertRequest } from "../api/types";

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

export type ConvertProfile = {
  id: ConvertProfileId;
  badge: string | null;
  name: string;
  shortTitle: string;
  summary: string;
  sizeCut: string;
  lengthGuide: string;
  achieves: string[];
  downgrades: string[];
  settings: { preset: ConvertPreset; goal: ConvertGoal; maxShrink: boolean; smoothGradients: boolean };
};

export const CONVERT_PROFILES: ConvertProfile[] = [
  {
    id: "a",
    badge: "Default",
    name: "Converter A — Plays everywhere",
    shortTitle: "Converter A · Plays everywhere",
    summary: "Best all-round balance of sharpness, size, and TV/phone/projector playback (HEVC 10-bit).",
    sizeCut: "~3.5×–5× smaller (1 GB → ~200–280 MB)",
    lengthGuide: "~10–15 MB/min (5 min ≈ 50–75 MB · 30 min ≈ 300–450 MB · 1 hr ≈ 0.6–0.9 GB)",
    achieves: [
      "Keeps natural skin texture, eyelashes, hair, and fine detail (VMAF 95+)",
      "10-bit video avoids sky and wall banding on TVs and projectors",
      "Fast RTX hardware encoding; plays on nearly all phones, tablets, TVs, and smart projectors",
    ],
    downgrades: [
      "Slightly larger files than Converter B (AV1)",
      "Very old USB-only projectors may need Older screens (H.264) instead",
    ],
    settings: { preset: "everywhere", goal: "auto", maxShrink: false, smoothGradients: false },
  },
  {
    id: "b",
    badge: null,
    name: "Converter B — Smallest file",
    shortTitle: "Converter B · Smallest file",
    summary: "Maximum space savings with smooth dark walls and shadows (AV1 10-bit + Clean dark gradients).",
    sizeCut: "~5×–9× smaller (1 GB → ~110–200 MB)",
    lengthGuide: "~5–9 MB/min (5 min ≈ 25–45 MB · 30 min ≈ 150–270 MB · 1 hr ≈ 0.3–0.55 GB)",
    achieves: [
      "Smallest file size while staying visually lossless at normal viewing distance (VMAF 95+)",
      "Smooths dark-wall macroblocks and shadow banding for OLED TVs and projectors",
      "Fast RTX hardware AV1 encoding",
    ],
    downgrades: [
      "Gentle smoothing slightly softens ultra-fine grain when zoomed in closely",
      "Older TVs, iPhones before 15 Pro, and older projectors may not hardware-decode AV1",
    ],
    settings: { preset: "smallest", goal: "auto", maxShrink: false, smoothGradients: true },
  },
  {
    id: "c",
    badge: null,
    name: "Converter C — Max fidelity",
    shortTitle: "Converter C · Max fidelity",
    summary: "Highest pixel-for-pixel detail with zero smoothing for big projectors and archives (SVT-AV1 10-bit).",
    sizeCut: "~2.5×–4× smaller (1 GB → ~250–400 MB)",
    lengthGuide: "~15–22 MB/min (5 min ≈ 75–110 MB · 30 min ≈ 450–660 MB · 1 hr ≈ 0.9–1.3 GB)",
    achieves: [
      "Closest to the original master (VMAF 96–97+) with zero pre-filtering",
      "Preserves every micro-detail for 100-inch projectors and archival copies",
      "More efficient than H.264/HEVC at matched high fidelity",
    ],
    downgrades: [
      "Larger files than Converter A and B",
      "Slower CPU encoding instead of instant GPU hardware speed",
      "Requires an AV1-capable player or modern device",
    ],
    settings: { preset: "smallest", goal: "max_quality", maxShrink: true, smoothGradients: false },
  },
];

export function converterProfileById(id?: string | null): ConvertProfile {
  return CONVERT_PROFILES.find((profile) => profile.id === id) ?? CONVERT_PROFILES[0];
}

export function detectConverterProfile(preset: ConvertPreset, goal: ConvertGoal, maxShrink: boolean,
  smoothGradients: boolean): ConvertProfileId | null {
  return CONVERT_PROFILES.find((profile) => profile.settings.preset === preset && profile.settings.goal === goal &&
    profile.settings.maxShrink === maxShrink && profile.settings.smoothGradients === smoothGradients)?.id ?? null;
}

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
