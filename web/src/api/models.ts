import { ApiError } from "./client";
import type { ModelKind, ModelsState } from "./types";

async function requestModels(url: string, method: "GET" | "POST" | "DELETE"): Promise<ModelsState> {
  let response: Response;
  try {
    response = await fetch(url, { method });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new ApiError("Recast's engine is not answering. Is it still running?", 0);
  }
  if (response.ok) return response.json() as Promise<ModelsState>;
  const detail = await response.json().then((body) => body?.detail, () => null);
  const message = typeof detail === "string" ? detail : Array.isArray(detail) ? detail[0]?.msg : null;
  throw new ApiError(message ?? `Something went wrong (${response.status})`, response.status);
}

const modelUrl = (kind: ModelKind, id: string) =>
  `/api/models/${encodeURIComponent(kind)}/${encodeURIComponent(id)}`;

export const modelsApi = {
  list: () => requestModels("/api/models", "GET"),
  download: (kind: ModelKind, id: string) => requestModels(`${modelUrl(kind, id)}/download`, "POST"),
  stop: (kind: ModelKind, id: string) => requestModels(`${modelUrl(kind, id)}/download`, "DELETE"),
  remove: (kind: ModelKind, id: string) => requestModels(modelUrl(kind, id), "DELETE"),
  clean: () => requestModels("/api/models/clean", "POST"),
};
