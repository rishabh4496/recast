// Plain-language copy for the models the server can offer. Ids come from the catalogue.
import type { ModelInfo, SwapOptions } from "../api/types";

export type ModelCopy = { emoji: string; name: string; line: string };

const ENHANCERS: Record<string, ModelCopy> = {
  none: { emoji: "🪞", name: "None", line: "Skips learned face restoration. No extra restoration pass or model download." },
  gpen_zero: { emoji: "💎", name: "GPEN Zero", line: "Uses GPEN 256 and 1024 models, blending them for some face sizes. More work than a single GPEN model." },
  gpen_256: { emoji: "⚡", name: "GPEN 256", line: "Restores a 256-pixel face crop. Lower input detail can remain in close-ups." },
  gpen: { emoji: "🌿", name: "GPEN 512", line: "Restores a 512-pixel face crop. Can change texture or facial detail." },
  gpen_1024: { emoji: "🔬", name: "GPEN 1024", line: "Restores a 1024-pixel face crop. Higher detail can take more processing." },
  gfpgan: { emoji: "🧼", name: "GFPGAN", line: "Restores a face crop; the result can alter texture or identity details." },
  codeformer: { emoji: "🛠️", name: "CodeFormer", line: "Generates restored face detail; the result may trade identity fidelity for a cleaner reconstruction." },
  restoreformer: { emoji: "🔎", name: "RestoreFormer", line: "Restores face details. Strong sharpening or changed texture can appear." },
  dmdnet: { emoji: "🪶", name: "DMDNet", line: "Uses face-set references when enough are available; otherwise it uses its general restoration path." },
};

const MASKS: Record<string, ModelCopy> = {
  none: { emoji: "😶", name: "None", line: "No learned occlusion mask. Recast still uses its face-shaped matte when compositing." },
  xseg_zero: { emoji: "💎", name: "XSeg Zero", line: "Averages two XSeg mask outputs to help keep hair, hands, or glasses in front of the face." },
  xseg: { emoji: "🕵️", name: "XSeg", line: "Uses one XSeg mask model. Results and processing time vary with the frame." },
  clip: { emoji: "💬", name: "CLIP", line: "A text prompt marks objects to keep. First use also downloads a separate ~351 MB CLIP base model to the local cache; the mask can miss or over-select objects." },
};

const SWAPPERS: Record<string, ModelCopy> = {
  hyperswap_zero: { emoji: "💎", name: "HyperSwap Zero", line: "Recast blends weights from three HyperSwap variants into one model. Likeness and speed depend on the source and hardware." },
  inswapper: { emoji: "🪪", name: "InSwapper", line: "Uses a 128-pixel-native model. This is not a quality ranking against the other swappers." },
  hyperswap: { emoji: "✨", name: "HyperSwap", line: "Uses the HyperSwap 1a 256-pixel model; it is also one source for HyperSwap Zero." },
  alphaface: { emoji: "🅰️", name: "AlphaFace", line: "Uses a 256-pixel-native model. No universal speed or likeness ranking is available." },
};

const copies = { enhancers: ENHANCERS, masks: MASKS, swappers: SWAPPERS };

function describe(kind: keyof typeof copies, id: string): ModelCopy {
  return copies[kind][id] ?? { emoji: "🧩", name: id, line: "" };
}

/** A model from the catalogue, with the copy that explains it. */
export type ModelCard = ModelInfo & ModelCopy;

export function modelCards(kind: keyof typeof copies, models: ModelInfo[]): ModelCard[] {
  return models.map((model) => ({ ...model, ...describe(kind, model.id) }));
}

export function badgeText(model: ModelInfo): string {
  if (model.id === "clip") {
    return model.installed ? "Mask ready · base model may download on first use" : `Downloads ${model.download_mb} MB mask + ~351 MB base model`;
  }
  if (model.installed) return "Ready";
  return `Downloads ${model.download_mb} MB the first time`;
}

export type QuickLookId = "fast" | "balanced" | "best";

export const QUICK_LOOKS: {
  id: QuickLookId;
  emoji: string;
  label: string;
  description: string;
  patch: Partial<SwapOptions>;
  matches: (o: SwapOptions) => boolean;
}[] = [
  {
    id: "fast",
    emoji: "⚡",
    label: "Fast",
    description: "Requests 128 detail · no enhancer · 1 pass. Only 128-native swappers can use the smaller crop; 256-native swappers stay at 256.",
    patch: { resolution: 128, enhancer: "none", swap_steps: 1 },
    matches: (o) => o.resolution === 128 && o.enhancer === "none" && o.swap_steps === 1,
  },
  {
    id: "balanced",
    emoji: "⚖️",
    label: "Balanced",
    description: "256 detail · GPEN Zero · 1 pass. A middle setting; restoration can change texture.",
    patch: { resolution: 256, enhancer: "gpen_zero", enhancer_blend: 1, swap_steps: 1 },
    matches: (o) => o.resolution === 256 && o.enhancer === "gpen_zero" && o.enhancer_blend === 1 && o.swap_steps === 1,
  },
  {
    id: "best",
    emoji: "💎",
    label: "More detail",
    description: "512 detail · GPEN Zero · 2 passes. More processing; the result still depends on the source and models.",
    patch: { resolution: 512, enhancer: "gpen_zero", enhancer_blend: 1, swap_steps: 2 },
    matches: (o) => o.resolution === 512 && o.enhancer === "gpen_zero" && o.enhancer_blend === 1 && o.swap_steps === 2,
  },
];

export const RESOLUTIONS: { value: SwapOptions["resolution"]; label: string; word: string; hint: string }[] = [
  { value: 128, label: "128", word: "lighter", hint: "128 — lower crop detail with 128-native swappers; 256-native swappers use their 256px minimum" },
  { value: 256, label: "256", word: "balanced", hint: "256 — a middle setting for detail and processing" },
  { value: 512, label: "512", word: "more detail", hint: "512 — more processing; output detail still depends on the source and model" },
];

export const NO_FACE_OPTIONS: { value: SwapOptions["no_face"]; label: string; hint: string }[] = [
  { value: "keep", label: "Keep the original frame", hint: "Leave frames without a face exactly as they are." },
  { value: "retry_rotated", label: "Try the frame turned sideways", hint: "Turn the frame to look for a face; if there is still none, keep the original." },
  { value: "skip", label: "Remove the frame", hint: "Skip removes frames without a face from the video, so the clip can jump." },
  { value: "skip_if_other_person", label: "Remove frames of other people", hint: "Drop frames that only show someone else; frames with nobody stay." },
  { value: "repeat_last", label: "Repeat the last swap", hint: "Briefly hold the last swapped frame where no face is found, then show the original." },
];

export const CODEC_LINES: Record<SwapOptions["video_codec"], string> = {
  libx264: "H.264 on the processor. Broad support; encoding can take longer.",
  libx265: "H.265 on the processor. Can reduce file size; encoding can take longer and player support varies.",
  h264_nvenc: "H.264 hardware encoding when available, with CPU fallback. Broad support, but not every device is identical.",
  hevc_nvenc: "H.265 hardware encoding when available, with CPU fallback. Often smaller; older players may not support it.",
  "libvpx-vp9": "VP9 on the processor. Useful for web playback; encoding can take longer and support varies.",
};

export const CODEC_NAMES: Record<SwapOptions["video_codec"], string> = {
  libx264: "H.264 on the processor",
  libx265: "H.265 (smaller files)",
  h264_nvenc: "H.264 on the graphics card",
  hevc_nvenc: "H.265 on the graphics card",
  "libvpx-vp9": "VP9 (for the web)",
};
