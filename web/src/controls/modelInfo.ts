// Plain-language copy for the models the server can offer. Ids come from the catalogue.
import type { ModelInfo, SwapOptions } from "../api/types";

export type ModelCopy = { emoji: string; name: string; line: string };

const ENHANCERS: Record<string, ModelCopy> = {
  none: { emoji: "🪞", name: "None", line: "The raw swap, fastest." },
  gpen_zero: { emoji: "💎", name: "GPEN Zero", line: "GPEN 256 and 1024 in one: quick on small faces, finest on close-ups, and true to the swap." },
  gpen_256: { emoji: "⚡", name: "GPEN 256", line: "The fastest. Fine for small faces, soft in close-ups." },
  gpen: { emoji: "🌿", name: "GPEN 512", line: "Crisp, with stronger contrast than GPEN Zero." },
  gpen_1024: { emoji: "🔬", name: "GPEN 1024", line: "The most skin detail, for close-ups." },
  gfpgan: { emoji: "🧼", name: "GFPGAN", line: "Smooth and clean." },
  codeformer: { emoji: "🛠️", name: "CodeFormer", line: "Rebuilds badly damaged or blurry faces." },
  restoreformer: { emoji: "🔎", name: "RestoreFormer", line: "Strong detail, can look sharpened." },
  dmdnet: { emoji: "🪶", name: "DMDNet", line: "Gentle, follows the original closely." },
};

const MASKS: Record<string, ModelCopy> = {
  none: { emoji: "😶", name: "None", line: "Whole face." },
  xseg_zero: { emoji: "💎", name: "XSeg Zero", line: "Finds what covers the face (hands, hair, glasses). Two XSeg models that check each other, with a cleaner edge." },
  xseg: { emoji: "🕵️", name: "XSeg", line: "One of the two models inside XSeg Zero, a little quicker." },
  clip: { emoji: "💬", name: "CLIP", line: "You describe in words what to keep, separated by commas." },
};

const SWAPPERS: Record<string, ModelCopy> = {
  hyperswap_zero: { emoji: "💎", name: "HyperSwap Zero", line: "Recast's own blend of three HyperSwap models: a closer likeness and a cleaner picture, just as fast." },
  inswapper: { emoji: "🪪", name: "InSwapper", line: "Closest likeness to the source face." },
  hyperswap: { emoji: "✨", name: "HyperSwap", line: "One of the three models inside HyperSwap Zero." },
  alphaface: { emoji: "🅰️", name: "AlphaFace", line: "Strong likeness at 256 px, slower." },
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
  if (model.installed) return "Ready";
  return `Downloads ${model.download_mb} MB the first time`;
}

export type QuickLookId = "fast" | "balanced" | "best";

export const QUICK_LOOKS: {
  id: QuickLookId;
  emoji: string;
  label: string;
  patch: Partial<SwapOptions>;
  matches: (o: SwapOptions) => boolean;
}[] = [
  {
    id: "fast",
    emoji: "⚡",
    label: "Fast",
    patch: { resolution: 128, enhancer: "none", swap_steps: 1 },
    matches: (o) => o.resolution === 128 && o.enhancer === "none" && o.swap_steps === 1,
  },
  {
    id: "balanced",
    emoji: "⚖️",
    label: "Balanced",
    patch: { resolution: 256, enhancer: "gpen_zero", enhancer_blend: 0.8, swap_steps: 1 },
    matches: (o) => o.resolution === 256 && o.enhancer === "gpen_zero" && o.enhancer_blend === 0.8 && o.swap_steps === 1,
  },
  {
    id: "best",
    emoji: "💎",
    label: "Best",
    patch: { resolution: 512, enhancer: "gpen_zero", enhancer_blend: 1, swap_steps: 2 },
    matches: (o) => o.resolution === 512 && o.enhancer === "gpen_zero" && o.enhancer_blend === 1 && o.swap_steps === 2,
  },
];

export const RESOLUTIONS: { value: SwapOptions["resolution"]; label: string; word: string; hint: string }[] = [
  { value: 128, label: "128", word: "fast", hint: "128 — fastest, least detail" },
  { value: 256, label: "256", word: "balanced", hint: "256 — balanced detail and speed" },
  { value: 512, label: "512", word: "sharpest", hint: "512 — sharpest, slowest" },
];

export const NO_FACE_OPTIONS: { value: SwapOptions["no_face"]; label: string; hint: string }[] = [
  { value: "keep", label: "Keep the original frame", hint: "Leave frames without a face exactly as they are." },
  { value: "retry_rotated", label: "Try the frame turned sideways", hint: "Turn the frame to look for a face; if there is still none, keep the original." },
  { value: "skip", label: "Remove the frame", hint: "Skip removes frames without a face from the video, so the clip can jump." },
  { value: "skip_if_other_person", label: "Remove frames of other people", hint: "Drop frames that only show someone else; frames with nobody stay." },
  { value: "repeat_last", label: "Repeat the last swap", hint: "Briefly hold the last swapped frame where no face is found, then show the original." },
];

export const CODEC_LINES: Record<SwapOptions["video_codec"], string> = {
  libx264: "Made on the processor. Keeps the most grain.",
  libx265: "Smaller files.",
  h264_nvenc: "Made on the graphics card, fast. Plays everywhere.",
  hevc_nvenc: "Made on the graphics card, smaller files.",
  "libvpx-vp9": "For the web.",
};

export const CODEC_NAMES: Record<SwapOptions["video_codec"], string> = {
  libx264: "H.264 on the processor",
  libx265: "H.265 (smaller files)",
  h264_nvenc: "H.264 on the graphics card",
  hevc_nvenc: "H.265 on the graphics card",
  "libvpx-vp9": "VP9 (for the web)",
};
