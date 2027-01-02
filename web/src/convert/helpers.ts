import type { ConvertGoal, ConvertJob, ConvertPreset, ConvertProfileId, ConvertRequest } from "../api/types";

export type ConvertSourceRef = { kind: "target" | "result"; id: string };

export const PRESETS: { value: ConvertPreset; title: string; detail: string }[] = [
  { value: "everywhere", title: "Broad support", detail: "Prefers HEVC 10-bit for many recent TVs and devices; older players may need H.264." },
  { value: "smallest", title: "Smaller file", detail: "Prefers AV1 for a smaller file; the encoder can fall back to HEVC when needed." },
  { value: "older", title: "Older screens", detail: "Uses H.264 8-bit for broader support; no format can guarantee playback on every device." },
];

export const GOALS: { value: ConvertGoal; title: string; detail: string }[] = [
  { value: "auto", title: "Auto quality", detail: "If FFmpeg has VMAF, checks 1–5 short samples to choose an encoding target; it does not guarantee that score for the full clip. Otherwise it uses the encoder's default quality." },
  { value: "target_size", title: "Target size", detail: "Aim for a file size you choose" },
  { value: "max_quality", title: "Higher quality target", detail: "If FFmpeg has VMAF, checks 1–5 short samples for a higher quality target; it does not guarantee that score for the full clip. Otherwise it uses the encoder's default quality." },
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
    name: "Converter A — Broad playback",
    shortTitle: "Converter A · Broad playback",
    summary: "HEVC 10-bit with a balance of file size and detail. Playback depends on the device; some older players need H.264.",
    sizeCut: "Typical estimate: ~3.5×–5× smaller (1 GB → ~200–280 MB)",
    lengthGuide: "Typical estimate: ~10–15 MB/min (5 min ≈ 50–75 MB · 30 min ≈ 300–450 MB · 1 hr ≈ 0.6–0.9 GB)",
    achieves: [
      "Uses a 10-bit HEVC output profile intended to retain detail at a smaller size",
      "With VMAF, aims at the Auto target of 95 using up to five short samples; that is not a full-clip guarantee",
      "Uses hardware encoding when available; the converter can fall back to software encoding",
      "Converter A is the default profile; you can change settings for an individual video",
    ],
    downgrades: [
      "HEVC 10-bit playback is not supported by every older device; use an H.264 profile if playback fails",
      "The output size and visible detail depend on the source clip and available encoder",
    ],
    settings: { preset: "everywhere", goal: "auto", maxShrink: false, smoothGradients: false },
  },
  {
    id: "b",
    badge: null,
    name: "Converter B — Smaller file",
    shortTitle: "Converter B · Smaller file",
    summary: "Prefers AV1 10-bit for a smaller file, with HEVC as a fallback when needed. Device support and output size vary with the source and available encoder.",
    sizeCut: "Typical estimate: ~5×–9× smaller (1 GB → ~110–200 MB)",
    lengthGuide: "Typical estimate: ~5–9 MB/min (5 min ≈ 25–45 MB · 30 min ≈ 150–270 MB · 1 hr ≈ 0.3–0.55 GB)",
    achieves: [
      "Prefers AV1 10-bit encoding for a smaller file; it can fall back to HEVC",
      "With VMAF, uses the same Auto target of 95 as A; the encoder and smoothing can still change visible detail",
      "Applies noise and gradient smoothing across the full frame when enabled",
      "Uses an available hardware encoder when supported; a software encoder may be used instead",
    ],
    downgrades: [
      "Gradient smoothing can soften fine grain or texture",
      "AV1 playback support varies by device and player",
      "The size estimate is not a guaranteed reduction for every video",
    ],
    settings: { preset: "smallest", goal: "auto", maxShrink: false, smoothGradients: true },
  },
  {
    id: "c",
    badge: null,
    name: "Converter C — Higher quality target",
    shortTitle: "Converter C · Higher quality target",
    summary: "Uses a higher quality goal with Extra-small mode on and gradient smoothing off. If FFmpeg has VMAF, it checks 1–5 short samples for a higher score; this is not a full-clip guarantee. Otherwise it uses the encoder default. It prefers software AV1 when available, but can use hardware AV1 or fall back to HEVC.",
    sizeCut: "Typical estimate: ~2.5×–4× smaller (1 GB → ~250–400 MB)",
    lengthGuide: "Typical estimate: ~15–22 MB/min (5 min ≈ 75–110 MB · 30 min ≈ 450–660 MB · 1 hr ≈ 0.9–1.3 GB)",
    achieves: [
      "Uses the higher quality target and leaves gradient smoothing off",
      "Suitable when encoding time matters less than keeping fine source texture",
      "If FFmpeg has VMAF, it aims at 97 instead of Auto's 95 using up to five short samples; this does not guarantee that score across the full video. Without VMAF, it uses the encoder's default quality",
    ],
    downgrades: [
      "The higher quality target can make a larger file, while Extra-small mode prefers a size-oriented encoder. Check the live estimate for the selected video.",
      "Software AV1 and quality sampling can take longer; the chosen encoder depends on what the system supports",
      "AV1 playback support varies by device and player",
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

/** The target size typed in the sheet, in MB, or null when it is not a size from 1 to 50,000 MB. Unlike clampTargetMb, nothing is guessed. */
export function validTargetMb(value: string): number | null {
  if (!value.trim()) return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) && parsed >= 1 && parsed <= 50_000 ? Math.round(parsed) : null;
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
  if (Math.max(ratio, 1 / ratio) < 1.05) return "Same size";
  return ratio >= 1 ? `${ratio.toFixed(1)}× smaller` : `${(1 / ratio).toFixed(1)}× larger`;
}

export function isVideoFileName(name: string): boolean {
  return /\.(?:mp4|mkv|mov|webm|avi|gif)$/i.test(name);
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
