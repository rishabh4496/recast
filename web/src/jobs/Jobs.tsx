import { useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { jobPreviewUrl, resultUrl } from "../api/client";
import { stageLabel } from "../convert/helpers";
import type { Job, Result, Target } from "../api/types";
import { isStandaloneMode, runtimeCopy } from "../standalone-copy";
import { currentSelection, type Trim, useJobProgress, useStore, useTarget } from "../store";
import { Button, Panel } from "../ui/ui";
import { finalizingStatus, formatSwapTimeLeft, isFinalizingJob, newestUnfinishedFailure, useJobStale } from "./job-status";
import { AuditHistory } from "./AuditHistory";
import { StageReportSummary, StageSteps } from "./StageSteps";
import "./jobs.css";

type StoreState = ReturnType<typeof useStore.getState>;

export function Jobs() {
  return (
    <Panel className="job-panel">
      <div className="job-body">
        <Running />
        <Finalizing />
        <Converting />
        <Launch />
        <Queue />
        <Unfinished />
        <Failure />
        <Shelf />
        <AuditHistory />
      </div>
    </Panel>
  );
}

const isResumable = (job: Job) => (job.state === "cancelled" || job.state === "error") && job.can_resume;
const keptPercent = (job: Job) => (job.total > 0 ? Math.min(100, Math.round((job.kept / job.total) * 100)) : 0);
const jobNames = (job: Job) => job.targets.join(", ") || job.items.map((item) => item.name).join(", ") || "Clip";
const jobMark = (job: Job) => job.kind === "draft"
  ? <span className="job-kind" aria-label="Draft">Draft</span>
  : job.kind === "redo" ? <span className="job-kind" aria-label="Fix: swaps only the bad places again" title="Swaps only the bad places again">Fix</span> : null;

function arePhotos(job: Job, targets: Target[]) {
  if (job.items.length) return job.items.every((item) => item.kind === "image");
  return job.targets.length > 0 && job.targets.every((name) => targets.find((target) => target.name === name)?.kind === "image");
}

function unfinishedReason(job: Job) {
  if (job.state === "cancelled") {
    return job.message === "Interrupted" || job.message === "Did not start yet" ? job.message : "Stopped";
  }
  return job.message || "Did not finish";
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
  const running = useStore((s) => s.jobs.some((job) => job.state === "running"));
  const starting = useStore((s) => s.starting);
  const startJob = useStore((s) => s.startJob);
  const startDraft = useStore((s) => s.startDraft);

  const canStart = ready && missing === null && !starting;
  const facts = useMemo(
    () => (target?.kind === "video" && target.fps > 0 && trim ? describeTrim(target, trim) : null),
    [target, trim],
  );
  const label = target?.kind === "video" ? "Swap this video" : target?.kind === "image" ? "Swap this photo" : "Start the swap";
  const hint = starting ? "Starting your swap…" : missing ?? (running ? "Starts after this one" : facts ?? "Ready when you are");

  return (
    <div className={`job-launch-block${running ? " is-running" : ""}`}>
      <div className="job-launch-row">
        <Button look="solid" emoji="🚀" className="job-launch" disabled={!canStart} aria-describedby="job-launch-hint"
          onClick={() => void startJob("current")}>
          {starting ? "Starting…" : running ? "Queue another" : label}
        </Button>
        {target?.kind === "video" && (
          <Button className="job-draft" emoji="⚡" disabled={!canStart} aria-describedby="job-launch-hint"
            title="Half the size, no enhancer, much faster. Good for checking who gets which face."
            aria-label="Quick draft. Half the size, no enhancer, much faster. Good for checking who gets which face."
            onClick={() => void startDraft()}>
            {starting ? "Starting…" : "Quick draft"}
          </Button>
        )}
        {targetCount > 1 && (
          <Button emoji="🧺" disabled={!canStart} aria-describedby="job-launch-hint" onClick={() => void startJob("all")}>
            {starting ? "Starting…" : `Swap all ${targetCount}`}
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
  const jobId = useStore((s) => s.jobs.find((job) => job.state === "running")?.id ?? null);
  const job = useJobProgress(jobId);
  const stale = useJobStale(job);
  const connected = useStore((s) => s.connected);
  const copy = runtimeCopy(useStore((s) => isStandaloneMode(s.engine)));
  const targets = useStore((s) => s.targets);
  const cancelJob = useStore((s) => s.cancelJob);
  const setPaused = useStore((s) => s.setPaused);
  const cancelPending = useStore((s) => Boolean(jobId && s.cancelPending[jobId]));
  const queueActionPending = useStore((s) => s.queueActionPending);
  if (!job) return null;

  const progress = Number.isFinite(job.progress) ? Math.min(1, Math.max(0, job.progress)) : 0;
  const percent = Math.round(progress * 100);
  const photos = arePhotos(job, targets);
  const finalizing = isFinalizingJob(job);
  const stopping = job.message === "Stopping" || finalizing;
  const status = finalizing ? finalizingStatus(job)
    : !job.message || job.message === "Swapping" ? formatSwapTimeLeft(job.seconds_left) : job.message;
  return (
    <section className="job-running" aria-label="Swap in progress">
      <div className="job-running-top">
        <h3>{finalizing ? "Finishing your swap" : "Swap in progress"} <span aria-hidden>🪄</span> {jobMark(job)}</h3>
        <p className="job-percent">{finalizing ? "Finishing…" : `${percent}%`}</p>
      </div>
      <div className="job-bar" role="progressbar" aria-label="Swap progress" aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent}>
        <span className="job-bar-fill" style={{ "--progress": progress } as CSSProperties} />
      </div>
      <StageSteps stages={job.stages} current={job.stage} />
      <p className="job-stats">
        <span>{describeProgress(job, photos)}</span>
        {job.fps > 0 && <span><span aria-hidden>⚡</span> {job.fps.toFixed(1)} fps</span>}
      </p>
      <div className="job-running-foot">
        <span className="job-status">{queueActionPending === "pause-now" ? "Stopping this clip and pausing the queue…"
          : queueActionPending === "pause-after" ? "Pausing the queue after this clip…" : status}</span>
        <Button look="soft" emoji="⏹️" disabled={stopping || cancelPending || Boolean(queueActionPending) || job.can_cancel === false} onClick={() => void cancelJob(job.id)}>
          {finalizing && job.message === "Putting the partial video together" ? "Saving partial…"
            : cancelPending || job.message === "Stopping" || queueActionPending === "pause-now" ? "Stopping…"
            : job.can_cancel === false ? "Finishing…" : photos ? "Cancel" : "Stop"}
        </Button>
      </div>
      {!connected ? (
        <p className="job-stale is-offline" role="status">{copy.connectionLost}</p>
      ) : stale ? (
        <p className="job-stale" role="status">{copy.jobStale}</p>
      ) : null}
      {!photos && <Button look="ghost" onClick={() => void setPaused(true, true)} disabled={stopping || cancelPending || Boolean(queueActionPending) || job.can_cancel === false}
        title={job.can_cancel === false ? "The running clip is finishing, so it cannot be stopped now." : "Stops this clip and pauses the queue. It can continue later from its saved frames."}>
        {queueActionPending === "pause-now" ? "Stopping clip…" : "Pause queue now"}
      </Button>}
      <JobPreview job={job} />
    </section>
  );
}

function Finalizing() {
  const allJobs = useStore((s) => s.jobs);
  const jobs = useMemo(() => allJobs.filter((job) => job.state !== "running" && job.message === "Putting the partial video together"), [allJobs]);
  if (!jobs.length) return null;
  return (
    <section className="job-finalizing" role="status" aria-live="polite">
      <h3>Preparing partial video</h3>
      {jobs.map((job) => <p key={job.id}>{jobNames(job)}: Recast is combining the saved frames with the untouched part of the video.</p>)}
    </section>
  );
}

/** The conversion that follows a swap and takes the place of its result. */
function Converting() {
  const converts = useStore((s) => s.converts);
  const cancelConvert = useStore((s) => s.cancelConvert);
  const jobs = converts.filter((job) => job.replaces && (job.state === "queued" || job.state === "running"));
  if (!jobs.length) return null;
  return (
    <section className="job-section" aria-label="Converting your swap">
      <h3>Converting your swap</h3>
      <ul className="job-list">
        {jobs.map((job) => (
          <li key={job.id} className="job-row">
            <span aria-hidden>🗜️</span>
            <span className="job-row-text">
              <span className="job-row-name" title={job.name}>{job.name}</span>
              <span className="job-row-note" role="status">{stageLabel(job)} {job.state === "running" ? `${Math.round(job.progress * 100)}%` : ""}</span>
            </span>
            <Button look="ghost" aria-label={`Skip, keep ${job.name} unconverted`} onClick={() => void cancelConvert(job.id)}>Skip</Button>
          </li>
        ))}
      </ul>
    </section>
  );
}

/** Checkpoint preview. Loads only when the user asks, so a long swap does not re-mux a multi-GB file on every tick. */
function JobPreview({ job }: { job: Job }) {
  // Keeps the job id with the version so a different job never shows this one's preview.
  const [loaded, setLoaded] = useState<{ jobId: string; version: number } | null>(null);
  if (isFinalizingJob(job) || !job.items.some((item) => item.kind === "video") || job.preview_frames <= 0) return null;
  const loadedVersion = loaded?.jobId === job.id ? loaded.version : null;
  const newer = loadedVersion !== null && job.preview_frames > loadedVersion;
  const load = () => setLoaded({ jobId: job.id, version: job.preview_frames });
  if (loadedVersion === null) {
    return (
      <div className="job-preview">
        <Button look="soft" emoji="🎞️" onClick={load}>Preview progress ({job.preview_frames.toLocaleString()} frames)</Button>
      </div>
    );
  }
  return (
    <div className="job-preview">
      <video key={`${job.id}-${loadedVersion}`} src={jobPreviewUrl(job.id, loadedVersion)} controls playsInline preload="metadata" />
      <p>Preview: {loadedVersion.toLocaleString()} processed frames</p>
      {newer && <Button look="soft" emoji="🔄" onClick={load}>Refresh preview ({job.preview_frames.toLocaleString()} frames)</Button>}
      <Button look="ghost" onClick={() => setLoaded(null)}>Hide preview</Button>
    </div>
  );
}

function describeProgress(job: Job, photos: boolean) {
  if (photos && job.total === 1) return "Your picture is being swapped";
  const unit = photos ? "pictures" : job.total === 1 ? "frame" : "frames";
  return `${job.done.toLocaleString()} of ${job.total.toLocaleString()} ${unit}`;
}

function Queue() {
  const jobs = useStore((s) => s.jobs);
  const cancelJob = useStore((s) => s.cancelJob);
  const cancelPending = useStore((s) => s.cancelPending);
  const setPaused = useStore((s) => s.setPaused);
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
          const names = jobNames(job);
          const cancelling = Boolean(cancelPending[job.id]);
          return (
            <li key={job.id} className="job-row">
              <span aria-hidden>⏳</span>
              <span className="job-row-text">
                <span className="job-row-name" title={names}>{names}</span>
                {jobMark(job)}
                {job.kept > 0 && <span className="job-row-note">{job.message === "Paused" ? `Paused at ${keptPercent(job)}%` : `Goes on at ${keptPercent(job)}%`}</span>}
              </span>
              {job.message === "Paused" && <Button look="soft" onClick={() => void setPaused(false)}>Resume</Button>}
              <Button look="ghost" disabled={cancelling} aria-label={`Cancel ${names}`} onClick={() => void cancelJob(job.id)}>{cancelling ? "Cancelling…" : "Cancel"}</Button>
              {job.message === "Paused" && <JobPreview job={job} />}
            </li>
          );
        })}
      </ul>
    </section>
  );
}

function Unfinished() {
  const jobs = useStore((s) => s.jobs);
  const [showAll, setShowAll] = useState(false);
  const unfinished = useMemo(
    () => jobs.filter(isResumable).sort((a, b) => b.created - a.created),
    [jobs],
  );
  if (!unfinished.length) return null;

  const visible = showAll ? unfinished : unfinished.slice(0, 3);
  return (
    <section className="job-section" aria-labelledby="job-unfinished-title">
      <h3 id="job-unfinished-title">Unfinished</h3>
      <ul className="job-list">
        {visible.map((job) => <UnfinishedRow key={job.id} job={job} />)}
      </ul>
      {unfinished.length > 3 && (
        <Button look="ghost" className="job-unfinished-more" onClick={() => setShowAll((open) => !open)}>
          {showAll ? "Show fewer" : `Show all ${unfinished.length}`}
        </Button>
      )}
    </section>
  );
}

function UnfinishedRow({ job }: { job: Job }) {
  const resumeJob = useStore((s) => s.resumeJob);
  const forgetJob = useStore((s) => s.forgetJob);
  const [armed, setArmed] = useState(false);
  const timer = useRef<number | null>(null);

  useEffect(() => () => { if (timer.current !== null) clearTimeout(timer.current); }, []);

  const names = jobNames(job);
  const percent = keptPercent(job);
  const ratio = job.total > 0 ? Math.min(1, Math.max(0, job.kept / job.total)) : 0;
  const unit = job.total === 1 ? "frame" : "frames";
  const progressText = job.kept > 0
    ? `${percent}% done · ${job.kept.toLocaleString()} of ${job.total.toLocaleString()} ${unit}`
    : "Nothing finished yet";
  const reason = unfinishedReason(job);

  const onThrowAway = () => {
    if (job.kept > 0 && !armed) {
      setArmed(true);
      timer.current = window.setTimeout(() => { setArmed(false); timer.current = null; }, 4000);
      return;
    }
    if (timer.current !== null) { clearTimeout(timer.current); timer.current = null; }
    setArmed(false);
    void forgetJob(job.id);
  };

  return (
    <li className="job-unfinished">
      <div className="job-unfinished-title">
        <p className="job-unfinished-name" title={names}>{names}</p>
        {jobMark(job)}
      </div>
      <div className="job-bar job-bar-thin" role="progressbar" aria-label={`${names} progress`}
        aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent}>
        <span className="job-bar-fill job-bar-fill-static" style={{ "--progress": ratio } as CSSProperties} />
      </div>
      <p className="job-unfinished-meta">{progressText}</p>
      <StageSteps stages={job.stages} current={job.stage} />
      <p className={`job-unfinished-reason${job.state === "error" ? " is-error" : ""}`}>{reason}</p>
      <JobPreview job={job} />
      <div className="job-unfinished-actions">
        <Button look="solid" emoji="▶️" aria-label={`Carry on ${names}`} onClick={() => void resumeJob(job.id)}>Carry on</Button>
        {job.partial_result && <a className="job-partial-link" href={resultUrl(job.partial_result)} target="_blank" rel="noreferrer">Open partial result</a>}
        <Button look="ghost" emoji={armed ? "⚠️" : "🗑️"}
          className={armed ? "job-confirm-armed" : ""}
          aria-label={armed ? `Really throw away ${names}?` : `Throw away ${names}`}
          onClick={onThrowAway}>
          {armed ? "Really?" : "Throw away"}
        </Button>
      </div>
    </li>
  );
}

/** Shows the newest job only when it failed and is not already listed as unfinished. */
function Failure() {
  const jobs = useStore((s) => s.jobs);
  const latest = useMemo(() => newestUnfinishedFailure(jobs), [jobs]);
  if (!latest) return null;

  return (
    <section className="job-alert">
      <h3>That swap did not finish <span aria-hidden>⚠️</span></h3>
      <StageSteps stages={latest.stages} current={latest.stage} />
      <p>{latest.message}</p>
    </section>
  );
}

const relative = new Intl.RelativeTimeFormat("en", { numeric: "auto" });
const RELATIVE_UNITS: [Intl.RelativeTimeFormatUnit, number][] = [["day", 86400], ["hour", 3600], ["minute", 60]];

function Shelf() {
  const results = useStore((s) => s.results);
  const jobs = useStore((s) => s.jobs);
  const viewing = useStore((s) => s.viewing);
  const calm = useStore((s) => s.calm);
  const fullJob = useStore((s) => s.fullJob);
  const newest = useMemo(() => [...results].sort((a, b) => b.created - a.created), [results]);
  const [arrived, setArrived] = useState<string[]>([]);
  const previous = useRef<string[] | null>(null);
  const arrivedTimer = useRef<number | null>(null);

  useEffect(() => () => { if (arrivedTimer.current !== null) clearTimeout(arrivedTimer.current); }, []);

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
    if (arrivedTimer.current !== null) clearTimeout(arrivedTimer.current);
    arrivedTimer.current = window.setTimeout(() => { setArrived([]); arrivedTimer.current = null; }, 2500);
  }, [results]);

  if (!newest.length) return null; // the launch button already says what to do
  const draft = newest.find((result) => result.name === viewing && result.draft);
  const viewingJob = viewing ? jobs.find((job) => job.state === "done" && job.results.includes(viewing)) : undefined;
  const draftJob = draft && jobs.find((job) => job.kind === "draft" && job.state === "done" && job.results.includes(draft.name));
  const fullItems = jobs.filter((job) => job.kind === "swap" && (job.state === "queued" || job.state === "running")).flatMap((job) => job.items);
  const fullAlreadyQueued = Boolean(draftJob?.items.some((item) => fullItems.some((full) =>
    full.target_id === item.target_id && full.start === item.start && full.end === item.end)));
  return (
    <section aria-label={`Your swaps, ${newest.length} finished`}>
      <ul className="job-shelf">
        {newest.map((result) => (
          <ResultCard key={result.name} result={result} viewing={viewing === result.name}
            arrived={!calm && arrived.includes(result.name)} />
        ))}
      </ul>
      {viewingJob?.report && <StageReportSummary report={viewingJob.report} className="job-report" />}
      {draft && (draftJob
        ? fullAlreadyQueued
          ? <p className="job-draft-full-hint">Full quality is already queued or running.</p>
          : <Button className="job-draft-full" look="soft" emoji="🚀" onClick={() => void fullJob(draftJob.id)}>Swap in full quality</Button>
        : <p className="job-draft-full-hint">Start it again from the video.</p>)}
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
      <button type="button" aria-label={`${result.draft ? "Draft result. " : ""}Show ${result.name}`} aria-pressed={viewing} title={`${result.name}\n${timeAgo(result.created)}`}
        onClick={() => view(viewing ? null : result.name)}
        onPointerEnter={(event) => play(event.currentTarget.firstElementChild, true)} onPointerLeave={(event) => play(event.currentTarget.firstElementChild, false)}
        onFocus={(event) => play(event.currentTarget.firstElementChild, true)} onBlur={(event) => play(event.currentTarget.firstElementChild, false)}>
        {result.kind === "video" ? <video src={src} muted playsInline preload="metadata" /> : <img src={src} alt="" loading="lazy" />}
        {result.draft && <span className="job-result-badge" aria-label="Draft">Draft</span>}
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
