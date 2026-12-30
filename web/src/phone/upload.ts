import { ApiError } from "../api/client";

/** Sent on the window when an upload is refused because this phone is not paired (any more). */
export const UNAUTHORIZED_EVENT = "recast-unauthorized";

export type UploadTask<T> = {
  promise: Promise<T>;
  abort: () => void;
};

/** Upload files with XMLHttpRequest so phones show real progress bars. */
export function uploadWithProgress<T>(
  url: string,
  files: File[],
  onProgress: (ratio: number) => void,
): UploadTask<T> {
  const xhr = new XMLHttpRequest();
  const abort = () => xhr.abort();

  const promise = new Promise<T>((resolve, reject) => {
    const body = new FormData();
    for (const file of files) body.append("files", file);

    xhr.open("POST", url, true);
    xhr.responseType = "text";

    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && event.total > 0) {
        onProgress(Math.min(1, Math.max(0, event.loaded / event.total)));
      }
    };

    xhr.onload = () => {
      const text = xhr.responseText ?? "";
      let parsed: unknown = null;
      if (text) {
        try {
          parsed = JSON.parse(text);
        } catch {
          parsed = null;
        }
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        onProgress(1);
        resolve(parsed as T);
        return;
      }
      if (xhr.status === 401) window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
      const detail = parsed && typeof parsed === "object" && "detail" in parsed ? (parsed as { detail: unknown }).detail : null;
      const message = typeof detail === "string"
        ? detail
        : Array.isArray(detail) && typeof detail[0]?.msg === "string"
          ? detail[0].msg
          : `Something went wrong (${xhr.status})`;
      reject(new ApiError(message, xhr.status));
    };

    xhr.onerror = () => {
      reject(new ApiError("Recast's engine is not answering. Is it still running?", 0));
    };

    xhr.onabort = () => {
      reject(new DOMException("Upload cancelled", "AbortError"));
    };

    xhr.send(body);
  });

  return { promise, abort };
}
