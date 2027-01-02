import type { InstallMode, UpdateOffer, UpdateStatus } from "../api/types";
import { formatBytes } from "../settings/format";

export const DISMISSED_UPDATE_KEY = "recast.dismissedUpdateVersion";

export function effectiveInstallMode(
  status: Pick<UpdateStatus, "install_mode"> | null | undefined,
): InstallMode {
  return status?.install_mode ?? "standalone";
}

export function canInstallInApp(
  status: Pick<UpdateStatus, "install_mode" | "can_install_in_app"> | null | undefined,
): boolean {
  if (typeof status?.can_install_in_app === "boolean") return status.can_install_in_app;
  return effectiveInstallMode(status) === "standalone";
}

export function shouldShowUpdateNotice(
  status: UpdateStatus | null | undefined,
  dismissedVersion: string | null,
): boolean {
  if (!status?.update) return false;
  const mode = effectiveInstallMode(status);
  if (mode !== "standalone" && mode !== "portable") return false;
  if (status.download.state === "downloading") return false;
  return dismissedVersion !== status.update.version;
}

export function formatUpdateMethod(method: UpdateOffer["method"]): string {
  if (method === "patch") return "Quick patch";
  if (method === "portable") return "Portable release";
  return "Full update";
}

/** The small installer, which downloads the rest itself and needs Recast closed. */
export function isOnlineInstaller(update: Pick<UpdateOffer, "executable">): boolean {
  return /^Recast-Online-Setup-/i.test(update.executable ?? "");
}

export function formatUpdateSummary(update: UpdateOffer): string {
  const method = isOnlineInstaller(update) ? "Online installer" : formatUpdateMethod(update.method);
  if (!Number.isFinite(update.size) || update.size <= 0) return method;
  return `${method} · ${formatBytes(update.size)}`;
}

/** Plain readable text for release notes, stripping common markdown markers. */
export function cleanNoteText(notes: string | null | undefined): string {
  if (!notes) return "";
  return notes
    .split(/\r?\n/)
    .map((raw) => raw
      .trim()
      .replace(/^(?:#{1,6}\s+|[>*\-+]\s+)/, "")
      .replace(/\*\*(.+?)\*\*/g, "$1")
      .replace(/__(.+?)__/g, "$1")
      .replace(/`([^`]+)`/g, "$1")
      .replace(/\*([^*]+)\*/g, "$1")
      .trim())
    .filter(Boolean)
    .join("\n");
}

/** First clean non-empty line of release notes for compact banner summaries. */
export function firstNoteLine(notes: string | null | undefined): string {
  return cleanNoteText(notes).split("\n")[0] ?? "";
}

export function readDismissedUpdateVersion(): string | null {
  try {
    return typeof sessionStorage !== "undefined" ? sessionStorage.getItem(DISMISSED_UPDATE_KEY) : null;
  } catch {
    return null;
  }
}

export function writeDismissedUpdateVersion(version: string | null): void {
  try {
    if (typeof sessionStorage === "undefined") return;
    if (version) sessionStorage.setItem(DISMISSED_UPDATE_KEY, version);
    else sessionStorage.removeItem(DISMISSED_UPDATE_KEY);
  } catch {
    /* private or unavailable session storage */
  }
}
