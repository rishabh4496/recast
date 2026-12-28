import type {
  About, Catalogue, EditJob, EditPart, EditRequest, Faceset, Job, JobRequest, Preset, Queue, Result, Selection, ServerEvent, ServerSettings, Source, Status, Storage,
  Paint, Sound, Target, TargetFace,
} from "./types";

export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

async function request(url: string, init?: RequestInit) {
  let response: Response;
  try {
    response = await fetch(url, init);
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new ApiError("Recast's engine is not answering. Is it still running?", 0);
  }
  if (response.ok) return response;
  const detail = await response.json().then((body) => body.detail, () => null);
  const message = typeof detail === "string" ? detail : Array.isArray(detail) ? detail[0]?.msg : null;
  throw new ApiError(message ?? `Something went wrong (${response.status})`, response.status);
}

const get = <T>(url: string) => request(url).then((r) => r.json() as Promise<T>);
const send = <T>(method: string, url: string, body?: unknown) =>
  request(url, body === undefined ? { method } : { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
    .then((r) => (r.status === 204 ? undefined : r.json()) as Promise<T>);
const upload = <T>(url: string, files: File[]) => {
  const body = new FormData();
  for (const file of files) body.append("files", file);
  return request(url, { method: "POST", body }).then((r) => r.json() as Promise<T>);
};

export const api = {
  status: () => get<Status>("/api/status"),
  options: () => get<Catalogue>("/api/options"),
  sources: () => get<Source[]>("/api/sources"),
  addSources: (files: File[]) => upload<Source[]>("/api/sources", files),
  orderSources: (ids: string[]) => send<Source[]>("PUT", "/api/sources/order", { ids }),
  deleteSource: (id: string) => send<void>("DELETE", `/api/sources/${id}`),
  targets: () => get<Target[]>("/api/targets"),
  frameTimes: (id: string) => get<number[] | null>(`/api/targets/${id}/times`),
  addTargets: (files: File[]) => upload<Target[]>("/api/targets", files),
  copyTarget: (id: string) => send<Target>("POST", `/api/targets/${id}/copy`),
  deleteTarget: (id: string) => send<void>("DELETE", `/api/targets/${id}`),
  findFaces: (id: string, frame: number) => send<TargetFace[]>("POST", `/api/targets/${id}/faces?frame=${frame}`),
  /** `measure` swaps the frame twice, so that `seconds` leaves out the time for loading the models. */
  preview: async (selection: Selection, target_id: string, frame: number, signal: AbortSignal, paint?: Paint[], measure = false) => {
    const response = await request("/api/preview", {
      method: "POST", headers: { "Content-Type": "application/json" }, signal,
      body: JSON.stringify({ ...selection, target_id, frame, ...(paint?.length ? { paint } : {}), ...(measure ? { measure } : {}) }),
    });
    return { blob: await response.blob(), seconds: Number(response.headers.get("X-Swap-Seconds")) };
  },
  jobs: () => get<Job[]>("/api/jobs"),
  /** All of the jobs are added, or none. */
  startJobs: (jobs: JobRequest[]) => send<Job[]>("POST", "/api/jobs/batch", { jobs }),
  retryJob: (id: string) => send<Job>("POST", `/api/jobs/${id}/retry`),
  /** Go on with a stopped or failed job after the frames that are done. */
  resumeJob: (id: string) => send<Job>("POST", `/api/jobs/${id}/resume`),
  forgetJob: (id: string) => send<void>("DELETE", `/api/jobs/${id}`),
  orderJobs: (ids: string[]) => send<Queue>("PUT", "/api/jobs/order", { ids }),
  pauseQueue: (paused: boolean) => send<Queue>("PUT", "/api/queue", { paused }),
  cancelJob: (id: string) => send<Job>("POST", `/api/jobs/${id}/cancel`),
  results: () => get<Result[]>("/api/results"),
  deleteResult: (name: string) => send<void>("DELETE", `/api/results/${encodeURIComponent(name)}`),
  deleteResults: () => send<void>("DELETE", "/api/results"),
  /** Puts a result among the photos and videos. */
  useResult: (name: string) => send<Target>("POST", `/api/results/${encodeURIComponent(name)}/use`),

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
  changeFaceset: (id: string, change: { name?: string; pictures?: string[] }) => send<Faceset>("PATCH", `/api/facesets/${id}`, change),
  deleteFaceset: (id: string) => send<void>("DELETE", `/api/facesets/${id}`),
  /** Adds the largest face of each picture; `skipped` names the files without a face. */
  addFacesetPictures: (id: string, files: File[]) =>
    upload<{ faceset: Faceset; added: number; skipped: string[] }>(`/api/facesets/${id}/pictures`, files),
  /** Adds a face that `findFaces` has found in a photo or video. */
  addFacesetFace: (id: string, target_id: string, face_id: string) => send<Faceset>("POST", `/api/facesets/${id}/faces`, { target_id, face_id }),
  deleteFacesetPicture: (id: string, picture: string) => send<Faceset>("DELETE", `/api/facesets/${id}/pictures/${picture}`),
  /** Puts the set among the source faces. */
  useFaceset: (id: string) => send<Source>("POST", `/api/facesets/${id}/use`),

  presets: () => get<Preset[]>("/api/presets"),
  addPreset: (preset: Omit<Preset, "id">) => send<Preset>("POST", "/api/presets", preset),
  changePreset: ({ id, ...preset }: Preset) => send<Preset>("PUT", `/api/presets/${id}`, preset),
  deletePreset: (id: string) => send<void>("DELETE", `/api/presets/${id}`),
  settings: () => get<ServerSettings>("/api/settings"),
  changeSettings: (patch: Partial<Omit<ServerSettings, "output_folder">>) => send<ServerSettings>("PATCH", "/api/settings", patch),
  storage: () => get<Storage>("/api/storage"),
  about: () => get<About>("/api/about"),
  openFolder: (what: "results" | "facesets" | "models") => send<void>("POST", `/api/open/${what}`),
};

/** One frame of a target as a JPEG; pass `width` for thumbnails. */
export const frameUrl = (targetId: string, frame: number, width?: number) =>
  `/api/targets/${targetId}/frames/${frame}${width ? `?width=${Math.round(width)}` : ""}`;
/** The set as a .fsz file, to download. */
export const facesetFileUrl = (id: string) => `/api/facesets/${id}/file`;
/** The original upload, for <video>. */
export const fileUrl = (targetId: string) => `/api/targets/${targetId}/file`;
export const soundUrl = (id: string) => `/api/editor/sounds/${id}/file`;
export const resultUrl = (name: string, download = false) =>
  `/api/results/${encodeURIComponent(name)}${download ? "?download=true" : ""}`;

/** Live events, reconnecting for as long as the page is open. */
export function listen(onEvent: (event: ServerEvent) => void, onConnection: (connected: boolean) => void) {
  let socket: WebSocket, timer = 0, closed = false;
  const connect = () => {
    socket = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api/events`);
    socket.onopen = () => onConnection(true);
    socket.onmessage = (message) => onEvent(JSON.parse(message.data));
    socket.onclose = () => {
      if (closed) return;
      onConnection(false);
      timer = window.setTimeout(connect, 1500);
    };
  };
  connect();
  return () => { closed = true; clearTimeout(timer); socket.close(); };
}
