import type { Catalogue, SwapOptions } from "../api/types";
import { modelCards } from "../controls/modelInfo";

/** Bytes as a short, friendly size: 0 KB, 5.3 MB, 1.9 GB, 457 GB. */
export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 KB";
  const units = ["B", "KB", "MB", "GB", "TB"];
  const step = Math.min(units.length - 1, Math.floor(Math.log(bytes) / Math.log(1024)));
  const value = bytes / 1024 ** step;
  return `${step === 0 || value >= 100 ? Math.round(value) : value.toFixed(1)} ${units[step]}`;
}

/** One line about a set of swap options: detail, enhancer and mask. */
export function summariseOptions(options: SwapOptions, catalogue: Catalogue | null): string {
  const name = (kind: "enhancers" | "masks", id: string) => {
    const models = catalogue?.[kind];
    return models ? (modelCards(kind, models).find((card) => card.id === id)?.name ?? id) : id;
  };
  const enhancer = options.enhancer === "none" ? "no enhancer" : name("enhancers", options.enhancer);
  const mask = options.mask === "none" ? "no mask" : `${name("masks", options.mask)} mask`;
  return `${options.resolution} px · ${enhancer} · ${mask}${options.steady_video ? " · Steady video" : ""}`;
}

export function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

export const commitTime = (date: string) => new Date(date).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
