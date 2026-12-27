import type { Catalogue, Job, Result, Selection, ServerEvent, Source, Status, Target, TargetFace } from "./types";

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
  addTargets: (files: File[]) => upload<Target[]>("/api/targets", files),
  deleteTarget: (id: string) => send<void>("DELETE", `/api/targets/${id}`),
  findFaces: (id: string, frame: number) => send<TargetFace[]>("POST", `/api/targets/${id}/faces?frame=${frame}`),
  preview: async (selection: Selection, target_id: string, frame: number, signal: AbortSignal) => {
    const response = await request("/api/preview", {
      method: "POST", headers: { "Content-Type": "application/json" }, signal,
      body: JSON.stringify({ ...selection, target_id, frame }),
    });
    return { blob: await response.blob(), seconds: Number(response.headers.get("X-Swap-Seconds")) };
  },
  jobs: () => get<Job[]>("/api/jobs"),
  startJob: (selection: Selection, targets: { target_id: string; start: number; end: number }[]) =>
    send<Job>("POST", "/api/jobs", { ...selection, targets }),
  cancelJob: (id: string) => send<Job>("POST", `/api/jobs/${id}/cancel`),
  results: () => get<Result[]>("/api/results"),
  deleteResult: (name: string) => send<void>("DELETE", `/api/results/${encodeURIComponent(name)}`),
};

/** One frame of a target as a JPEG; pass `width` for thumbnails. */
export const frameUrl = (targetId: string, frame: number, width?: number) =>
  `/api/targets/${targetId}/frames/${frame}${width ? `?width=${Math.round(width)}` : ""}`;
/** The original upload, for <video>. */
export const fileUrl = (targetId: string) => `/api/targets/${targetId}/file`;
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
