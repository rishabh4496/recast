import { useEffect, useRef, useState } from "react";
import { frameUrl } from "../api/client";

const DEFAULT_WIDTH = 160;
const MAX_CONCURRENT = 2; // each one makes the server decode a video frame
const MAX_CACHE = 260;
const MAX_FAILURES = 260;
const FAILURE_TTL_MS = 20_000;

export type ThumbRequestOptions = {
  width?: number;
  priority?: number;
  onLoad: (url: string | null) => void;
};

type Job = {
  key: string;
  targetId: string;
  frame: number;
  width: number;
  priority: number;
  listeners: Set<(url: string | null) => void>;
  controller: AbortController | null;
  aborted: boolean;
  inFlight: boolean;
};

const cache = new Map<string, string>();
const failures = new Map<string, number>();
const jobs = new Map<string, Job>();
const queue: Job[] = [];
let activeCount = 0;

function normalizeFrame(frame: number): number {
  return Math.max(0, Math.round(frame));
}

function normalizeWidth(width?: number): number {
  return Math.max(16, Math.round(width ?? DEFAULT_WIDTH));
}

function thumbKey(targetId: string, frame: number, width: number): string {
  return `${targetId}:${frame}:${width}`;
}

function touchLru(key: string, url: string): string {
  cache.delete(key);
  cache.set(key, url);
  return url;
}

function storeLru(key: string, url: string): void {
  const existing = cache.get(key);
  if (existing && existing !== url) URL.revokeObjectURL(existing);
  cache.delete(key);
  cache.set(key, url);
  while (cache.size > MAX_CACHE) {
    const oldest = cache.keys().next().value;
    if (oldest === undefined) break;
    const oldUrl = cache.get(oldest);
    cache.delete(oldest);
    if (oldUrl) URL.revokeObjectURL(oldUrl);
  }
}

function isFailed(key: string): boolean {
  const expiresAt = failures.get(key);
  if (expiresAt === undefined) return false;
  if (Date.now() >= expiresAt) {
    failures.delete(key);
    return false;
  }
  return true;
}

function markFailed(key: string): void {
  failures.delete(key);
  failures.set(key, Date.now() + FAILURE_TTL_MS);
  while (failures.size > MAX_FAILURES) {
    const oldest = failures.keys().next().value;
    if (oldest === undefined) break;
    failures.delete(oldest);
  }
}

function removeFromQueue(job: Job): void {
  const index = queue.indexOf(job);
  if (index !== -1) queue.splice(index, 1);
}

function cancelJob(job: Job): void {
  if (job.aborted) return;
  job.aborted = true;
  if (jobs.get(job.key) === job) jobs.delete(job.key);
  if (job.inFlight) job.controller?.abort();
  else removeFromQueue(job);
}

function notifyListeners(listeners: Set<(url: string | null) => void>, url: string | null): void {
  for (const listener of [...listeners]) listener(url);
}

function takeNextJob(): Job | null {
  if (queue.length === 0) return null;
  let bestIndex = 0;
  let bestPriority = queue[0].priority;
  for (let i = 1; i < queue.length; i++) {
    if (queue[i].priority < bestPriority) {
      bestPriority = queue[i].priority;
      bestIndex = i;
    }
  }
  return queue.splice(bestIndex, 1)[0];
}

function pump(): void {
  while (activeCount < MAX_CONCURRENT) {
    const job = takeNextJob();
    if (!job) return;
    if (job.aborted || job.listeners.size === 0) {
      cancelJob(job);
      continue;
    }

    const controller = new AbortController();
    job.controller = controller;
    job.inFlight = true;
    activeCount++;

    const url = frameUrl(job.targetId, job.frame, job.width);
    fetch(url, { signal: controller.signal })
      .then((res) => {
        if (!res.ok) throw new Error(`Frame request failed (${res.status})`);
        return res.blob();
      })
      .then((blob) => {
        if (job.aborted || controller.signal.aborted) return;
        if (blob.size === 0) throw new Error("Empty thumbnail response");
        const objectUrl = URL.createObjectURL(blob);
        if (job.listeners.size === 0) {
          URL.revokeObjectURL(objectUrl);
          return;
        }
        failures.delete(job.key);
        storeLru(job.key, objectUrl);
        if (jobs.get(job.key) === job) jobs.delete(job.key);
        const listeners = job.listeners;
        notifyListeners(listeners, objectUrl);
      })
      .catch((error: unknown) => {
        if (job.aborted || controller.signal.aborted) return;
        if (error instanceof DOMException && error.name === "AbortError") return;
        markFailed(job.key);
        if (jobs.get(job.key) === job) jobs.delete(job.key);
        notifyListeners(job.listeners, null);
      })
      .finally(() => {
        activeCount--;
        if (jobs.get(job.key) === job) jobs.delete(job.key);
        pump();
      });
  }
}

export function getCachedThumb(targetId: string, frame: number, width = DEFAULT_WIDTH): string | null {
  const key = thumbKey(targetId, normalizeFrame(frame), normalizeWidth(width));
  const hit = cache.get(key);
  return hit ? touchLru(key, hit) : null;
}

export function requestThumb(
  targetId: string,
  frame: number,
  opts?: ThumbRequestOptions,
): () => void {
  const f = normalizeFrame(frame);
  const w = normalizeWidth(opts?.width);
  const priority = opts?.priority ?? 0;
  const onLoad = opts?.onLoad;
  const key = thumbKey(targetId, f, w);

  let active = true;
  const cached = cache.get(key);
  if (cached) {
    touchLru(key, cached);
    if (onLoad) {
      queueMicrotask(() => {
        if (active) onLoad(cached);
      });
    }
    return () => {
      active = false;
    };
  }

  if (isFailed(key)) {
    if (onLoad) {
      queueMicrotask(() => {
        if (active) onLoad(null);
      });
    }
    return () => {
      active = false;
    };
  }

  const listener = onLoad ?? (() => {});
  let job = jobs.get(key);
  if (job && !job.aborted) {
    job.priority = Math.min(job.priority, priority);
    job.listeners.add(listener);
  } else {
    job = {
      key,
      targetId,
      frame: f,
      width: w,
      priority,
      listeners: new Set([listener]),
      controller: null,
      aborted: false,
      inFlight: false,
    };
    jobs.set(key, job);
    queue.push(job);
    pump();
  }

  const boundJob = job;
  return () => {
    if (!active) return;
    active = false;
    boundJob.listeners.delete(listener);
    if (boundJob.listeners.size === 0) cancelJob(boundJob);
  };
}

/** Aborts queued or in-flight thumbnail seeks for `targetId` outside `keepFrames`. */
export function pruneTargetThumbs(targetId: string, keepFrames: Set<number>): void {
  const preserveUrgent = keepFrames.size > 0;
  for (const job of [...jobs.values()]) {
    if (job.targetId !== targetId) continue;
    if (keepFrames.has(job.frame)) continue;
    // Keep active hover-preview seeks alive while zooming/panning the filmstrip.
    if (preserveUrgent && job.priority < 0) continue;
    cancelJob(job);
  }
}

export function useThumb(
  targetId: string | null,
  frame: number | null,
  opts?: { width?: number; priority?: number },
): { url: string | null; loading: boolean } {
  const f = frame !== null ? normalizeFrame(frame) : null;
  const w = normalizeWidth(opts?.width);
  const priority = opts?.priority ?? -1000;
  const priorityRef = useRef(priority);
  priorityRef.current = priority;
  const key = targetId !== null && f !== null ? thumbKey(targetId, f, w) : null;
  const cached = targetId !== null && f !== null ? getCachedThumb(targetId, f, w) : null;
  const [result, setResult] = useState<{ key: string; url: string | null } | null>(null);

  useEffect(() => {
    if (targetId === null || f === null || key === null || cached !== null) return;
    if (isFailed(key)) {
      setResult({ key, url: null });
      return;
    }
    return requestThumb(targetId, f, {
      width: w,
      priority: priorityRef.current,
      onLoad: (url) => setResult({ key, url }),
    });
  }, [targetId, f, w, key, cached]);

  if (key === null) return { url: null, loading: false };
  if (cached !== null) return { url: cached, loading: false };
  if (result !== null && result.key === key && result.url === null) return { url: null, loading: false };
  if (isFailed(key)) return { url: null, loading: false };
  return { url: null, loading: true };
}
