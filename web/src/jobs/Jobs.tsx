import { useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { resultUrl } from "../api/client";
import type { Job, Result, Target } from "../api/types";
import { currentSelection, type Trim, useRunningJob, useStore, useTarget } from "../store";
import { Button, Panel } from "../ui/ui";
import "./jobs.css";

type StoreState = ReturnType<typeof useStore.getState>;

export function Jobs() {
  return (
    <Panel className="job-panel">
      <div className="job-body">
        <Running />
        <Launch />
        <Queue />
        <Failure />
        <Shelf />
      </div>
    </Panel>
  );
}

/** Why a swap cannot start yet, or null when it can. */
function whyNotReady(s: StoreState): string | null {
  if (!s.options) return "Loading the settings";
  if (!s.targets.length) return "Add a photo or video first";
  if (s.options.mode !== "selected" && !s.sourceId) return "Add a source face first";
  if (s.options.mode === "selected" && !Object.keys(s.assignments).length) return "Choose who gets which face first";
  if (s.engine.state !== "ready") return `The engine is not ready yet: ${s.engine.message}`;
  return null;
}

function Launch() {
  const ready = useStore((s) => currentSelection(s) !== null);
  const missing = useStore(whyNotReady);
  const targetCount = useStore((s) => s.targets.length);
  const trim = useStore((s) => (s.targetId ? s.trims[s.targetId] : undefined));
  const target = useTarget();
  const running = useRunningJob();
  const startJob = useStore((s) => s.startJob);

  const canStart = ready && missing === null;
  const facts = useMemo(
    () => (target?.kind === "video" && target.fps > 0 && trim ? describeTrim(target, trim) : null),
    [target, trim],
  );
  const label = target?.kind === "video" ? "Swap this video" : target?.kind === "image" ? "Swap this photo" : "Start the swap";
  const hint = missing ?? (running ? "Starts after this one" : facts ?? "Ready when you are");

  return (
    <div className={`job-launch-block${running ? " is-running" : ""}`}>
      <div className="job-launch-row">
        <Button look="solid" emoji="🚀" className="job-launch" disabled={!canStart} aria-describedby="job-launch-hint"
          onClick={() => void startJob("current")}>
          {running ? "Queue another" : label}
        </Button>
        {targetCount > 1 && (
          <Button emoji="🧺" disabled={!canStart} aria-describedby="job-launch-hint" onClick={() => void startJob("all")}>
            Swap all {targetCount}
          </Button>
        )}
      </div>
      <p id="job-launch-hint" className={`job-hint${canStart ? " is-ready" : ""}`}>
        <span aria-hidden>{canStart ? "✨" : "⚠️"}</span>
        <span>{hint}</span>
      </p>
    </div>
  );
}

function describeTrim(target: Target, [start, end]: Trim) {
  const frames = end - start;
  return `${(frames / target.fps).toFixed(1)} seconds (${frames} ${frames === 1 ? "frame" : "frames"}) will be swapped`;
}

function Running() {
  const job = useRunningJob();
  const targets = useStore((s) => s.targets);
  const cancelJob = useStore((s) => s.cancelJob);
  if (!job) return null;

  const percent = Math.round(job.progress * 100);
  const photos = job.targets.every((name) => targets.find((target) => target.name === name)?.kind === "image");
  const stopping = job.message === "Stopping";
  return (
    <section className="job-running" aria-label="Swap in progress">
      <div className="job-running-top">
        <h3>Swap in progress <span aria-hidden>🪄</span></h3>
        <p className="job-percent">{percent}%</p>
      </div>
      <div className="job-bar" role="progressbar" aria-label="Swap progress" aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent}>
        <span className="job-bar-fill" style={{ "--progress": job.progress } as CSSProperties} />
      </div>
      <p className="job-stats">
        <span>{describeProgress(job, photos)}</span>
        {job.fps > 0 && <span><span aria-hidden>⚡</span> {job.fps.toFixed(1)} fps</span>}
      </p>
      <div className="job-running-foot">
        <span className="job-status">{job.message === "Swapping" ? timeLeft(job.seconds_left) : job.message}</span>
        <Button look="soft" emoji="⏹️" disabled={stopping} onClick={() => void cancelJob(job.id)}>
          {stopping ? "Stopping" : "Cancel"}
        </Button>
      </div>
    </section>
  );
}

function describeProgress(job: Job, photos: boolean) {
  if (photos && job.total === 1) return "Your picture is being swapped";
  const unit = photos ? "pictures" : job.total === 1 ? "frame" : "frames";
  return `${job.done} of ${job.total} ${unit}`;
}

function timeLeft(seconds: number | null) {
  if (seconds === null) return "Working out the time left";
  if (seconds < 10) return "A few seconds left";
  if (seconds < 90) return `About ${Math.round(seconds)} seconds left`;
  if (seconds < 3600) return `About ${Math.round(seconds / 60)} min left`;
  return `About ${Math.round(seconds / 3600)} h left`;
}

function Queue() {
  const jobs = useStore((s) => s.jobs);
  const cancelJob = useStore((s) => s.cancelJob);
  const queued = useMemo(
    () => jobs.filter((job) => job.state === "queued").sort((a, b) => a.created - b.created),
    [jobs],
  );
  if (!queued.length) return null;

  return (
    <section className="job-section" aria-labelledby="job-queue-title">
      <h3 id="job-queue-title">Up next</h3>
      <ul className="job-list">
        {queued.map((job) => {
          const names = job.targets.join(", ");
          return (
            <li key={job.id} className="job-row">
              <span aria-hidden>⏳</span>
              <span className="job-row-text">{names}</span>
              <Button look="ghost" aria-label={`Cancel ${names}`} onClick={() => void cancelJob(job.id)}>Cancel</Button>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

/** Shows the newest job only when it failed, so an old failure does not linger. */
function Failure() {
  const jobs = useStore((s) => s.jobs);
  const latest = useMemo(
    () => jobs.reduce<Job | null>((newest, job) => (!newest || job.created > newest.created ? job : newest), null),
    [jobs],
  );
  if (latest?.state !== "error") return null;

  return (
    <section className="job-alert">
      <h3>That swap did not finish <span aria-hidden>⚠️</span></h3>
      <p>{latest.message}</p>
    </section>
  );
}

const relative = new Intl.RelativeTimeFormat("en", { numeric: "auto" });
const RELATIVE_UNITS: [Intl.RelativeTimeFormatUnit, number][] = [["day", 86400], ["hour", 3600], ["minute", 60]];

function Shelf() {
  const results = useStore((s) => s.results);
  const viewing = useStore((s) => s.viewing);
  const calm = useStore((s) => s.calm);
  const newest = useMemo(() => [...results].sort((a, b) => b.created - a.created), [results]);
  const [arrived, setArrived] = useState<string[]>([]);
  const previous = useRef<string[] | null>(null);

  useEffect(() => {
    const before = previous.current;
    previous.current = results.map((result) => result.name);
    if (!before) return;
    // Results that were already there when the page loaded are not new, so only recent ones celebrate.
    const now = Date.now() / 1000;
    const added = results
      .filter((result) => !before.includes(result.name) && now - result.created < 60)
      .map((result) => result.name);
    if (!added.length) return;
    setArrived(added);
    window.setTimeout(() => setArrived([]), 2500);
  }, [results]);

  if (!newest.length) return null; // the launch button already says what to do
  return (
    <section aria-label={`Your swaps, ${newest.length} finished`}>
      <ul className="job-shelf">
        {newest.map((result) => (
          <ResultCard key={result.name} result={result} viewing={viewing === result.name}
            arrived={!calm && arrived.includes(result.name)} />
        ))}
      </ul>
    </section>
  );
}

function ResultCard({ result, viewing, arrived }: { result: Result; viewing: boolean; arrived: boolean }) {
  const view = useStore((s) => s.view);
  const src = resultUrl(result.name);
  const play = (video: Element | null, on: boolean) => {
    if (!(video instanceof HTMLVideoElement)) return;
    if (on) video.play().catch(() => {}); // rejects when the pointer leaves first; harmless
    else { video.pause(); video.currentTime = 0; }
  };
  return (
    <li className={arrived ? "job-card is-new" : "job-card"}>
      <button type="button" aria-label={`Show ${result.name}`} aria-pressed={viewing} title={`${result.name}\n${timeAgo(result.created)}`}
        onClick={() => view(viewing ? null : result.name)}
        onPointerEnter={(event) => play(event.currentTarget.firstElementChild, true)} onPointerLeave={(event) => play(event.currentTarget.firstElementChild, false)}
        onFocus={(event) => play(event.currentTarget.firstElementChild, true)} onBlur={(event) => play(event.currentTarget.firstElementChild, false)}>
        {result.kind === "video" ? <video src={src} muted playsInline preload="metadata" /> : <img src={src} alt="" loading="lazy" />}
      </button>
    </li>
  );
}

/** `created` is seconds since the epoch, as the server sends it. */
function timeAgo(created: number) {
  const seconds = Date.now() / 1000 - created;
  const unit = RELATIVE_UNITS.find(([, size]) => seconds >= size);
  return unit ? relative.format(-Math.floor(seconds / unit[1]), unit[0]) : "just now";
}
