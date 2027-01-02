import { useCallback, useEffect, useId, useMemo, useRef, useState, type CSSProperties } from "react";
import { api, swapAuditFileUrl } from "../api/client";
import type { JobState, SwapAudit } from "../api/types";
import { onPhone } from "../phone/onPhone";
import { formatBytes } from "../settings/format";
import { useStore } from "../store";
import { Button } from "../ui/ui";
import { AuditView, Health } from "./AuditView";
import "./jobs.css";

export const OUTCOME_LABELS: Record<SwapAudit["outcome"], string> = { running: "Running", done: "Done", cancelled: "Stopped", error: "Failed" };
const KIND_LABELS: Record<SwapAudit["kind"], string> = { swap: "Full swap", draft: "Quick draft", redo: "Fix (bad places only)" };
const STAGE_LABELS: Record<string, string> = { scan: "Scan", prepass: "Prepass", swap: "Swap", finalize: "Finalize" };
const TIME_LABELS: Record<string, string> = {
  analysis: "Face detection",
  swapper: "Face swap model",
  swap: "Face swap model",
  mask: "Mask model",
  enhancer: "Enhancer model",
  enhance: "Enhancer model",
  composite: "Compositing",
};

/**
 * What this page has seen of the jobs. It lives outside the component because the phone unmounts the queue
 * when another tab is open, and a swap that finishes meanwhile must still open its audit when the queue comes back.
 */
const session = {
  states: null as Map<string, JobState> | null,
  finished: [] as string[],
  opened: new Set<string>(),
  expanded: {} as Record<string, boolean>,
};

const TERMINAL: ReadonlySet<JobState> = new Set<JobState>(["done", "cancelled", "error"]);
export const isTerminal = (state: JobState) => TERMINAL.has(state);

/** Human text for a duration in seconds: ms under a second, seconds under a minute, then minutes. */
export function formatDuration(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return "—";
  if (seconds < 1) return `${Math.round(seconds * 1000)} ms`;
  if (seconds < 60) return `${seconds.toFixed(2)} s`;
  const total = Math.round(seconds);
  return `${Math.floor(total / 60)} min ${total % 60} s`;
}

/** Human text for a duration in milliseconds, for measured processor time. */
export function formatMilliseconds(ms: number): string {
  if (!Number.isFinite(ms) || ms < 0) return "—";
  if (ms < 10) return `${ms.toFixed(1)} ms`;
  if (ms < 1000) return `${Math.round(ms)} ms`;
  return formatDuration(ms / 1000);
}

/** Share of `total` in percent, 0 to 100. Zero when there is no total. */
export function share(part: number, total: number): number {
  if (!Number.isFinite(part) || !Number.isFinite(total) || total <= 0 || part <= 0) return 0;
  return Math.min(100, (part / total) * 100);
}

export function formatPercent(value: number): string {
  if (!Number.isFinite(value)) return "—";
  if (value > 0 && value < 1) return "<1%";
  return `${Math.round(value)}%`;
}

/** Average milliseconds per call, or null when nothing was called. */
export function averageMs(totalMs: number, calls: number): number | null {
  if (!Number.isFinite(totalMs) || !Number.isFinite(calls) || calls <= 0) return null;
  return totalMs / calls;
}

/** Wall seconds of the whole run, or null when the run never started. */
export function runSeconds(record: Pick<SwapAudit, "started" | "finished">): number | null {
  if (!Number.isFinite(record.started)) return null;
  const span = record.finished - (record.started as number);
  return Number.isFinite(span) && span >= 0 ? span : null;
}

export function formatTimestamp(seconds: number): string {
  if (!Number.isFinite(seconds)) return "—";
  return new Date(seconds * 1000).toLocaleString();
}

function labelFromKey(key: string) {
  const words = key.replace(/[_-]+/g, " ").trim();
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : key;
}

export type StageRow = { key: string; label: string; seconds: number; share: number };
/** Pipeline stages in the order the server sent them. Shares are of the whole run, or of the stage sum when the run time is unknown. */
export function stageRows(wall: Record<string, number>, runTotal: number | null): StageRow[] {
  const entries = Object.entries(wall).filter(([, seconds]) => Number.isFinite(seconds) && seconds >= 0);
  const total = runTotal ?? entries.reduce((sum, [, seconds]) => sum + seconds, 0);
  return entries.map(([key, seconds]) => ({
    key, label: STAGE_LABELS[key] ?? labelFromKey(key), seconds, share: share(seconds, total),
  }));
}

export type ModelRow = { key: string; label: string; ms: number; calls: number; average: number | null; share: number };
/** Measured processor time per model. Shares are of the measured model time in total. */
export function modelRows(timings: Record<string, number>, calls: Record<string, number>): { rows: ModelRow[]; totalMs: number } {
  const entries = Object.entries(timings).filter(([, ms]) => Number.isFinite(ms) && ms >= 0);
  const totalMs = entries.reduce((sum, [, ms]) => sum + ms, 0);
  const rows = entries.map(([key, ms]) => {
    const count = calls[key] ?? 0;
    return {
      key, label: TIME_LABELS[key] ?? labelFromKey(key), ms, calls: count,
      average: averageMs(ms, count), share: share(ms, totalMs),
    };
  });
  return { rows, totalMs };
}

const stringList = (value: unknown) => (Array.isArray(value) ? value.filter((item): item is string => typeof item === "string" && item.trim() !== "") : []);

/** Whether the output was checked, from the run report or its finalize step. Null when nothing was recorded. */
export function verificationOf(report: Record<string, unknown>): { verified: boolean | null; warnings: string[] } {
  const finalize = report.finalize && typeof report.finalize === "object" ? report.finalize as Record<string, unknown> : null;
  const verified = typeof report.verified === "boolean" ? report.verified
    : typeof finalize?.verified === "boolean" ? finalize.verified : null;
  return { verified, warnings: [...new Set([...stringList(report.warnings), ...stringList(finalize?.warnings)])] };
}

export function frameSummary(counts: SwapAudit["frame_counts"]): string {
  const done = Number(counts.done) || 0;
  const total = Number(counts.total) || 0;
  const saved = Number(counts.saved) || 0;
  const text = `${done.toLocaleString()} / ${total.toLocaleString()} ${total === 1 ? "frame" : "frames"}`;
  return saved > 0 ? `${text} · ${saved.toLocaleString()} saved` : text;
}

const modelName = (id: string) => (!id || id === "none" ? "Off" : id);
export const targetNames = (record: SwapAudit) => record.targets.map((target) => target.name).join(", ") || "Swap";

export function auditEngineLabel(record: Pick<SwapAudit, "provider" | "runtime">): string {
  if (record.runtime?.engine_choice === "tensorrt") {
    const status = record.runtime.faster_note === "on" ? "latest note on" : "fallback noted";
    return `TensorRT requested · ${record.runtime.precision} · ${status} · per-model status unknown`;
  }
  return record.provider ?? "Unknown";
}

export const sortAudits = (records: readonly SwapAudit[]) => [...records].sort((a, b) => b.finished - a.finished);

/** Jobs that reached a finished state since `before`, which holds the states seen last time. Null `before` means nothing is new yet. */
export function newlyFinished(before: ReadonlyMap<string, JobState> | null, jobs: readonly { id: string; state: JobState }[]): string[] {
  if (!before) return [];
  return jobs.flatMap((job) => {
    const previous = before.get(job.id);
    return isTerminal(job.state) && previous !== undefined && !isTerminal(previous) ? [job.id] : [];
  });
}

/** The newest audit that belongs to one of the given finished job ids. */
export function newestFinished(records: readonly SwapAudit[], finishedIds: readonly string[]): SwapAudit | null {
  const ids = new Set(finishedIds);
  return sortAudits(records).find((record) => ids.has(record.id)) ?? null;
}

/** A phone saves the file itself. On the computer the server saves it and shows it in Explorer: the desktop window
 * downloads without any sign of it. Answers with the path of the saved file, if the server wrote it. */
async function saveJson(record: SwapAudit): Promise<string | null> {
  try {
    if (!onPhone()) {
      const { path } = await api.exportSwapAudit(record.id);
      useStore.getState().toast(`Audit saved to ${path}`, "success");
      return path;
    }
    // A link to the server's file, as for face sets: the phone app only saves downloads that come from a real address.
    const link = document.createElement("a");
    link.href = swapAuditFileUrl(record.id);
    link.download = `recast-swap-audit-${record.id}.json`;
    link.style.position = "fixed";
    link.style.left = "-10000px";
    document.body.append(link);
    link.click();
    link.remove();
    useStore.getState().toast("Audit JSON download started. Check your Downloads folder.", "success");
  } catch (error) {
    useStore.getState().toast(`Could not download this audit: ${error instanceof Error ? error.message : String(error)}`, "error");
  }
  return null;
}

function ShareBar({ value }: { value: number }) {
  return (
    <span className="job-audit-bar" aria-hidden>
      <span style={{ "--share": Math.max(0, Math.min(1, value / 100)) } as CSSProperties} />
    </span>
  );
}

export function AuditRecord({ record, open, compact = false, onToggle }: {
  record: SwapAudit; open: boolean; compact?: boolean; onToggle?: (id: string, open: boolean) => void;
}) {
  const total = runSeconds(record);
  const stages = stageRows(record.stage_wall_s ?? {}, total);
  const measured = modelRows(record.model_timings_ms ?? {}, record.model_calls ?? {});
  const check = verificationOf(record.report ?? {});
  const results = record.results ?? [];
  const names = targetNames(record);
  const [savedTo, setSavedTo] = useState("");
  const [saving, setSaving] = useState(false);
  const detailed = Boolean(record.analysis);
  const [full, setFull] = useState<SwapAudit | null>(null);
  useEffect(() => {
    if (!open || !detailed) return;
    let stopped = false;
    // A conversion that ends later rewrites the record, so it is read again then.
    api.swapAudit(record.id).then((value) => { if (!stopped) setFull(value); }).catch(() => { /* the row's own numbers stay */ });
    return () => { stopped = true; };
  }, [open, detailed, record.id, record.conversion?.length]);

  return (
    <li className="job-audit-row" data-outcome={record.outcome}>
      <details open={open} onToggle={(event) => onToggle?.(record.id, event.currentTarget.open)}>
        <summary>
          <span className={`job-audit-outcome is-${record.outcome}`}>{OUTCOME_LABELS[record.outcome] ?? record.outcome}</span>
          <span className="job-audit-name">{names}</span>
          {(record.analysis?.findings[0]?.level === "bad" || record.analysis?.findings[0]?.level === "warn")
            && <Health findings={record.analysis.findings} />}
          <span className="job-audit-date">{formatTimestamp(record.finished)}</span>
        </summary>
        <div className={`job-audit-details${compact ? " is-compact" : ""}`}>
          <dl className="job-audit-facts">
            <div><dt>Wall time</dt><dd>{total === null ? "Not recorded" : formatDuration(total)}</dd></div>
            <div><dt>Frames</dt><dd>{frameSummary(record.frame_counts)}</dd></div>
            <div><dt>Kind</dt><dd>{KIND_LABELS[record.kind] ?? record.kind}</dd></div>
            <div><dt>{record.targets.length === 1 ? "Target" : "Targets"}</dt><dd>{names}</dd></div>
            <div><dt>Engine</dt><dd>{auditEngineLabel(record)}</dd></div>
            {record.runtime && <div><dt>Swap threads</dt><dd>{record.runtime.threads}</dd></div>}
            <div><dt>Face model</dt><dd>{modelName(record.models.swapper)}</dd></div>
            <div><dt>Detail model</dt><dd>{modelName(record.models.enhancer)}</dd></div>
            <div><dt>Mask model</dt><dd>{modelName(record.models.mask)}</dd></div>
          </dl>

          {detailed && open && <AuditView record={full ?? record} />}

          {!detailed && stages.length > 0 && (
            <div className="job-audit-block">
              <h4>Pipeline stages</h4>
              <ul className="job-audit-rows" aria-label="Pipeline stage wall times">
                {stages.map((row) => (
                  <li key={row.key} className="job-audit-item">
                    <div className="job-audit-line">
                      <span>{row.label}</span>
                      <b>{formatDuration(row.seconds)}</b>
                      <span className="job-audit-share">{formatPercent(row.share)}</span>
                    </div>
                    <ShareBar value={row.share} />
                  </li>
                ))}
              </ul>
            </div>
          )}

          {!detailed && measured.rows.length > 0 && (
            <div className="job-audit-block">
              <h4>Measured processor time · {formatMilliseconds(measured.totalMs)} total</h4>
              <ul className="job-audit-rows" aria-label="Measured model processor times">
                {measured.rows.map((row) => (
                  <li key={row.key} className="job-audit-item">
                    <div className="job-audit-line">
                      <span>{row.label}</span>
                      <b>{formatMilliseconds(row.ms)}</b>
                      <span className="job-audit-share">{formatPercent(row.share)}</span>
                    </div>
                    <p className="job-audit-meta">
                      {row.calls.toLocaleString()} {row.calls === 1 ? "call" : "calls"}
                      {" · "}
                      {row.average === null ? "no average" : `${formatMilliseconds(row.average)} average per call`}
                    </p>
                    <ShareBar value={row.share} />
                  </li>
                ))}
              </ul>
              {record.timing_basis && <p className="job-audit-note">{record.timing_basis}</p>}
            </div>
          )}

          <p className={`job-audit-check is-${check.verified === null ? "unknown" : check.verified ? "ok" : "bad"}`}>
            <span aria-hidden>{check.verified === null ? "·" : check.verified ? "✓" : "⚠"}</span>{" "}
            <b>Output checks:</b> {check.verified === null ? "Not recorded" : check.verified ? "Verified" : "Not verified"}
          </p>
          {check.warnings.length > 0 && (
            <ul className="job-audit-warnings" aria-label="Warnings">
              {check.warnings.map((warning) => <li key={warning}>{warning}</li>)}
            </ul>
          )}
          {results.length > 0 && <p className="job-audit-results"><b>Result files:</b> {results.join(", ")}</p>}
          {(record.conversion ?? []).map((item) => (
            <p key={item.source} className="job-audit-results">
              <b>Converted:</b> {item.kept_original ? "kept the swap as it was, converting would not have made it smaller"
                : `${formatBytes(item.input_bytes)} → ${formatBytes(item.output_bytes)}${item.encoder ? ` · ${item.encoder}` : ""}`}
            </p>
          ))}
          <Button look="soft" className="job-audit-download" disabled={saving}
            onClick={() => {
              // One save at a time: a second click while the server writes would start a second export.
              setSaving(true);
              setSavedTo("");
              void saveJson(record).then((path) => { if (path) setSavedTo(path); }).finally(() => setSaving(false));
            }}>{saving ? "Saving…" : "Download audit JSON"}</Button>
          {savedTo && <p className="job-audit-results job-audit-saved" role="status">Saved to {savedTo}</p>}
        </div>
      </details>
    </li>
  );
}

export function AuditHistory({ compact = false, limit = 25 }: { compact?: boolean; limit?: number }) {
  const titleId = useId();
  const jobs = useStore((s) => s.jobs);
  const connected = useStore((s) => s.connected);
  const running = jobs.some((job) => job.state === "running");
  const [records, setRecords] = useState<SwapAudit[]>([]);
  const [loading, setLoading] = useState(true);
  const [problem, setProblem] = useState("");
  const [finishedIds, setFinishedIds] = useState<string[]>(() => session.finished);
  const [expanded, setExpanded] = useState<Record<string, boolean>>(() => session.expanded);
  const [visible, setVisible] = useState(() => !document.hidden);
  const mounted = useRef(false);

  useEffect(() => {
    mounted.current = true;
    const updateVisibility = () => setVisible(!document.hidden);
    document.addEventListener("visibilitychange", updateVisibility);
    return () => {
      mounted.current = false;
      document.removeEventListener("visibilitychange", updateVisibility);
    };
  }, []);

  // Jobs that finish during this page visit. Their audits are opened and a refresh is asked for.
  useEffect(() => {
    const finished = newlyFinished(session.states, jobs);
    session.states = new Map(jobs.map((job) => [job.id, job.state] as const));
    if (!finished.length) return;
    session.finished = [...session.finished, ...finished.filter((id) => !session.finished.includes(id))];
    setFinishedIds(session.finished);
  }, [jobs]);

  // Only the newest request may write. An older answer that arrives late must not replace newer records.
  const requestSeq = useRef(0);
  const refresh = useCallback(() => {
    const seq = ++requestSeq.current;
    return api.swapAudits(limit).then((value) => {
      if (!mounted.current || seq !== requestSeq.current) return;
      setRecords(value);
      setProblem("");
      setLoading(false);
    }).catch((error: unknown) => {
      if (!mounted.current || seq !== requestSeq.current) return;
      setProblem(error instanceof Error ? error.message : String(error));
      setLoading(false);
    });
  }, [limit]);

  // Refresh on arrival, when returning to the foreground, and after reconnecting.
  useEffect(() => {
    if (visible) void refresh();
  }, [connected, refresh, visible]);

  // The idle backstop stays off during renders and while hidden.
  useEffect(() => {
    if (!visible || running) return;
    const timer = window.setInterval(() => void refresh(), 10_000);
    return () => window.clearInterval(timer);
  }, [refresh, running, visible]);

  // A terminal job transition refreshes immediately, with a 1500 ms backstop.
  useEffect(() => {
    if (!visible || !finishedIds.length) return;
    void refresh();
    const soon = window.setTimeout(() => void refresh(), 1500);
    return () => window.clearTimeout(soon);
  }, [finishedIds.length, refresh, visible]);

  const latest = useMemo(() => newestFinished(records, finishedIds), [records, finishedIds]);
  const latestId = latest?.id ?? null;

  // The audit of a swap that just finished opens by itself, once. Older runs stay collapsed.
  useEffect(() => {
    if (!latestId || session.opened.has(latestId)) return;
    session.opened.add(latestId);
    session.expanded = { ...session.expanded, [latestId]: true };
    setExpanded(session.expanded);
  }, [latestId]);

  const toggle = useCallback((id: string, open: boolean) => {
    if (session.expanded[id] === open) return;
    session.expanded = { ...session.expanded, [id]: open };
    setExpanded(session.expanded);
  }, []);

  const sorted = useMemo(() => sortAudits(records), [records]);

  return (
    <section className={`job-audit-history${compact ? " is-compact" : ""}`} aria-labelledby={titleId}>
      <header className="job-audit-head">
        <div>
          <h3 id={titleId}>Swap audit history</h3>
          {!compact && <p>Saved locally with stage timings, selected models, settings, and result checks.</p>}
        </div>
        <span className="job-audit-count">{records.length} recent</span>
      </header>
      {latest && (
        <p className="job-audit-callout" role="status">
          <span aria-hidden>🧾</span> Latest swap: <b>{targetNames(latest)}</b> · {OUTCOME_LABELS[latest.outcome] ?? latest.outcome} · {formatTimestamp(latest.finished)}
        </p>
      )}
      {problem && <p className="job-audit-error" role="status">Audit history could not load: {problem}</p>}
      {!records.length && !problem && (loading
        ? <p className="job-audit-empty">Loading swap audits…</p>
        : <p className="job-audit-empty">Completed swaps will appear here.</p>)}
      <ol className="job-audit-list">
        {sorted.map((record) => (
          <AuditRecord key={record.id} record={record} open={Boolean(expanded[record.id])} compact={compact} onToggle={toggle} />
        ))}
      </ol>
    </section>
  );
}
