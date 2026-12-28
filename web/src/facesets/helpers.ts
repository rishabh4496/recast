import { useState, type DragEvent } from "react";

export const isPicture = (file: File) => file.type.startsWith("image/");
export const isFaceset = (file: File) => file.name.toLowerCase().endsWith(".fsz");
export const isZip = (file: File) => file.name.toLowerCase().endsWith(".zip");
/** A .fsz face set, or a .zip with some of them. */
export const isImport = (file: File) => isFaceset(file) || isZip(file);
const isFileDrag = (event: DragEvent) => event.dataTransfer.types.includes("Files");

/** A drop zone for files. `over` is true while files hover it. */
export function useFileDrop(onFiles: (files: File[]) => void) {
  const [over, setOver] = useState(false);
  return {
    over,
    zone: {
      onDragOver(event: DragEvent) {
        if (!isFileDrag(event)) return;
        event.preventDefault();
        setOver(true);
      },
      onDragLeave(event: DragEvent) {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setOver(false);
      },
      onDrop(event: DragEvent) {
        if (!isFileDrag(event)) return;
        event.preventDefault();
        setOver(false);
        onFiles(Array.from(event.dataTransfer.files));
      },
    },
  };
}

const relative = new Intl.RelativeTimeFormat("en", { numeric: "auto" });
/** `seconds` is a Unix time, as the server sends it. */
export function ago(seconds: number) {
  const diff = seconds - Date.now() / 1000;
  for (const [unit, size] of [["day", 86400], ["hour", 3600], ["minute", 60]] as const) {
    if (Math.abs(diff) >= size) return relative.format(Math.round(diff / size), unit);
  }
  return "just now";
}

export const pictureCount = (count: number) => (count === 0 ? "No pictures yet" : count === 1 ? "1 picture" : `${count} pictures`);

/** What to say after pictures were added. Names the files without a face, as the server reports them. */
export function addedNote(answer: { added: number; skipped: string[] }) {
  const missing = answer.skipped.length ? ` No face found in ${answer.skipped.join(", ")}.` : "";
  if (!answer.added) return `No face found in these pictures.${missing} Try clearer photos with one face in view.`;
  return `Added ${answer.added} ${answer.added === 1 ? "picture" : "pictures"}.${missing} Only the largest face of each picture is taken.`;
}

// Which pictures of a set went into the studio, so a changed set can say that it must be added again.
const USED = "recast.facesetUsed";
const readUsed = (): Record<string, string[]> => {
  try {
    return JSON.parse(localStorage.getItem(USED) ?? "{}");
  } catch {
    return {};
  }
};
export const usedPictures = (id: string): string[] | null => readUsed()[id] ?? null;
export function markUsed(id: string, pictures: string[]) {
  try {
    localStorage.setItem(USED, JSON.stringify({ ...readUsed(), [id]: [...pictures].sort() }));
  } catch { /* private window */ }
}
