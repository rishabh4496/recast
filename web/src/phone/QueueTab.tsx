import { useMemo, useState, type CSSProperties } from "react";
import { jobPreviewUrl, resultUrl } from "../api/client";
import type { Job, Night } from "../api/types";
import { useRunningJob, useStore } from "../store";
import { Button, Segmented, Toggle } from "../ui/ui";
import { AuditHistory } from "../jobs/AuditHistory";
import { StageReportSummary, StageSteps } from "../jobs/StageSteps";
import { ConfirmSheet } from "./ConfirmSheet";
import { clockInputToEpoch, epochToClockInput, timeLeft } from "./format";

const isResumable = (job: Job) => (job.state === "cancelled" || job.state === "error") && job.can_resume;
const keptPct = (job: Job) => (job.total > 0 ? Math.min(100, Math.round((job.kept / job.total) * 100)) : 0);
const jobTitle = (job: Job) => job.items[0]?.name ?? (job.targets.join(", ") || "Clip");

function reasonText(job: Job): string {
  if (job.state === "cancelled") {
    return job.message === "Interrupted" || job.message === "Did not start yet" ? job.message : "Stopped";
  }
  return job.message || "Did not finish";
}

export function QueueTab({ onOpenSwap }: { onOpenSwap: () => void }) {
  const jobs = useStore((s) => s.jobs);
  const queue = useStore((s) => s.queue);
  const cancelPending = useStore((s) => s.cancelPending);
  const queueActionPending = useStore((s) => s.queueActionPending);
  const night = useStore((s) => s.night);
  const running = useRunningJob();

  const cancelJob = useStore((s) => s.cancelJob);
  const moveJob = useStore((s) => s.moveJob);
  const resumeJob = useStore((s) => s.resumeJob);
  const retryJob = useStore((s) => s.retryJob);
  const forgetJob = useStore((s) => s.forgetJob);
  const fullJob = useStore((s) => s.fullJob);
  const setPaused = useStore((s) => s.setPaused);
  const changeNight = useStore((s) => s.changeNight);

  const [throwAway, setThrowAway] = useState<Job | null>(null);

  const waiting = useMemo(() => {
    const byId = new Map(jobs.filter((j) => j.state === "queued").map((j) => [j.id, j]));
    const ordered = queue.order.map((id) => byId.get(id)).filter((j): j is Job => Boolean(j));
    const extras = [...byId.values()].filter((j) => !queue.order.includes(j.id)).sort((a, b) => a.created - b.created);
    return [...ordered, ...extras];
  }, [jobs, queue.order]);

  const unfinished = useMemo(
    () => jobs.filter(isResumable).sort((a, b) => b.created - a.created),
    [jobs],
  );

  const recent = useMemo(
    () => jobs.filter((j) => (j.state === "done" || (j.state === "error" && !j.can_resume) || (j.state === "cancelled" && !j.can_resume)))
      .sort((a, b) => b.created - a.created)
      .slice(0, 8),
    [jobs],
  );

  const hasActive = Boolean(running || waiting.length > 0);
  const nothingAtAll = !running && waiting.length === 0 && unfinished.length === 0 && recent.length === 0;

  return (
    <div className="ph-tab-content ph-queue">
      {/* Running Job */}
      {running && (
        <section className="ph-card ph-running-card" aria-label="Running job">
          <div className="ph-running-head">
            <div>
              <span className="ph-tag">⚡ Running</span>
              <h2 className="ph-ellipsis-2">{jobTitle(running)}</h2>
            </div>
            <strong className="ph-big-pct mono">{Math.round(running.progress * 100)}%</strong>
          </div>
          <div
            className="ph-progress-track ph-progress-lg"
            role="progressbar"
            aria-label="Swap progress"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={Math.round(running.progress * 100)}
          >
            <span style={{ "--p": Math.min(1, Math.max(0, running.progress)) } as CSSProperties} />
          </div>
          <StageSteps stages={running.stages} current={running.stage} />
          <div className="ph-running-stats">
            <span className="mono">{running.done.toLocaleString()} / {running.total.toLocaleString()}</span>
            {running.fps > 0 && <span className="mono">{running.fps.toFixed(1)} fps</span>}
            <span>{running.message === "Swapping" || !running.message ? timeLeft(running.seconds_left) : running.message}</span>
          </div>
          <div className="ph-row-actions">
            <Button
              look="soft"
              emoji="⏹️"
              disabled={Boolean(cancelPending[running.id]) || Boolean(queueActionPending) || running.message === "Stopping" || running.message === "Putting the partial video together" || running.can_cancel === false}
              onClick={() => void cancelJob(running.id)}
            >
              {running.message === "Putting the partial video together" ? "Saving partial…" : cancelPending[running.id] || running.message === "Stopping" || queueActionPending === "pause-now" ? "Stopping…" : running.can_cancel === false ? "Finishing…" : "Stop"}
            </Button>
          </div>
          <JobPreview job={running} />
        </section>
      )}

      {/* Queue Controls */}
      {(hasActive || queue.paused) && (
        <section className="ph-card">
          <header className="ph-card-head">
            <h2><span aria-hidden>🧺</span> Queue controls</h2>
            {queue.paused && <span className="ph-tag ph-tag-hot">Paused</span>}
          </header>
          {queue.paused ? (
            <div className="ph-pause-controls">
              <p className="ph-muted ph-small-note">The queue is paused. Waiting swaps will stay put until you go on.</p>
              <Button look="solid" emoji="▶️" className="ph-wide-btn" disabled={Boolean(queueActionPending)} onClick={() => void setPaused(false)}>
                {queueActionPending === "resume" ? "Resuming…" : "Go on"}
              </Button>
            </div>
          ) : (
            <div className="ph-row-actions ph-wrap">
              <Button look="soft" emoji="⏸️" disabled={Boolean(queueActionPending)} onClick={() => void setPaused(true, false)}>
                {queueActionPending === "pause-after" ? "Pausing after this one…" : "Pause after this one"}
              </Button>
              <Button look="soft" emoji="⏹️" disabled={Boolean(queueActionPending) || running?.can_cancel === false}
                title={running?.can_cancel === false ? "The running clip is finishing, so it cannot be stopped now." : undefined}
                onClick={() => void setPaused(true, true)}>
                {queueActionPending === "pause-now" ? "Stopping clip…" : "Pause now"}
              </Button>
            </div>
          )}
        </section>
      )}

      {/* Empty State */}
      {nothingAtAll && (
        <section className="ph-card ph-empty-inline">
          <span className="ph-empty-emoji" aria-hidden>🧺</span>
          <h3>The queue is clear</h3>
          <p>Start a swap and you can watch its progress here.</p>
          <Button look="solid" emoji="🎬" onClick={onOpenSwap}>Go to Swap</Button>
        </section>
      )}

      {/* Waiting Jobs */}
      {waiting.length > 0 && (
        <section className="ph-card">
          <header className="ph-card-head">
            <h2><span aria-hidden>⏳</span> Waiting ({waiting.length})</h2>
          </header>
          <ul className="ph-job-list">
            {waiting.map((job, index) => (
              <li key={job.id} className="ph-job-item">
                <div className="ph-job-info">
                  <strong className="ph-ellipsis">{jobTitle(job)}</strong>
                  <small className="ph-muted">
                    #{index + 1} · {job.message === "Paused" ? `Paused at ${keptPct(job)}%` : job.kept > 0 ? `continues from ${keptPct(job)}%` : `${job.total.toLocaleString()} ${job.total === 1 ? "frame" : "frames"}`}
                    {job.kind === "draft" ? " · Draft" : ""}
                  </small>
                </div>
                {job.message === "Paused" && <JobPreview job={job} />}
                <div className="ph-job-btns">
                  <button
                    type="button"
                    className="ph-sq-btn"
                    disabled={index === 0}
                    aria-label={`Move ${jobTitle(job)} up`}
                    onClick={() => void moveJob(job.id, index - 1)}
                  >
                    ↑
                  </button>
                  <button
                    type="button"
                    className="ph-sq-btn"
                    disabled={index === waiting.length - 1}
                    aria-label={`Move ${jobTitle(job)} down`}
                    onClick={() => void moveJob(job.id, index + 1)}
                  >
                    ↓
                  </button>
                  <button
                    type="button"
                    className="ph-sq-btn ph-sq-danger"
                    aria-label={cancelPending[job.id] ? `Cancelling ${jobTitle(job)}` : `Cancel ${jobTitle(job)}`}
                    disabled={Boolean(cancelPending[job.id])}
                    onClick={() => void cancelJob(job.id)}
                  >
                    {cancelPending[job.id] ? "…" : "✕"}
                  </button>
                </div>
              </li>
            ))}
          </ul>
        </section>
      )}

      {/* Unfinished Jobs */}
      {unfinished.length > 0 && (
        <section className="ph-card">
          <header className="ph-card-head">
            <h2><span aria-hidden>⏸️</span> Unfinished ({unfinished.length})</h2>
          </header>
          <ul className="ph-job-list">
            {unfinished.map((job) => (
              <li key={job.id} className="ph-unfinished-item">
                <div className="ph-unfinished-top">
                  <strong className="ph-ellipsis">{jobTitle(job)}</strong>
                  <span className="mono">{keptPct(job)}%</span>
                </div>
                <div className="ph-progress-track">
                  <span style={{ "--p": keptPct(job) / 100 } as CSSProperties} />
                </div>
                <p className={`ph-small-note${job.state === "error" ? " ph-text-bad" : " ph-muted"}`}>
                  {job.kept > 0 ? `${job.kept.toLocaleString()} of ${job.total.toLocaleString()} done · ` : ""}
                  {reasonText(job)}
                </p>
                <StageSteps stages={job.stages} current={job.stage} />
                <JobPreview job={job} />
                <div className="ph-row-actions ph-wrap">
                  <Button look="solid" emoji="▶️" onClick={() => void resumeJob(job.id)}>Carry on</Button>
                  {job.partial_result && <a className="ph-partial-link" href={resultUrl(job.partial_result)} target="_blank" rel="noreferrer">Open partial output</a>}
                  <Button look="ghost" emoji="🗑️" onClick={() => setThrowAway(job)}>Throw away</Button>
                </div>
              </li>
            ))}
          </ul>
        </section>
      )}

      {/* Overnight Plan */}
      <NightCard night={night} onChange={changeNight} />

      {/* Recent Finished / Failed */}
      {recent.length > 0 && (
        <section className="ph-card">
          <header className="ph-card-head">
            <h2><span aria-hidden>🕘</span> Recent</h2>
            {recent.some((j) => j.state === "done") && (
              <button
                type="button"
                className="ph-mini-btn"
                onClick={() => recent.filter((j) => j.state === "done").forEach((j) => void forgetJob(j.id))}
              >
                Clear done
              </button>
            )}
          </header>
          <ul className="ph-job-list">
            {recent.map((job) => (
              <li key={job.id} className="ph-job-item ph-job-recent">
                <div className="ph-job-info">
                  <strong className="ph-ellipsis">
                    <span aria-hidden>{job.state === "done" ? "✨" : "⚠️"} </span>
                    {jobTitle(job)}
                  </strong>
                  <small className={job.state === "error" ? "ph-text-bad" : "ph-muted"}>
                    {job.state === "done"
                      ? `Done${job.kind === "draft" ? " · Draft" : ""}`
                      : job.message || "Stopped"}
                  </small>
                </div>
                <div className="ph-job-btns">
                  {job.partial_result && <a className="ph-partial-link" href={resultUrl(job.partial_result)} target="_blank" rel="noreferrer">Partial file</a>}
                  {job.state === "done" && job.kind === "draft" && (
                    <button type="button" className="ph-mini-btn" onClick={() => void fullJob(job.id)}>
                      Full
                    </button>
                  )}
                  {job.state !== "done" && (
                    <button type="button" className="ph-mini-btn" onClick={() => void retryJob(job.id)}>
                      Retry
                    </button>
                  )}
                  <button
                    type="button"
                    className="ph-sq-btn"
                    aria-label={`Dismiss ${jobTitle(job)}`}
                    onClick={() => void forgetJob(job.id)}
                  >
                    ✕
                  </button>
                </div>
                {(job.stages?.length || job.report) && (
                  <div className="ph-job-pipeline">
                    <StageSteps stages={job.stages} current={job.stage} />
                    <StageReportSummary report={job.report} />
                  </div>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}

      {/* Swap audit history: the newest finished swap opens by itself */}
      <div className="ph-card ph-audit-card">
        <AuditHistory compact />
      </div>

      <ConfirmSheet
        open={Boolean(throwAway)}
        title="Throw away unfinished swap?"
        body={throwAway ? `Discard the saved progress (${keptPct(throwAway)}%) for “${jobTitle(throwAway)}”?` : ""}
        confirmLabel="Throw away"
        confirmEmoji="🗑️"
        danger
        onConfirm={() => { if (throwAway) void forgetJob(throwAway.id); }}
        onClose={() => setThrowAway(null)}
      />
    </div>
  );
}

const FINALIZE_MESSAGES = new Set(["Putting the partial video together", "Finishing the result", "Putting it together"]);
/** True once the result is being assembled or finished. The preview must be closed by then, before the server moves the file. */
const isFinalizingJob = (job: Job) =>
  job.state === "done" || job.stage === "finalize" || job.can_cancel === false || FINALIZE_MESSAGES.has(job.message) || (job.total > 0 && job.done >= job.total);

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
      <div className="ph-job-preview">
        <Button look="soft" emoji="🎞️" onClick={load}>Preview progress ({job.preview_frames.toLocaleString()} frames)</Button>
      </div>
    );
  }
  return (
    <div className="ph-job-preview">
      <video key={`${job.id}-${loadedVersion}`} src={jobPreviewUrl(job.id, loadedVersion)} controls playsInline preload="metadata" />
      <small className="ph-muted">{loadedVersion.toLocaleString()} processed frames in this preview</small>
      {newer && <Button look="soft" emoji="🔄" onClick={load}>Refresh preview ({job.preview_frames.toLocaleString()} frames)</Button>}
      <Button look="ghost" onClick={() => setLoaded(null)}>Hide preview</Button>
    </div>
  );
}

export function NightCard({ night, onChange }: {
  night: Night | null;
  onChange: (patch: Parameters<ReturnType<typeof useStore.getState>["changeNight"]>[0]) => Promise<void>;
}) {
  if (!night) return null;

  const afterOptions: { value: Night["after"]; label: string; emoji: string }[] = [
    { value: "nothing", label: "Nothing", emoji: "🌙" },
    ...(night.can.sleep ? [{ value: "sleep" as const, label: "Sleep", emoji: "😴" }] : []),
    ...(night.can.shutdown ? [{ value: "shutdown" as const, label: "Shut down", emoji: "🔌" }] : []),
  ];

  return (
    <section className="ph-card ph-night-card">
      <header className="ph-card-head">
        <h2><span aria-hidden>🌙</span> Overnight plan</h2>
      </header>

      <div className="ph-control-group">
        <span className="ph-sublabel">When the queue finishes</span>
        <Segmented
          label="When the queue finishes"
          value={night.after}
          options={afterOptions}
          onChange={(after) => void onChange({ after })}
        />
      </div>

      <Toggle
        label="Keep computer awake while working"
        emoji="☕"
        checked={night.keep_awake}
        onChange={(keep_awake) => void onChange({ keep_awake })}
      />

      <div className="ph-time-grid">
        <div className="ph-time-field">
          <label htmlFor="ph-stop-at">Pause at</label>
          <div className="ph-time-row">
            <div className="ph-time-wrap" data-empty={night.stop_at ? undefined : ""}>
              <input
                id="ph-stop-at"
                type="time"
                className="ph-input"
                aria-label="Pause at (time of day)"
                value={epochToClockInput(night.stop_at)}
                onChange={(e) => void onChange({ stop_at: clockInputToEpoch(e.target.value) })}
              />
              <span className="ph-time-off" aria-hidden>Off</span>
            </div>
            {night.stop_at && (
              <button type="button" className="ph-sq-btn" aria-label="Clear pause time" onClick={() => void onChange({ stop_at: null })}>
                ✕
              </button>
            )}
          </div>
          {night.stop_at && (
            <Segmented
              label="How to pause"
              value={night.stop_how}
              options={[
                { value: "finish", label: "Finish job" },
                { value: "now", label: "Stop now" },
              ]}
              onChange={(stop_how) => void onChange({ stop_how })}
            />
          )}
        </div>

        <div className="ph-time-field">
          <label htmlFor="ph-start-at">Start again at</label>
          <div className="ph-time-row">
            <div className="ph-time-wrap" data-empty={night.start_at ? undefined : ""}>
              <input
                id="ph-start-at"
                type="time"
                className="ph-input"
                aria-label="Start again at (time of day)"
                value={epochToClockInput(night.start_at)}
                onChange={(e) => void onChange({ start_at: clockInputToEpoch(e.target.value) })}
              />
              <span className="ph-time-off" aria-hidden>Off</span>
            </div>
            {night.start_at && (
              <button type="button" className="ph-sq-btn" aria-label="Clear start time" onClick={() => void onChange({ start_at: null })}>
                ✕
              </button>
            )}
          </div>
        </div>
      </div>
    </section>
  );
}
