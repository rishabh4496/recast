export type RecastAppBridge = {
  save?: (url: string, name: string) => void;
  share?: (url: string, name: string) => void;
  working?: (count: number) => void;
  disconnected?: () => void;
  manageUpdates?: () => void; // native Android updater; token stays in Android Keystore storage
  theme?: (dark: boolean) => void; // for the colour of the clock and battery icons
  uploaded?: (names: string) => void; // JSON list of file names the computer has received
  notUploaded?: (names: string) => void; // JSON list of file names that did not reach it
};

declare global {
  interface Window {
    RecastApp?: RecastAppBridge;
  }
}

export function bridge(): RecastAppBridge | undefined {
  return typeof window === "undefined" ? undefined : window.RecastApp;
}

export function absoluteUrl(url: string): string {
  try {
    return new URL(url, location.href).href;
  } catch {
    return url;
  }
}

export function canShareFiles(): boolean {
  if (typeof bridge()?.share === "function") return true;
  return typeof navigator !== "undefined" && typeof navigator.share === "function";
}

export function saveFile(url: string, name: string): boolean {
  const full = absoluteUrl(url);
  const native = bridge();
  if (typeof native?.save === "function") {
    native.save(full, name);
    return true;
  }
  const link = document.createElement("a");
  link.href = full;
  link.download = name;
  link.rel = "noopener";
  document.body.appendChild(link);
  link.click();
  link.remove();
  return true;
}

/** Shares through the Android app when present, otherwise Web Share API. Returns true when handed off. */
export async function shareFile(url: string, name: string, kind: "image" | "video" = "video"): Promise<"shared" | "cancelled" | "unavailable"> {
  const full = absoluteUrl(url);
  const native = bridge();
  if (typeof native?.share === "function") {
    native.share(full, name);
    return "shared";
  }
  if (typeof navigator === "undefined" || typeof navigator.share !== "function") return "unavailable";

  // Try attaching the actual file when the browser allows it (keeps sharing working on private home LANs).
  if (typeof navigator.canShare === "function") {
    try {
      const response = await fetch(full);
      if (response.ok) {
        const blob = await response.blob();
        const type = blob.type || (kind === "video" ? "video/mp4" : "image/png");
        const file = new File([blob], name, { type });
        if (navigator.canShare({ files: [file] })) {
          await navigator.share({ title: name, files: [file] });
          return "shared";
        }
      }
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") return "cancelled";
      // Fall through to sharing the link.
    }
  }

  try {
    await navigator.share({ title: name, url: full });
    return "shared";
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") return "cancelled";
    return "unavailable";
  }
}

/** Tells the Android app what became of files picked in the page: its camera captures are cache copies that the
 *  phone cannot open again, so it removes the ones that arrived and keeps the others to be sent again. */
export function reportUpload(files: File[], arrived: boolean): void {
  const native = bridge();
  try {
    native?.[arrived ? "uploaded" : "notUploaded"]?.(JSON.stringify(files.map((file) => file.name)));
  } catch { /* ignore host bridge errors */ }
}

export function reportWorking(count: number): void {
  const native = bridge();
  if (typeof native?.working === "function") {
    try {
      native.working(count);
    } catch { /* ignore host bridge errors */ }
  }
}

export function reportDisconnected(): void {
  const native = bridge();
  if (typeof native?.disconnected === "function") {
    try {
      native.disconnected();
    } catch { /* ignore host bridge errors */ }
  }
}
