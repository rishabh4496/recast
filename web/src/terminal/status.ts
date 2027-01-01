import type { ConvertJob, EditJob, EngineInfo, Job, ModelsState, UpdateStatus } from "../api/types";
import { formatBytes } from "../settings/format";

/** The one line of the terminal bar. `progress`: 0 to 1, "busy" when nobody knows how far it is, null for no bar. */
export type StatusLine = { tone: "ok" | "busy" | "wait" | "bad"; text: string; progress: number | "busy" | null; speed: string };

/** A restart that was asked for. `down`: the connection has been lost since. */
export type Outage = { kind: "restart" | "reset"; since: number; down: boolean; late: boolean };
const STARTS_WITHIN = 20_000;    // the server should have gone away by then
const BACK_WITHIN = 120_000;     // and be back by then, with its models loading

/** Where a restart is now. `done`: it is over, well or not. */
export function followOutage(outage: Outage, connected: boolean, now: number): { outage: Outage | null; done: "back" | "ignored" | null } {
  if (outage.down) {
    if (connected) return { outage: null, done: "back" };
    const late = now - outage.since > BACK_WITHIN;
    return { outage: late === outage.late ? outage : { ...outage, late }, done: null };
  }
  if (!connected) return { outage: { ...outage, down: true }, done: null };
  return now - outage.since > STARTS_WITHIN ? { outage: null, done: "ignored" } : { outage, done: null };
}

export type StatusInput = {
  connected: boolean; everConnected: boolean; outage: Outage | null; working: string | null; // label of a launcher action
  engine: EngineInfo; job: Job | null; waiting: number; paused: boolean;
  models: ModelsState | null; update: UpdateStatus | null; edits: EditJob[]; converts: ConvertJob[];
};

const share = (value: number) => (Number.isFinite(value) ? Math.min(1, Math.max(0, value)) : 0);
const clock = (seconds: number) => {
  const total = Math.max(0, Math.round(seconds)), hours = Math.floor(total / 3600), minutes = Math.floor(total / 60) % 60;
  return hours ? `${hours} h ${minutes} min` : total >= 60 ? `${minutes} min ${total % 60} s` : `${total} s`;
};
const names = (items: string[]) => (items.length > 1 ? `${items[0]} and ${items.length - 1} more` : items[0] ?? "");

export function describe(now: StatusInput): StatusLine {
  const { outage, engine, job } = now;
  if (outage) {
    const what = outage.kind === "reset" ? "Resetting" : "Restarting";
    return outage.late
      ? { tone: "bad", text: "Recast has not come back. Close the Recast app and open it again.", progress: null, speed: "" }
      : { tone: "wait", text: `${what} Recast…`, progress: "busy", speed: "" };
  }
  if (!now.connected) {
    return { tone: "wait", text: now.everConnected ? "Recast is not answering. Reconnecting…" : "Connecting to Recast…", progress: "busy", speed: "" };
  }
  if (job) {
    const title = names(job.items.map((item) => item.name)) || job.targets[0] || "Swap";
    const left = job.seconds_left != null && Number.isFinite(job.seconds_left) ? ` · ${clock(job.seconds_left)} left` : "";
    const stage = job.stages?.find((item) => item.state === "running")?.label;
    return {
      tone: "busy", text: `${stage ?? "Swapping"}: ${title}${left}`, progress: job.total > 0 || job.progress > 0 ? share(job.progress) : "busy",
      speed: job.fps > 0 ? `${job.fps.toFixed(1)} fps` : "",
    };
  }
  const downloads = (now.models?.models ?? []).flatMap((model) => (model.download ? [model.download] : []));
  const active = downloads.filter((item) => item.state === "downloading");
  if (downloads.length) {
    const total = active.reduce((sum, item) => sum + item.total, 0), done = active.reduce((sum, item) => sum + item.done, 0);
    const speed = active.reduce((sum, item) => sum + item.speed, 0);
    const building = !active.length && downloads.some((item) => item.state === "building");
    return {
      tone: "busy",
      text: building ? "Preparing a model for your graphics card"
        : `Downloading ${downloads.length === 1 ? "a model" : `${downloads.length} models`}${total ? ` · ${formatBytes(done)} of ${formatBytes(total)}` : ""}`,
      progress: total ? share(done / total) : "busy", speed: speed > 0 ? `${formatBytes(speed)}/s` : "",
    };
  }
  if (now.working) return { tone: "busy", text: `${now.working}…`, progress: "busy", speed: "" };
  if (engine.state === "error") return { tone: "bad", text: engine.message || "The engine has a problem", progress: null, speed: "" };
  if (engine.state === "starting") return { tone: "wait", text: engine.message || "Starting the engine", progress: "busy", speed: "" };
  if (now.update?.download.state === "downloading") {
    const { done, total } = now.update.download;
    return { tone: "busy", text: `Downloading the update${total ? ` · ${formatBytes(done)} of ${formatBytes(total)}` : ""}`, progress: total ? share(done / total) : "busy", speed: "" };
  }
  const convert = now.converts.find((item) => item.state === "running"), edit = now.edits.find((item) => item.state === "running");
  if (convert) return { tone: "busy", text: `Converting: ${convert.name}`, progress: share(convert.progress), speed: "" };
  if (edit) return { tone: "busy", text: `Making: ${edit.name}`, progress: share(edit.progress), speed: "" };
  if (now.waiting && now.paused) return { tone: "wait", text: `Paused · ${now.waiting} ${now.waiting === 1 ? "swap waits" : "swaps wait"}`, progress: null, speed: "" };
  return { tone: "ok", text: "Ready", progress: null, speed: "" };
}
