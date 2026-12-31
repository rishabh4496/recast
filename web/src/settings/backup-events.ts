import type { BackupJob, ServerEvent } from "../api/types";

/** A reconnect hello carries the current backup job even if the ready event was missed. */
export function backupFromEvent(event: ServerEvent): BackupJob | null | undefined {
  if (event.type === "backup") return event.backup;
  if (event.type === "hello" && event.backup !== undefined) return event.backup;
  return undefined;
}
