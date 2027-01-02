import { useEffect, useRef, useState } from "react";
import type { Job } from "../api/types";

const FINALIZE_MESSAGES = new Set([
  "Putting the partial video together",
  "Finishing the result",
  "Putting it together",
  "Verifying the result",
]);

type FinalizationState = Pick<Job, "state" | "stage" | "can_cancel" | "message" | "total" | "done">;

/** Whether frame work has handed off to result assembly, verification, or publication. */
export function isFinalizingJob(job: FinalizationState): boolean {
  return job.state === "done" || job.stage === "finalize" || job.can_cancel === false
    || FINALIZE_MESSAGES.has(job.message) || (job.total > 0 && job.done >= job.total);
}

/** A useful label when the frame-based ETA no longer applies. */
export function finalizingStatus(job: Pick<Job, "message" | "stage">): string {
  const message = job.message.trim();
  if (message && message !== "Swapping" && message !== "Stopping") return message;
  return job.stage === "finalize" ? "Checking and saving the result" : "Finishing the result";
}

/** Job FPS is a swap-work estimate; scanning and finalization have their own duration. */
export function formatSwapTimeLeft(seconds: number | null, empty = "Working out the swap time"): string {
  if (seconds === null || !Number.isFinite(seconds)) return empty;
  if (seconds < 10) return "A few seconds of swap work left";
  if (seconds < 90) return `About ${Math.round(seconds)} seconds of swap work left`;
  if (seconds < 3600) return `About ${Math.round(seconds / 60)} min of swap work left`;
  return `About ${Math.round(seconds / 3600)} h of swap work left`;
}

/** Keep the newest non-resumable failure visible when newer jobs are queued or completed. */
export function newestUnfinishedFailure(jobs: readonly Job[]): Job | null {
  return jobs
    .filter((job) => job.state === "error" && !job.can_resume)
    .reduce<Job | null>((newest, job) => (!newest || job.created > newest.created ? job : newest), null);
}

export const JOB_STALE_AFTER_MS = 120_000;

export function isJobStale(lastUpdateAt: number, now = Date.now()): boolean {
  return now - lastUpdateAt >= JOB_STALE_AFTER_MS;
}

/** A connected server may still be alive while a running job has stopped reporting progress. */
export function useJobStale(job: Pick<Job, "id" | "state" | "message" | "done" | "stage"> & Partial<Pick<Job, "progress" | "preview_frames" | "stages">> | null): boolean {
  const lastUpdateAt = useRef(Date.now());
  const [now, setNow] = useState(Date.now());
  const [visible, setVisible] = useState(() => !document.hidden);
  const stageKey = job?.stages?.map((stage) => `${stage.id}:${stage.state}:${stage.progress}:${stage.detail}`).join("|") ?? "";
  const activity = job ? `${job.id}\0${job.state}\0${job.message}\0${job.done}\0${job.stage ?? ""}\0${job.progress ?? ""}\0${job.preview_frames ?? ""}\0${stageKey}` : "";

  useEffect(() => {
    lastUpdateAt.current = Date.now();
    setNow(lastUpdateAt.current);
  }, [activity]);
  useEffect(() => {
    const updateVisibility = () => setVisible(!document.hidden);
    document.addEventListener("visibilitychange", updateVisibility);
    return () => document.removeEventListener("visibilitychange", updateVisibility);
  }, []);
  useEffect(() => {
    setNow(Date.now());
    if (!visible || job?.state !== "running") return;
    const timer = window.setInterval(() => setNow(Date.now()), 5_000);
    return () => window.clearInterval(timer);
  }, [job?.state, visible]);

  return job?.state === "running" && isJobStale(lastUpdateAt.current, now);
}
