import type {
  FacesetCheck, FacesetImport, Me, Night, Pairing, PhoneAccess, ProblemScan, SharedFolder, SharedList,
  About, Catalogue, EditJob, EditPart, EditRequest, Faceset, Job, JobRequest, Preset, PreviewTimings, Queue, Result, Selection, ServerEvent, ServerSettings, Source, Status, Storage, SwapOptions,
  Paint, ProjectRecord, ProjectSummary, OpenedProject, Sound, Target, TargetFace, CaptureAnglesJob, CaptureAnglesResult, SwapAudit,
  BackupCheck, BackupJob, BackupPart, BackupResult, BackupSummary, SettingsPatch,
  ConvertCapabilities, ConvertEstimate, ConvertJob, ConvertRequest,
  UpdateHistory, UpdateStatus, Launcher, TerminalKey, TerminalLogFile,
} from "./types";

const PREVIEW_CLIENT_ID =
  typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
    ? crypto.randomUUID()
    : `${Date.now()}-${Math.random().toString(36).slice(2)}`;
const API_COMMAND_TIMEOUT_MS = 45_000;

export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

export function readableApiError(status: number, detail: unknown): string {
  if (status === 422 && Array.isArray(detail)) return "Please check your input and try again.";
  if (status >= 500) return "Recast hit a problem while handling that request. Try again.";
  const message = typeof detail === "string" ? detail : Array.isArray(detail) ? detail[0]?.msg : null;
  return typeof message === "string" ? message : `Something went wrong (${status})`;
}

async function request(url: string, init?: RequestInit) {
  let response: Response;
  try {
    response = await fetch(url, init);
  } catch (error) {
    if (error instanceof Error && error.name === "TimeoutError") {
      throw new ApiError("The request timed out after 45 seconds. Check the queue before trying again.", 0);
    }
    if (error instanceof Error && error.name === "AbortError") throw error;
    throw new ApiError("Recast's engine is not answering. Is it still running?", 0);
  }
  if (response.ok) return response;
  const detail = await response.json().then((body) => body?.detail, () => null);
  throw new ApiError(readableApiError(response.status, detail), response.status);
}

const get = <T>(url: string) => request(url).then((r) => r.json() as Promise<T>);
const send = <T>(method: string, url: string, body?: unknown, signal?: AbortSignal) =>
  request(url, body === undefined ? { method, signal } : { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), signal })
    .then((r) => (r.status === 204 ? undefined : r.json()) as Promise<T>);
const upload = <T>(url: string, files: File[]) => {
  const body = new FormData();
  for (const file of files) body.append("files", file);
  return request(url, { method: "POST", body }).then((r) => r.json() as Promise<T>);
};

export const FACESET_ANGLE_MAX_FRAMES = 24;
export const FACESET_ANGLE_LIMIT_SECONDS = 35;

/** True for a request or scan that was stopped on purpose (a signal, or the server's cancel). */
export function isAbortError(error: unknown): boolean {
  return typeof error === "object" && error !== null && (error as { name?: unknown }).name === "AbortError";
}

const ENGINE_BUSY_TEXT = "The engine is busy with a swap. Try again when it has finished.";
const CAPTURE_CANCELLED_TEXT = "Face-angle capture was cancelled.";

/** The words to show for a failed capture or scan; a busy engine (409) is spelled out. */
export function captureFailureText(error: unknown): string {
  if (error instanceof ApiError && error.status === 409) return ENGINE_BUSY_TEXT;
  return error instanceof Error ? error.message : String(error);
}

function captureClock(seconds: number) {
  const total = Math.max(0, Math.round(Number.isFinite(seconds) ? seconds : 0));
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
}

const CAPTURE_STAGE_LABELS: Record<string, string> = {
  prepare: "Preparing",
  scan: "Scanning frames",
  detect: "Finding faces",
  identify: "Matching the person",
  rank: "Ranking the views",
  save: "Saving views",
  complete: "Complete",
};

/** One line for the progress note: stage, message, frames, time, and time left when it means something. */
export function captureAnglesProgressText(job: CaptureAnglesJob) {
  const key = (job.stage ?? "").trim().toLowerCase().replace(/[\s-]+/g, "_").replace(/^detect_faces$/, "detect");
  const plainStage = job.stage?.trim().replace(/[_-]+/g, " ");
  const label = CAPTURE_STAGE_LABELS[key]
    ?? (plainStage ? plainStage.charAt(0).toUpperCase() + plainStage.slice(1) : "Capturing face angles");
  const message = job.message?.trim();
  const scanned = Math.max(0, Number.isFinite(job.scanned) ? job.scanned : 0);
  const total = Math.max(0, Number.isFinite(job.total) ? job.total : 0);
  const running = job.state === "queued" || job.state === "running";
  const parts = [`${label}${message && message.toLowerCase() !== label.toLowerCase() ? `: ${message}` : ""}`];
  if (key !== "prepare" && total > 0) parts.push(`${scanned} of ${total} frames`);
  if ((key === "scan" || key === "detect") && total > 0 && scanned < total) parts.push(`${total - scanned} frames to go`);
  parts.push(`${captureClock(job.elapsed)} elapsed`);
  if (running && key !== "prepare" && key !== "save") {
    parts.push(job.seconds_left == null || !Number.isFinite(job.seconds_left)
      ? "ETA calculating" : `about ${captureClock(job.seconds_left)} left`);
  }
  return parts.join(" · ");
}

/** Path of the scans of one set; `/cancel` follows a scan id. */
const captureJobPath = (id: string) => `/api/facesets/${encodeURIComponent(id)}/capture-angles`;

/** Asks the server to stop a scan. Best effort: the page does not wait for or show the answer. */
function stopCaptureJob(id: string, jobId: string) {
  void fetch(`${captureJobPath(id)}/${encodeURIComponent(jobId)}/cancel`, { method: "POST", keepalive: true }).catch(() => {});
}

const CAPTURE_POLL_MS = 500;
/** The longest the page keeps polling one scan before it gives up and asks the server to stop it. */
const CAPTURE_POLL_CAP_MS = 180_000;

const captureAbort = () => new DOMException(CAPTURE_CANCELLED_TEXT, "AbortError");

/** Waits between polls; rejects at once (and drops the timer) when the signal aborts. */
const capturePollDelay = (milliseconds: number, signal?: AbortSignal) => new Promise<void>((resolve, reject) => {
  if (signal?.aborted) { reject(captureAbort()); return; }
  let timer: ReturnType<typeof setTimeout> | undefined;
  const stop = () => { clearTimeout(timer); reject(captureAbort()); };
  timer = setTimeout(() => { signal?.removeEventListener("abort", stop); resolve(); }, milliseconds);
  signal?.addEventListener("abort", stop, { once: true });
});

export const api = {
  projects: () => get<ProjectSummary[]>("/api/projects"),
  createProject: (name: string, state: Record<string, unknown>) => send<ProjectRecord>("POST", "/api/projects", { name, state }),
  saveProject: (id: string, state: Record<string, unknown>, name?: string) =>
    send<ProjectRecord>("PUT", `/api/projects/${id}`, { state, ...(name ? { name } : {}) }),
  renameProject: (id: string, name: string) => send<ProjectRecord>("PATCH", `/api/projects/${id}`, { name }),
  deleteProject: (id: string) => send<void>("DELETE", `/api/projects/${id}`),
  openProject: (id: string) => send<OpenedProject>("POST", `/api/projects/${id}/open`),
  newProject: () => send<{ sources: Source[]; targets: Target[] }>("POST", "/api/projects/new"),
  session: () => get<{ state: Record<string, unknown> | null }>("/api/session"),
  saveSession: (state: Record<string, unknown>, flush = false) => {
    const body = JSON.stringify({ state });
    const bytes = new TextEncoder().encode(body).byteLength;
    return request("/api/session", { method: "PUT", headers: { "Content-Type": "application/json" }, body, keepalive: flush && bytes < 48 * 1024 })
      .then((response) => response.json() as Promise<{ ok: boolean }>);
  },
  status: () => get<Status>("/api/status"),
  swapAudits: (limit = 25) => get<SwapAudit[]>(`/api/audits?limit=${Math.max(0, Math.min(500, Math.trunc(limit)))}`),
  swapAudit: (id: string) => get<SwapAudit>(`/api/audits/${encodeURIComponent(id)}`),
  liveJobAudit: (id: string) => get<SwapAudit>(`/api/jobs/${encodeURIComponent(id)}/audit`),
  /** Saves the audit into Downloads on the computer that runs Recast, and shows it there. Not for phones. */
  exportSwapAudit: (id: string) => send<{ path: string; shown: boolean }>("POST", `/api/audits/${encodeURIComponent(id)}/export`),
  options: () => get<Catalogue>("/api/options"),
  sources: () => get<Source[]>("/api/sources"),
  addSources: (files: File[]) => upload<Source[]>("/api/sources", files),
  orderSources: (ids: string[]) => send<Source[]>("PUT", "/api/sources/order", { ids }),
  deleteSource: (id: string) => send<void>("DELETE", `/api/sources/${id}`),
  /** Saves a face of the cast, so that it is there again at every start. */
  keepSource: (id: string) => send<Faceset>("POST", `/api/sources/${id}/keep`),
  targets: () => get<Target[]>("/api/targets"),
  frameTimes: (id: string) => get<number[] | null>(`/api/targets/${id}/times`),
  addTargets: (files: File[]) => upload<Target[]>("/api/targets", files),
  copyTarget: (id: string) => send<Target>("POST", `/api/targets/${id}/copy`),
  deleteTarget: (id: string) => send<void>("DELETE", `/api/targets/${id}`),
  findFaces: (id: string, frame: number) => send<TargetFace[]>("POST", `/api/targets/${id}/faces?frame=${frame}`),
  /** `measure` swaps the frame twice, so that `seconds` leaves out the time for loading the models. */
  preview: async (selection: Selection, target_id: string, frame: number, signal: AbortSignal, paint?: Paint[], measure = false) => {
    const response = await request("/api/preview", {
      method: "POST", headers: { "Content-Type": "application/json", "X-Recast-Client": PREVIEW_CLIENT_ID }, signal,
      body: JSON.stringify({ ...selection, target_id, frame, ...(paint?.length ? { paint } : {}), ...(measure ? { measure } : {}) }),
    });
    const rawTimings = response.headers.get("X-Stage-Timings");
    let timings: PreviewTimings | null = null;
    if (rawTimings) {
      try {
        const value = JSON.parse(rawTimings) as Partial<PreviewTimings>;
        if ([value.setup, value.decode, value.engine, value.encode, value.other, value.total].every(Number.isFinite)
          && value.stages && Object.values(value.stages).every(Number.isFinite)) {
          timings = value as PreviewTimings;
        }
      } catch { /* older servers may omit or return an invalid timing header */ }
    }
    const rawSeconds = response.headers.get("X-Swap-Seconds");
    const parsedSeconds = rawSeconds?.trim() ? Number(rawSeconds) : Number.NaN;
    return { blob: await response.blob(), seconds: Number.isFinite(parsedSeconds) ? parsedSeconds : undefined, timings };
  },
  jobs: () => get<Job[]>("/api/jobs"),
  /** All of the jobs are added, or none. */
  startJobs: (jobs: JobRequest[]) => send<Job[]>("POST", "/api/jobs/batch", { jobs }, AbortSignal.timeout(API_COMMAND_TIMEOUT_MS)),
  retryJob: (id: string) => send<Job>("POST", `/api/jobs/${id}/retry`),
  /** Go on with a stopped or failed job after the frames that are done. */
  resumeJob: (id: string) => send<Job>("POST", `/api/jobs/${id}/resume`),
  forgetJob: (id: string) => send<void>("DELETE", `/api/jobs/${id}`),
  orderJobs: (ids: string[]) => send<Queue>("PUT", "/api/jobs/order", { ids }),
  /** `now` also stops the running job, which goes on where it was once the queue does. */
  pauseQueue: (paused: boolean, now = false) => send<Queue>("PUT", "/api/queue", { paused, now }, AbortSignal.timeout(API_COMMAND_TIMEOUT_MS)),
  /** The same as a draft job, in full quality. */
  fullJob: (id: string) => send<Job>("POST", `/api/jobs/${id}/full`),
  cancelJob: (id: string) => send<Job>("POST", `/api/jobs/${id}/cancel`, undefined, AbortSignal.timeout(API_COMMAND_TIMEOUT_MS)),
  results: () => get<Result[]>("/api/results"),
  deleteResult: (name: string) => send<void>("DELETE", `/api/results/${encodeURIComponent(name)}`),
  deleteResults: () => send<void>("DELETE", "/api/results"),
  /** Puts a result among the photos and videos. */
  useResult: (name: string) => send<Target>("POST", `/api/results/${encodeURIComponent(name)}/use`),

  convertCapabilities: () => get<ConvertCapabilities>("/api/convert/capabilities"),
  convertEstimate: (body: ConvertRequest, signal?: AbortSignal) => request("/api/convert/estimate", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), signal,
  }).then((r) => r.json() as Promise<ConvertEstimate>),
  convertJobs: () => get<ConvertJob[]>("/api/convert/jobs"),
  startConvert: (body: ConvertRequest) => send<ConvertJob>("POST", "/api/convert/jobs", body),
  cancelConvert: (id: string) => send<ConvertJob>("POST", `/api/convert/jobs/${encodeURIComponent(id)}/cancel`),
  deleteConvert: (id: string) => send<void>("DELETE", `/api/convert/jobs/${encodeURIComponent(id)}`),

  startEdit: (edit: EditRequest) => send<EditJob>("POST", "/api/edits", edit),
  cancelEdit: (id: string) => send<EditJob>("POST", `/api/edits/${id}/cancel`),
  addSounds: (files: File[]) => upload<Sound[]>("/api/editor/sounds", files),
  /** One frame with the turn and crop of its part. Only the answer to `to` is filled in. */
  saveFrame: (part: EditPart, frame: number, to: "photo" | "target" | "face") =>
    send<{ result?: string; target?: Target; sources?: Source[] }>("POST", "/api/editor/frame", { part, frame, to }),

  facesets: () => get<Faceset[]>("/api/facesets"),
  /** With `source_id` the set starts with the pictures of that face card. */
  addFaceset: (name: string, source_id?: string) => send<Faceset>("POST", "/api/facesets", { name, source_id }),
  importFacesets: (files: File[]) => upload<Faceset[]>("/api/facesets/import", files),
  /** `pictures`: the same ids in another order. */
  /** `pictures`: the same ids in another order. `tags` replace the old ones. */
  changeFaceset: (id: string, change: { name?: string; pictures?: string[]; favourite?: boolean; tags?: string[]; note?: string; in_cast?: boolean }) =>
    send<Faceset>("PATCH", `/api/facesets/${id}`, change),
  deleteFaceset: (id: string) => send<void>("DELETE", `/api/facesets/${id}`),
  /** Opens the folder of a face set on the computer that runs Recast. */
  openFacesetFolder: (id: string) => send<void>("POST", `/api/facesets/${id}/open`),
  /** Several .fsz files, or .zip files of them. A file that cannot be read is named in `failed`; the rest are made. */
  importFacesetFiles: (files: File[]) => upload<FacesetImport>("/api/facesets/import/many", files),
  /** One change to several sets. Answers with the whole list. */
  manyFacesets: (ids: string[], change: "delete" | "tag" | "untag" | "favourite" | "unfavourite", tag?: string) =>
    send<Faceset[]>("POST", "/api/facesets/many", { ids, do: change, tag }),
  /** A zip with one .fsz per set, to save. */
  exportFacesets: (ids: string[]) =>
    request("/api/facesets/export", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ids }) })
      .then((r) => r.blob()),
  copyFaceset: (id: string) => send<Faceset>("POST", `/api/facesets/${id}/copy`),
  /** Adds the pictures of the set `from`; that set stays. */
  mergeFaceset: (id: string, from: string) => send<Faceset>("POST", `/api/facesets/${id}/merge`, { from }),
  /** Adds the largest face of each picture; `skipped` names the files without a face. */
  addFacesetPictures: (id: string, files: File[]) =>
    upload<{ faceset: Faceset; added: number; skipped: string[] }>(`/api/facesets/${id}/pictures`, files),
  /** Adds a face that `findFaces` has found in a photo or video. */
  addFacesetFace: (id: string, target_id: string, face_id: string) => send<Faceset>("POST", `/api/facesets/${id}/faces`, { target_id, face_id }),
  /** Stops a running scan of angles. Answers with the job as the server now sees it. */
  cancelCaptureAngles: (id: string, jobId: string) =>
    send<CaptureAnglesJob>("POST", `${captureJobPath(id)}/${encodeURIComponent(jobId)}/cancel`),
  /**
   * Starts the scan and reports its progress until the result is ready. Aborting `signal` stops the polling and
   * asks the server to stop the scan, then throws an AbortError (see isAbortError). A scan the server cancelled throws
   * the same. A failed scan keeps the server's status (409: engine busy) on the ApiError.
   */
  captureFacesetAngles: async (
    id: string, target_id: string, face_id: string, onProgress?: (job: CaptureAnglesJob) => void, signal?: AbortSignal,
  ): Promise<CaptureAnglesResult> => {
    const path = captureJobPath(id);
    const started = Date.now();
    let jobId: string | null = null;
    try {
      const response = await request(path, {
        method: "POST", headers: { "Content-Type": "application/json" }, signal,
        body: JSON.stringify({ target_id, face_id, max_frames: FACESET_ANGLE_MAX_FRAMES }),
      });
      let job = await response.json() as CaptureAnglesJob;
      jobId = job.id;
      if (!signal?.aborted) onProgress?.(job);
      while (job.state === "queued" || job.state === "running") {
        if (Date.now() - started >= CAPTURE_POLL_CAP_MS) {
          stopCaptureJob(id, job.id);
          throw new ApiError("Face-angle capture took too long to respond.", 504);
        }
        await capturePollDelay(CAPTURE_POLL_MS, signal);
        job = await request(`${path}/${encodeURIComponent(job.id)}`, { signal }).then((r) => r.json() as Promise<CaptureAnglesJob>);
        if (!signal?.aborted) onProgress?.(job);
      }
      if (job.state === "cancelled") throw captureAbort();
      if (job.state === "error") {
        const status = job.error_status ?? 422;
        const fallback = status === 409 ? ENGINE_BUSY_TEXT : "Face-angle capture failed.";
        throw new ApiError(job.error?.trim() || job.message?.trim() || fallback, status);
      }
      if (job.state !== "done" || !job.result) {
        throw new ApiError(job.error?.trim() || "Face-angle capture finished without a result.", 500);
      }
      return job.result;
    } catch (error) {
      if (signal?.aborted || isAbortError(error)) {
        if (signal?.aborted && jobId) stopCaptureJob(id, jobId);
        throw captureAbort();
      }
      throw error;
    }
  },
  deleteFacesetPicture: (id: string, picture: string) => send<Faceset>("DELETE", `/api/facesets/${id}/pictures/${picture}`),
  /** Puts the set among the source faces. */
  useFaceset: (id: string) => send<Source>("POST", `/api/facesets/${id}/use`),

  checkFaceset: (id: string, signal?: AbortSignal) =>
    request(`/api/facesets/${id}/check`, { signal }).then((r) => r.json() as Promise<FacesetCheck>),

  /** Starts to look for bad frames; the answers come as events. */
  findProblems: (name: string) => send<ProblemScan>("POST", `/api/results/${encodeURIComponent(name)}/problems`),
  stopProblems: (name: string) => send<void>("DELETE", `/api/results/${encodeURIComponent(name)}/problems`),
  /** Swaps only these stretches again and puts them into a copy of the result. */
  redoProblems: (name: string, ranges: [number, number][], options: SwapOptions) =>
    send<Job>("POST", `/api/results/${encodeURIComponent(name)}/problems/redo`, { ranges, options }),

  night: () => get<Night>("/api/night"),
  changeNight: (patch: Partial<Pick<Night, "after" | "stop_at" | "stop_how" | "start_at" | "keep_awake">>) => send<Night>("PUT", "/api/night", patch),
  /** Calls off the countdown before sleep or shut down. */
  stayAwake: () => send<Night>("POST", "/api/night/cancel"),

  /** The terminal and the launcher menu. Only for the computer itself. */
  terminalKey: (key: TerminalKey) => send<{ ok: boolean; message: string | null }>("POST", "/api/terminal/key", { key }),
  terminalLogs: () => get<{ files: TerminalLogFile[] }>("/api/terminal/logs"),
  terminalLog: (name: string, tail = 2000) =>
    get<{ name: string; lines: string[] }>(`/api/terminal/logs/${encodeURIComponent(name)}?tail=${tail}`),
  launcher: () => get<Launcher>("/api/launcher"),
  launch: (id: string) => send<{ ok: boolean; message: string | null }>("POST", `/api/launcher/${encodeURIComponent(id)}`),
  me: () => get<Me>("/api/phone/me"),
  phones: () => get<PhoneAccess>("/api/phone"),
  switchPhones: (on: boolean) => send<PhoneAccess>("PUT", "/api/phone", { on }),
  /** A new code for one phone, good for a few minutes. `address`: one of PhoneAccess.addresses. */
  startPairing: (address?: string) => send<Pairing>("POST", "/api/phone/pairing", { address }),
  stopPairing: () => send<void>("DELETE", "/api/phone/pairing"),
  renamePhone: (id: string, name: string) => send<PhoneAccess>("PATCH", `/api/phone/devices/${id}`, { name }),
  removePhone: (id: string) => send<PhoneAccess>("DELETE", `/api/phone/devices/${id}`),
  /** On the phone: trade the code for access. The server answers with a cookie as well. */
  pair: (code: string, name: string) => send<{ token: string; device: { id: string; name: string } }>("POST", "/api/phone/pair", { code, name }),
  /** On the phone: give the access back. */
  unpair: () => send<void>("POST", "/api/phone/unpair"),

  sharedFolders: () => get<SharedFolder[]>("/api/shared"),
  /** Common folders that could be shared, for the computer itself. */
  shareIdeas: () => get<{ name: string; path: string }[]>("/api/shared/ideas"),
  /** Opens the folder window of Windows on the computer. Null when it was closed without a choice. */
  pickFolder: () => send<{ path: string | null }>("POST", "/api/shared/pick"),
  /** Chooses the results folder on the computer; does not save the setting until the user clicks Save. */
  pickOutputFolder: () => send<{ path: string | null }>("POST", "/api/output/pick"),
  shareFolder: (path: string) => send<SharedFolder[]>("POST", "/api/shared", { path }),
  unshareFolder: (id: string) => send<SharedFolder[]>("DELETE", `/api/shared/${id}`),
  sharedList: (id: string, path = "", offset = 0) => get<SharedList>(`/api/shared/${id}/list?${new URLSearchParams({ path, offset: String(offset) })}`),
  /** Puts a shared file among the photos and videos, or among the source faces. */
  openShared: (id: string, path: string, as: "target" | "source") =>
    send<{ target?: Target; sources?: Source[] }>("POST", `/api/shared/${id}/open`, { path, as }),

  presets: () => get<Preset[]>("/api/presets"),
  addPreset: (preset: Omit<Preset, "id">) => send<Preset>("POST", "/api/presets", preset),
  changePreset: ({ id, ...preset }: Preset) => send<Preset>("PUT", `/api/presets/${id}`, preset),
  deletePreset: (id: string) => send<void>("DELETE", `/api/presets/${id}`),
  settings: () => get<ServerSettings>("/api/settings"),
  changeSettings: (patch: SettingsPatch) => send<ServerSettings>("PATCH", "/api/settings", patch),
  installFaster: () => send<ServerSettings>("POST", "/api/faster/install"),
  removeFaster: () => send<ServerSettings>("POST", "/api/faster/remove"),
  storage: () => get<Storage>("/api/storage"),
  about: () => get<About>("/api/about"),
  updates: () => get<UpdateStatus>("/api/updates"),
  updateHistory: () => get<UpdateHistory>("/api/updates/history"),
  checkUpdates: () => send<UpdateStatus>("POST", "/api/updates/check"),
  downloadUpdate: () => send<UpdateStatus>("POST", "/api/updates/download"),
  installUpdate: () => send<{ started: boolean; filename: string }>("POST", "/api/updates/install"),
  openFolder: (what: "results" | "facesets" | "models") => send<void>("POST", `/api/open/${what}`),
  /** Backup and restore. What a backup would hold, then making one; the progress comes as events. */
  backupSummary: () => get<BackupSummary>("/api/backup"),
  makeBackup: (parts: BackupPart[]) => send<BackupJob>("POST", "/api/backup", { parts }),
  currentBackup: () => get<BackupJob | null>("/api/backup/current"),
  /** Stops a backup being made, or forgets a made backup or a checked file. */
  dropBackup: (id: string) => send<void>("DELETE", `/api/backup/${id}`),
  /** The file goes as the body, not as a form, so that a big one is not held in memory. */
  checkBackup: (file: File) =>
    request(`/api/backup/check?${new URLSearchParams({ name: file.name })}`, { method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: file })
      .then((r) => r.json() as Promise<BackupCheck>),
  restoreBackup: (id: string, body: { parts: BackupPart[]; existing: "keep" | "replace" | "both"; only?: string[] }) =>
    send<BackupResult>("POST", `/api/backup/${id}/restore`, body),
};

/** One frame of a target as a JPEG; pass `width` for thumbnails. */
export const frameUrl = (targetId: string, frame: number, width?: number) =>
  `/api/targets/${targetId}/frames/${frame}${width ? `?width=${Math.round(width)}` : ""}`;
/** The set as a .fsz file, to download. */
export const facesetFileUrl = (id: string) => `/api/facesets/${id}/file`;
/** A swap audit as a JSON file, to download. A link, so the phone app saves it like a face set. */
export const swapAuditFileUrl = (id: string) => `/api/audits/${encodeURIComponent(id)}/file`;
/** A backup that is ready, to download. */
export const backupFileUrl = (id: string) => `/api/backup/${id}/file`;
/** The original upload, for <video>. */
export const fileUrl = (targetId: string) => `/api/targets/${targetId}/file`;
export const soundUrl = (id: string) => `/api/editor/sounds/${id}/file`;
export const resultUrl = (name: string, download = false) =>
  `/api/results/${encodeURIComponent(name)}${download ? "?download=true" : ""}`;
/** A playable preview of the checkpointed frames of a running or paused video job. */
export const jobPreviewUrl = (id: string, version: number) =>
  `/api/jobs/${encodeURIComponent(id)}/preview?v=${Math.max(0, Math.floor(version))}`;

/** One frame of a result as a JPEG. */
export const resultFrameUrl = (name: string, frame: number, width?: number) =>
  `/api/results/${encodeURIComponent(name)}/frames/${frame}${width ? `?width=${Math.round(width)}` : ""}`;
/** A small picture of a shared file, or the file itself. */
export const sharedThumbUrl = (id: string, path: string) => `/api/shared/${id}/thumb?${new URLSearchParams({ path })}`;
export const sharedFileUrl = (id: string, path: string, download = false) =>
  `/api/shared/${id}/file?${new URLSearchParams({ path, ...(download ? { download: "true" } : {}) })}`;

export const terminalStreamUrl = (cols: number, rows: number) => `/api/terminal/stream?cols=${cols}&rows=${rows}`;

/** Live events, reconnecting for as long as the page is open. */
export function listen(onEvent: (event: ServerEvent) => void, onConnection: (connected: boolean) => void, onUnauthorized?: () => void) {
  let socket: WebSocket | null = null, timer = 0, closed = false;
  const connect = () => {
    if (closed) return;
    try {
      socket = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api/events`);
    } catch {
      onConnection(false);
      timer = window.setTimeout(connect, 1500);
      return;
    }
    socket.onopen = () => { if (!closed) onConnection(true); };
    socket.onmessage = (message) => {
      if (closed) return;
      let event: ServerEvent;
      try { event = JSON.parse(message.data) as ServerEvent; } catch { return; }
      onEvent(event);
    };
    socket.onclose = (event) => {
      if (closed) return;
      onConnection(false);
      if (event.code === 1008) { onUnauthorized?.(); return; }
      timer = window.setTimeout(connect, 1500);
    };
  };
  connect();
  return () => { closed = true; clearTimeout(timer); socket?.close(); };
}
