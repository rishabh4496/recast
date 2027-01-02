import { useEffect, useMemo, useRef, useState, type DragEvent } from "react";
import { jobPreviewUrl, resultUrl } from "../api/client";
import type { Job } from "../api/types";
import { isStandaloneMode, runtimeCopy } from "../standalone-copy";
import { useStore } from "../store";
import { Button, Panel } from "../ui/ui";
import { isVideoFileName } from "../convert/helpers";
import { StageReportSummary, StageSteps } from "../jobs/StageSteps";
import { finalizingStatus, formatSwapTimeLeft, isFinalizingJob, useJobStale } from "../jobs/job-status";
import { Overnight } from "./Overnight";

const JOB_DRAG = "application/x-recast-batch-job";
const isResumable = (job: Job) => (job.state === "cancelled" || job.state === "error") && job.can_resume;
const keptPercent = (job: Job) => (job.total > 0 ? Math.min(100, Math.round((job.kept / job.total) * 100)) : 0);

/** Keeps non-queued jobs in place and fills queued slots strictly by waitingPosition (total order, no sort cycle). */
export function orderGroupJobs(jobs: readonly Job[], waitingPosition: ReadonlyMap<string, number>): Job[] {
  const orderedQueued = jobs
    .filter((job) => job.state === "queued")
    .sort((a, b) => (waitingPosition.get(a.id) ?? Number.MAX_SAFE_INTEGER) - (waitingPosition.get(b.id) ?? Number.MAX_SAFE_INTEGER));
  let cursor = 0;
  return jobs.map((job) => (job.state === "queued" ? orderedQueued[cursor++] : job));
}

function unfinishedReason(job: Job) {
  if (job.state === "cancelled") {
    return job.message === "Interrupted" || job.message === "Did not start yet" ? job.message : "Stopped";
  }
  return job.message || "Did not finish";
}

export function Queue() {
  const jobs = useStore((s) => s.jobs);
  const queue = useStore((s) => s.queue);
  const connected = useStore((s) => s.connected);
  const copy = runtimeCopy(useStore((s) => isStandaloneMode(s.engine)));
  const queueActionPending = useStore((s) => s.queueActionPending);
  const moveJob = useStore((s) => s.moveJob);
  const setPaused = useStore((s) => s.setPaused);
  const forgetJob = useStore((s) => s.forgetJob);
  const queued = useMemo(() => {
    const byId = new Map(jobs.filter((job) => job.state === "queued").map((job) => [job.id, job]));
    const ordered = queue.order.map((id) => byId.get(id)).filter((job): job is Job => Boolean(job));
    return [...ordered, ...[...byId.values()].filter((job) => !queue.order.includes(job.id)).sort((a, b) => a.created - b.created)];
  }, [jobs, queue.order]);
  const waitingPosition = useMemo(() => new Map(queued.map((job, index) => [job.id, index])), [queued]);
  const grouped = useMemo(() => {
    const groups = new Map<string, { title: string; jobs: Job[]; created: number }>();
    for (const job of jobs) {
      const key = job.batch ? `batch:${job.batch}` : `single:${job.id}`;
      const current = groups.get(key);
      if (current) current.jobs.push(job);
      else groups.set(key, { title: job.batch || "Single clip", jobs: [job], created: job.created });
    }
    // what is being swapped first, then what is waiting, then the newest finished ones
    const turn = (group: { jobs: Job[] }) => Math.min(...group.jobs.map((job) =>
      job.state === "running" ? -1 : job.state === "queued" ? waitingPosition.get(job.id) ?? 0 : Infinity));
    return [...groups.entries()].sort(([, a], [, b]) => (turn(a) === turn(b) ? b.created - a.created : turn(a) - turn(b)));
  }, [jobs, waitingPosition]);
  const running = useMemo(() => jobs.find((job) => job.state === "running") ?? null, [jobs]);
  const stale = useJobStale(running);
  const activeKey = running ? groupKey(running) : queued[0] ? groupKey(queued[0]) : null;
  const activeGroup = activeKey ? grouped.find(([key]) => key === activeKey)?.[1] ?? null : null;
  const doneCount = jobs.filter((job) => job.state === "done").length;
  const runningCount = jobs.filter((job) => job.state === "running").length;
  const waitingCount = queued.length;
  const totalFrames = activeGroup?.jobs.reduce((sum, job) => sum + job.total, 0) ?? 0;
  const doneFrames = activeGroup?.jobs.reduce((sum, job) => {
    const safeProgress = Number.isFinite(job.progress) ? Math.min(1, Math.max(0, job.progress)) : 0;
    return sum + (job.state === "done" ? job.total : job.state === "running" ? job.total * safeProgress : (job.state === "queued" || isResumable(job)) ? job.kept : 0);
  }, 0) ?? 0;
  const progress = totalFrames ? Math.min(1, doneFrames / totalFrames) : 0;
  const finalizing = running ? isFinalizingJob(running) : false;
  const eta = running && !finalizing ? running.seconds_left : null;
  const waitingFrames = activeGroup?.jobs.filter((job) => job.state === "queued").reduce((sum, job) => sum + Math.max(0, job.total - job.kept), 0) ?? 0;
  const etaSeconds = eta === null ? null : eta + (running?.fps ? waitingFrames / running.fps : 0);
  const pauseAfter = () => void setPaused(true);
  const pauseNow = () => void setPaused(true, true);
  const goOn = () => void setPaused(false);
  const stopping = running?.message === "Stopping";
  const stopped = queued.some((job) => job.message === "Paused");
  const pauseNote = queueActionPending === "pause-now" ? "Stopping the running clip and pausing the queue…"
    : queueActionPending === "pause-after" ? "The running clip will finish before the queue pauses…"
    : queueActionPending === "resume" ? "Resuming the queue…"
    : stopping ? "Stopping the running clip now. It keeps its finished frames and waits first in line."
    : stopped ? "The queue is paused. A stopped clip waits first in line and goes on from where it stopped."
    : running ? "The running clip will finish, then the queue waits. Waiting clips are paused."
    : "The queue is paused. Waiting clips stay where they are.";
  const clearFinished = () => {
    jobs.filter((job) => job.state === "done").forEach((job) => void forgetJob(job.id));
  };

  return (
    <Panel className="bat-queue">
      <header className="bat-section-head bat-queue-head">
        <div>
          <h2><span aria-hidden>🛰️</span> Queue</h2>
          <p>{runningCount} running · {waitingCount} waiting · {doneCount} finished</p>
        </div>
        <div className="bat-queue-tools">
          {queue.paused ? (
            <Button look="solid" emoji="▶️" disabled={Boolean(queueActionPending)} onClick={goOn}>
              {queueActionPending === "resume" ? "Resuming…" : "Go on"}
            </Button>
          ) : (running || waitingCount > 0) && (<>
            <Button look="soft" emoji="⏸️" onClick={pauseAfter} disabled={Boolean(queueActionPending)} title="The running clip finishes first, then the queue waits.">
              {queueActionPending === "pause-after" ? "Pausing after this clip…" : "Pause after this clip"}
            </Button>
            <Button look="ghost" emoji="⏹️" onClick={pauseNow} disabled={Boolean(queueActionPending) || running?.can_cancel === false}
              title={running?.can_cancel === false
                ? "The running clip is finishing, so it cannot be stopped now."
                : "The running clip stops at once. It keeps its finished frames and waits first in line."}>
              {queueActionPending === "pause-now" ? "Stopping clip…" : "Pause now"}
            </Button>
          </>)}
          {doneCount > 0 && <Button look="ghost" emoji="🧹" onClick={clearFinished}>Clear finished</Button>}
        </div>
      </header>
      {!queue.paused && running && <p className="bat-pause-help">After this clip: the running clip finishes first. Now: it stops at once, keeps its finished frames and goes on later.</p>}
      {(queue.paused || queueActionPending) && <p className="bat-pause-note" role="status">{pauseNote}</p>}
      {running && !connected ? (
        <p className="bat-job-stale is-offline" role="status">{copy.connectionLost}</p>
      ) : running && stale ? (
        <p className="bat-job-stale" role="status">{copy.jobStale}</p>
      ) : null}
      <Overnight />
      {activeGroup && (
        <section className="bat-batch-progress" aria-label="Running batch progress">
          <div className="bat-batch-progress-top">
            <strong>{activeGroup.title}</strong>
            <span>{Math.round(progress * 100)}% · {finalizing && running ? finalizingStatus(running)
              : formatSwapTimeLeft(etaSeconds, waitingFrames ? "Swap work estimate is being worked out" : "Waiting to start")}</span>
          </div>
          <div className="bat-progress-track" role="progressbar" aria-label="Batch progress" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(progress * 100)}>
            <span style={{ transform: `scaleX(${progress})` }} />
          </div>
          <p>{Math.round(doneFrames).toLocaleString()} of {totalFrames.toLocaleString()} frames across {activeGroup.jobs.length} {activeGroup.jobs.length === 1 ? "clip" : "clips"}</p>
        </section>
      )}
      {grouped.length ? (
        <div className="bat-job-groups">
          {grouped.map(([key, group]) => (
            <section key={key} className="bat-job-group" aria-label={`${group.title} jobs`}>
              <div className="bat-job-group-head">
                <h3>{group.title}</h3>
                <span>{group.jobs.filter((job) => job.state === "done").length} of {group.jobs.length} finished</span>
              </div>
              <ul className="bat-job-list">
                {orderGroupJobs(group.jobs, waitingPosition).map((job) => {
                  const position = queued.findIndex((item) => item.id === job.id);
                  return <JobRow key={job.id} job={job} position={position} queueLength={queued.length}
                    onMove={(to) => void moveJob(job.id, to)} />;
                })}
              </ul>
            </section>
          ))}
        </div>
      ) : (
        <div className="bat-queue-empty">
          <span aria-hidden>🛟</span>
          <strong>The queue is clear.</strong>
          <p>Start a batch and each clip will appear here.</p>
        </div>
      )}
    </Panel>
  );
}

function JobRow({ job, position, queueLength, onMove }: { job: Job; position: number; queueLength: number; onMove(to: number): void }) {
  const cancelJob = useStore((s) => s.cancelJob);
  const cancelPending = useStore((s) => Boolean(s.cancelPending[job.id]));
  const queueActionPending = useStore((s) => s.queueActionPending);
  const retryJob = useStore((s) => s.retryJob);
  const resumeJob = useStore((s) => s.resumeJob);
  const forgetJob = useStore((s) => s.forgetJob);
  const view = useStore((s) => s.view);
  const setPage = useStore((s) => s.setPage);
  const [armed, setArmed] = useState(false);
  const confirmTimer = useRef<number | null>(null);

  useEffect(() => () => { if (confirmTimer.current !== null) clearTimeout(confirmTimer.current); }, []);

  const resumable = isResumable(job);
  const percent = keptPercent(job);
  const finalizing = job.state === "running" && isFinalizingJob(job);
  const name = job.items[0]?.name ?? (job.targets.join(", ") || "Clip");
  const paused = job.state === "queued" && job.message === "Paused";
  const stateLabel = finalizing ? job.message === "Putting the partial video together" ? "Saving partial video" : "Finalizing"
    : resumable
    ? `Stopped at ${percent}%`
    : paused ? "Paused"
    : { running: "Running", queued: "Waiting", done: "Finished", error: "Needs retry", cancelled: "Stopped" }[job.state];
  const unit = job.total === 1 ? "frame" : "frames";
  const reason = resumable ? unfinishedReason(job) : job.message;
  const clearClick = () => {
    if (resumable && job.kept > 0 && !armed) {
      setArmed(true);
      confirmTimer.current = window.setTimeout(() => { setArmed(false); confirmTimer.current = null; }, 4000);
      return;
    }
    if (confirmTimer.current !== null) { clearTimeout(confirmTimer.current); confirmTimer.current = null; }
    setArmed(false);
    void forgetJob(job.id);
  };
  const reorder = (event: DragEvent<HTMLLIElement>) => {
    if (!event.dataTransfer.types.includes(JOB_DRAG)) return;
    event.preventDefault();
    const id = event.dataTransfer.getData(JOB_DRAG);
    if (!id || id === job.id || position < 0) return;
    const state = useStore.getState();
    if (state.jobs.some((item) => item.id === id && item.state === "queued")) void state.moveJob(id, position);
  };

  return (
    <li className="bat-job-row" data-state={job.state} draggable={job.state === "queued"}
      onDragStart={(event) => {
        if (job.state !== "queued") return;
        event.dataTransfer.setData(JOB_DRAG, job.id);
        event.dataTransfer.effectAllowed = "move";
      }}
      onDragOver={(event) => { if (job.state === "queued" && event.dataTransfer.types.includes(JOB_DRAG)) event.preventDefault(); }}
      onDrop={reorder}>
      <div className="bat-job-mark" aria-hidden>{job.state === "running" ? "⚡" : job.state === "queued" ? "⏳" : job.state === "done" ? "✨" : resumable ? "⏸️" : "⚠️"}</div>
      <div className="bat-job-main">
        <div className="bat-job-title"><strong title={name}>{name}</strong><span>{stateLabel}</span></div>
        {job.state === "running" ? (() => {
          const safeProgress = Number.isFinite(job.progress) ? Math.min(1, Math.max(0, job.progress)) : 0;
          const pct = Math.round(safeProgress * 100);
          return (
          <>
            <div className="bat-progress-track bat-clip-progress" role="progressbar" aria-label={`${name} progress`} aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct}>
              <span style={{ transform: `scaleX(${safeProgress})` }} />
            </div>
            <StageSteps stages={job.stages} current={job.stage} />
            <p className="bat-job-meta">{finalizing ? finalizingStatus(job) : `${pct}% · ${job.done.toLocaleString()} of ${job.total.toLocaleString()} ${unit}${job.fps > 0 ? ` · ${job.fps.toFixed(1)} frames/s` : ""}`}</p>
          </>
          );
        })() : job.state === "queued" ? (
          <p className="bat-job-meta">{paused && "Paused · "}{job.kept > 0
            ? `goes on at ${percent}% · ${Math.max(0, job.total - job.kept).toLocaleString()} ${Math.max(0, job.total - job.kept) === 1 ? "frame" : "frames"} left`
            : paused ? "starts again from the beginning" : `${job.total.toLocaleString()} ${unit} waiting`}</p>
        ) : resumable ? (
          <>
            <div className="bat-progress-track bat-clip-progress" role="progressbar" aria-label={`${name} progress`} aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent}>
              <span style={{ transform: `scaleX(${percent / 100})` }} />
            </div>
            <p className="bat-job-meta">{job.kept > 0 ? `${job.kept.toLocaleString()} of ${job.total.toLocaleString()} ${unit} done` : "Nothing finished yet"}</p>
            <StageSteps stages={job.stages} current={job.stage} />
            <p className={`bat-job-meta${job.state === "error" ? " bat-job-error" : ""}`}>{reason}</p>
          </>
        ) : job.state === "error" ? (
          <>
            <StageSteps stages={job.stages} current={job.stage} />
            <p className="bat-job-meta bat-job-error">{job.message}</p>
          </>
        ) : job.state === "done" ? (
          <>
            <StageSteps stages={job.stages} current={job.stage} />
            <p className="bat-job-meta">Finished in {duration(job.elapsed)}</p>
            <StageReportSummary report={job.report} />
          </>
        ) : (
          <p className="bat-job-meta">{job.message}</p>
        )}
        <div className="bat-job-actions">
          {job.state === "queued" && <>
            <Button look="ghost" disabled={position <= 0} emoji="⬆️" onClick={() => onMove(Math.max(0, position - 1))}>Move up</Button>
            <Button look="ghost" disabled={position < 0 || position >= queueLength - 1} emoji="⬇️" onClick={() => onMove(position + 1)}>Move down</Button>
            <Button look="ghost" emoji="⏹️" disabled={cancelPending} onClick={() => void cancelJob(job.id)}>
              {cancelPending ? "Cancelling…" : "Cancel"}
            </Button>
          </>}
          {job.state === "running" && <Button look="ghost" emoji="⏹️" disabled={finalizing || cancelPending || Boolean(queueActionPending) || job.can_cancel === false} onClick={() => void cancelJob(job.id)}>
            {finalizing && job.message === "Putting the partial video together" ? "Saving partial…"
              : cancelPending || queueActionPending === "pause-now" ? "Stopping…"
              : job.can_cancel === false ? "Finishing…" : "Cancel clip"}
          </Button>}
          {resumable && <>
            <Button look="solid" emoji="▶️" onClick={() => void resumeJob(job.id)}>Carry on</Button>
            <Button look="soft" emoji="🔁" onClick={() => void retryJob(job.id)}>Start over</Button>
            <Button look="ghost" emoji={armed ? "⚠️" : "🧹"} className={armed ? "bat-job-confirm-armed" : ""}
              aria-label={armed ? `Really clear ${name}?` : `Clear ${name}`} onClick={clearClick}>
              {armed ? "Really?" : "Clear"}
            </Button>
          </>}
          {!resumable && (job.state === "error" || job.state === "cancelled") && <>
            <Button look="soft" emoji="🔁" onClick={() => void retryJob(job.id)}>Retry</Button>
            <Button look="ghost" emoji="🧹" onClick={() => void forgetJob(job.id)}>Clear</Button>
          </>}
          {job.state === "done" && job.results.map((result, index) => (
            <span key={result} className="bat-result-actions" style={{ display: "contents" }}>
              <Button look="soft" emoji="🎬" onClick={() => { view(result); setPage("studio"); }}>
                Open result{job.results.length > 1 ? ` ${index + 1}` : ""} in studio
              </Button>
              {isVideoFileName(result) &&
                <Button look="ghost" onClick={() => useStore.getState().openInConverter("result", result)}>Compress</Button>}
            </span>
          ))}
        </div>
        <BatchJobPreview job={job} />
        {job.partial_result && <a className="bat-partial-link" href={resultUrl(job.partial_result)} target="_blank" rel="noreferrer">Open partial result</a>}
      </div>
    </li>
  );
}

function BatchJobPreview({ job }: { job: Job }) {
  const [loaded, setLoaded] = useState<{ jobId: string; version: number } | null>(null);
  if (isFinalizingJob(job) || !job.items.some((item) => item.kind === "video") || job.preview_frames <= 0) return null;
  const loadedVersion = loaded?.jobId === job.id ? loaded.version : null;
  const newer = loadedVersion !== null && job.preview_frames > loadedVersion;
  const load = () => setLoaded({ jobId: job.id, version: job.preview_frames });
  if (loadedVersion === null) {
    return (
      <div className="bat-job-preview">
        <Button look="soft" emoji="🎞️" onClick={load}>Preview progress ({job.preview_frames.toLocaleString()} frames)</Button>
      </div>
    );
  }
  return (
    <div className="bat-job-preview">
      <video key={`${job.id}-${loadedVersion}`} src={jobPreviewUrl(job.id, loadedVersion)} controls playsInline preload="metadata" />
      <p>{loadedVersion.toLocaleString()} processed frames in preview</p>
      {newer && <Button look="soft" emoji="🔄" onClick={load}>Refresh preview ({job.preview_frames.toLocaleString()} frames)</Button>}
      <Button look="ghost" onClick={() => setLoaded(null)}>Hide preview</Button>
    </div>
  );
}

function groupKey(job: Job) {
  return job.batch ? `batch:${job.batch}` : `single:${job.id}`;
}

function duration(seconds: number) {
  if (seconds < 60) return `${Math.round(seconds)} sec`;
  return `${Math.floor(seconds / 60)} min ${Math.round(seconds % 60)} sec`;
}
