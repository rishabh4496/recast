import type { Faceset } from "../api/types";

export type SortKey = "changed" | "used" | "name" | "pictures" | "quality";
export const SORTS: { value: SortKey; label: string }[] = [
  { value: "changed", label: "Last changed" },
  { value: "used", label: "Last used" },
  { value: "name", label: "Name" },
  { value: "pictures", label: "Most pictures" },
  { value: "quality", label: "Best quality" },
];

export type Filters = { favourites: boolean; studio: boolean; needsWork: boolean; tags: string[] };
export const NO_FILTERS: Filters = { favourites: false, studio: false, needsWork: false, tags: [] };

/** Fewer pictures than this, or a picture check that is not good: the set needs work. */
const GOAL = 5;
export const needsWork = (set: Faceset) => set.pictures.length < GOAL || (set.quality !== null && set.quality.grade !== "good");

const byName = (a: Faceset, b: Faceset) => a.name.localeCompare(b.name, undefined, { sensitivity: "base" });
const compare: Record<SortKey, (a: Faceset, b: Faceset) => number> = {
  changed: (a, b) => b.updated - a.updated,
  used: (a, b) => b.used - a.used || byName(a, b),
  name: byName,
  pictures: (a, b) => b.pictures.length - a.pictures.length || byName(a, b),
  quality: (a, b) => (b.quality?.score ?? -1) - (a.quality?.score ?? -1) || byName(a, b),
};

/** The sets to show: every word of the search must be in the name, a tag or the note; then the filters; then the sort. */
export function shownSets(sets: Faceset[], inStudio: Set<string>, query: string, filters: Filters, sort: SortKey): Faceset[] {
  const words = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
  return sets
    .filter((set) => {
      if (filters.favourites && !set.favourite) return false;
      if (filters.studio && !inStudio.has(set.id)) return false;
      if (filters.needsWork && !needsWork(set)) return false;
      if (filters.tags.some((tag) => !set.tags.includes(tag))) return false;
      if (words.length === 0) return true;
      const text = [set.name, set.note, ...set.tags].join(" ").toLowerCase();
      return words.every((word) => text.includes(word));
    })
    .sort(compare[sort]);
}

/** Every tag in use, once each, in A to Z order. */
export function allTags(sets: Faceset[]) {
  const tags = new Map<string, string>();
  for (const set of sets) for (const tag of set.tags) if (!tags.has(tag.toLowerCase())) tags.set(tag.toLowerCase(), tag);
  return [...tags.values()].sort((a, b) => a.localeCompare(b, undefined, { sensitivity: "base" }));
}

/** A choice the page remembers on this computer. Unknown or missing values give the fallback. */
export function readChoice<T extends string>(key: string, allowed: readonly T[], fallback: T): T {
  try {
    const value = localStorage.getItem(key) as T | null;
    return value !== null && allowed.includes(value) ? value : fallback;
  } catch {
    return fallback;
  }
}
export function saveChoice(key: string, value: string) {
  try {
    localStorage.setItem(key, value);
  } catch { /* private window */ }
}

/** Saves a file that the page made, such as the zip of several sets. */
export function saveBlob(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  document.body.append(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
