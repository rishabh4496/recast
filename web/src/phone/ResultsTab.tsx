import { useCallback, useEffect, useMemo, useRef, useState, type PointerEvent } from "react";
import { api, resultFrameUrl, resultUrl } from "../api/client";
import type { Job, Result } from "../api/types";
import { formatBytes } from "../settings/format";
import { useStore } from "../store";
import { Button } from "../ui/ui";
import { canShareFiles, saveFile, shareFile } from "./bridge";
import { ConfirmSheet } from "./ConfirmSheet";
import { ConvertSheet } from "./ConvertSheet";
import { stageLabel } from "../convert/helpers";
import { timeAgo } from "./format";
import { useBackClose } from "./history";
import { trapTabWithin, useModalFocus } from "./modalFocus";

export function resultViewerKeyAction(key: string, defaultPrevented: boolean, targetIsControl: boolean, covered = false) {
  if (defaultPrevented || covered) return null;
  if (key === "Escape") return "close";
  if (targetIsControl) return null;
  if (key === "ArrowLeft") return "previous";
  if (key === "ArrowRight") return "next";
  return null;
}

export function ResultsTab({ onOpenSwap, onOpenQueue }: {
  onOpenSwap: () => void;
  onOpenQueue: () => void;
}) {
  const results = useStore((s) => s.results);
  const jobs = useStore((s) => s.jobs);
  const converts = useStore((s) => s.converts);
  const cancelConvert = useStore((s) => s.cancelConvert);
  const useResult = useStore((s) => s.useResult);
  const selectTarget = useStore((s) => s.selectTarget);
  const deleteResult = useStore((s) => s.deleteResult);
  const fullJob = useStore((s) => s.fullJob);
  const toast = useStore((s) => s.toast);

  const sorted = useMemo(() => [...results].sort((a, b) => b.created - a.created), [results]);
  const [openName, setOpenName] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState<Result | null>(null);
  const [swappingFurther, setSwappingFurther] = useState(false);
  const [fullQualityPending, setFullQualityPending] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [compressing, setCompressing] = useState<Result | null>(null);
  const refreshSeq = useRef(0);

  const openIndex = openName ? sorted.findIndex((r) => r.name === openName) : -1;
  const active = openIndex >= 0 ? sorted[openIndex] : null;
  const activeConverts = converts.filter((job) => job.state === "queued" || job.state === "running").sort((a, b) => b.created - a.created);
  const recentConvert = converts.filter((job) => job.state === "done").sort((a, b) => b.created - a.created)[0] ?? null;

  const refreshResults = useCallback(async (force = false) => {
    const seq = ++refreshSeq.current;
    const before = useStore.getState().results;
    setRefreshing(true);
    try {
      const latest = await api.results();
      if (seq !== refreshSeq.current) return;
      // Do not let an automatic mount refresh clobber newer WebSocket additions or deletions.
      if (force || useStore.getState().results === before) {
        useStore.setState({ results: latest });
      }
    } catch (error) {
      if (seq !== refreshSeq.current) return;
      toast(error instanceof Error ? error.message : "Could not refresh output files", "error");
    } finally {
      if (seq === refreshSeq.current) setRefreshing(false);
    }
  }, [toast]);
  useEffect(() => { void refreshResults(false); }, [refreshResults]);

  // Map result name -> originating draft job when still known.
  const draftJobFor = (name: string): Job | null =>
    jobs.find((job) => job.kind === "draft" && job.results.includes(name)) ?? null;

  useEffect(() => {
    if (openName && openIndex === -1) setOpenName(null);
  }, [openName, openIndex]);

  const go = (delta: number) => {
    if (!sorted.length || openIndex < 0) return;
    const next = openIndex + delta;
    if (next >= 0 && next < sorted.length) setOpenName(sorted[next].name);
  };

  return (
    <div className="ph-tab-content ph-results">
      {activeConverts.length > 0 && <section className="ph-convert-strip" aria-label="Video conversions in progress">
        {activeConverts.map((job) => {
          const percent = Math.round(Math.max(0, Math.min(1, job.progress)) * 100);
          const stage = stageLabel(job);
          return <div className="ph-convert-progress" key={job.id}>
            <div className="ph-convert-progress-top"><strong>{job.name}</strong><span>{stage} · {percent}%</span>
              <button type="button" className="ph-convert-cancel" onClick={() => void cancelConvert(job.id)}>Cancel</button></div>
            <div className="ph-convert-track" role="progressbar" aria-label={`${job.name} conversion progress`} aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent}>
              <span style={{ width: `${percent}%` }} />
            </div>
          </div>;
        })}
      </section>}
      {recentConvert && <p className="ph-convert-done" role="status"><strong>Compressed:</strong> {recentConvert.name} · {formatBytes(recentConvert.input_bytes)} → {recentConvert.output_bytes === null ? "Size unavailable" : formatBytes(recentConvert.output_bytes)}</p>}
      <section className="ph-card ph-results-shell">
        <header className="ph-card-head">
          <h2><span aria-hidden>✨</span> Results{sorted.length > 0 ? ` (${sorted.length})` : ""}</h2>
          <button type="button" className="ph-mini-btn" disabled={refreshing} onClick={() => void refreshResults(true)}>
            {refreshing ? "Refreshing…" : "Refresh"}
          </button>
        </header>

        {sorted.length === 0 ? (
          <div className="ph-empty-inline">
            <span className="ph-empty-emoji" aria-hidden>✨</span>
            <h3>No results yet</h3>
            <p>Your finished photos and videos will show up here.</p>
            <Button look="solid" emoji="🎬" onClick={onOpenSwap}>Make your first swap</Button>
          </div>
        ) : (
          <div className="ph-results-grid" role="list" aria-label="Finished swaps">
            {sorted.map((result) => (
              <button
                key={result.name}
                type="button"
                role="listitem"
                className="ph-result-tile"
                aria-label={`View ${result.name}`}
                onClick={() => setOpenName(result.name)}
              >
                <img src={resultFrameUrl(result.name, 0, 320)} alt="" loading="lazy" />
                {result.kind === "video" && <span className="ph-badge-corner" aria-hidden>▶</span>}
                {result.draft && <span className="ph-badge-draft">Draft</span>}
                {isPartial(result.name) && <span className="ph-badge-partial">Partial</span>}
                <span className="ph-result-caption">{result.name}</span>
              </button>
            ))}
          </div>
        )}
      </section>

      {active && (
        <ResultViewer
          result={active}
          index={openIndex}
          total={sorted.length}
          draftJob={draftJobFor(active.name)}
          swappingFurther={swappingFurther}
          fullQualityPending={fullQualityPending}
          covered={Boolean(confirmDelete || compressing)}
          onClose={() => setOpenName(null)}
          onPrev={openIndex > 0 ? () => go(-1) : undefined}
          onNext={openIndex < sorted.length - 1 ? () => go(1) : undefined}
          onSave={() => {
            saveFile(resultUrl(active.name, true), active.name);
            toast("Saving to your phone", "info");
          }}
          onShare={async () => {
            const outcome = await shareFile(resultUrl(active.name), active.name, active.kind);
            if (outcome === "unavailable") toast("Sharing isn't available here. Try Save instead.", "info");
          }}
          onSwapFurther={async () => {
            if (swappingFurther) return;
            setSwappingFurther(true);
            try {
              const target = await useResult(active.name);
              if (!target) return;
              selectTarget(target.id);
              setOpenName(null);
              onOpenSwap();
            } finally {
              setSwappingFurther(false);
            }
          }}
          onFullQuality={async (jobId) => {
            if (fullQualityPending) return;
            setFullQualityPending(true);
            try {
              const beforeIds = new Set(useStore.getState().jobs.map((job) => job.id));
              await fullJob(jobId);
              if (useStore.getState().jobs.some((job) => !beforeIds.has(job.id) && job.state !== "done")) {
                toast("Queued in full quality", "success");
                setOpenName(null);
                onOpenQueue();
              }
            } finally {
              setFullQualityPending(false);
            }
          }}
          onDelete={() => setConfirmDelete(active)}
          onCompress={() => setCompressing(active)}
        />
      )}

      <ConfirmSheet
        open={Boolean(confirmDelete)}
        title="Delete this result?"
        body={confirmDelete ? `Delete “${confirmDelete.name}” from your computer? This cannot be undone.` : ""}
        confirmLabel="Delete"
        confirmEmoji="🗑️"
        danger
        onConfirm={() => {
          if (!confirmDelete) return;
          const targetName = confirmDelete.name;
          const idx = sorted.findIndex((r) => r.name === targetName);
          const next = sorted[idx + 1]?.name ?? sorted[idx - 1]?.name ?? null;
          void deleteResult(targetName).then(() => {
            // Move on only if the deleted result is still the one on screen.
            if (!useStore.getState().results.some((r) => r.name === targetName)) setOpenName((open) => (open === targetName ? next : open));
          });
        }}
        onClose={() => setConfirmDelete(null)}
      />
      <ConvertSheet open={Boolean(compressing)} onClose={() => setCompressing(null)} sourceKind="result"
        sourceId={compressing?.name ?? ""} name={compressing?.name ?? "Video"} size={compressing?.size} />
    </div>
  );
}

/** The same shape as the server's RESULT_NAME for partial output: "<name> partial recast 20260102-030405.mp4", with an optional " (2)". */
const PARTIAL_NAME = /^.+ partial recast \d{8}-\d{6}( \(\d+\))?\.\w+$/;
export function isPartial(name: string) {
  return PARTIAL_NAME.test(name);
}

function ResultViewer({
  result, index, total, draftJob, swappingFurther, fullQualityPending, covered,
  onClose, onPrev, onNext, onSave, onShare, onSwapFurther, onFullQuality, onDelete, onCompress,
}: {
  result: Result;
  index: number;
  total: number;
  draftJob: Job | null;
  swappingFurther: boolean;
  fullQualityPending: boolean;
  covered: boolean;
  onClose: () => void;
  onPrev?: () => void;
  onNext?: () => void;
  onSave: () => void;
  onShare: () => Promise<void>;
  onSwapFurther: () => Promise<void>;
  onFullQuality: (jobId: string) => Promise<void>;
  onDelete: () => void;
  onCompress: () => void;
}) {
  useBackClose(true, onClose);
  const dialogRef = useRef<HTMLDivElement>(null);
  useModalFocus(dialogRef);
  const swipeStart = useRef<{ x: number; y: number } | null>(null);
  const shareAvailable = canShareFiles();

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const target = event.target;
      const targetIsControl = target instanceof HTMLElement &&
        Boolean(target.closest('video, input, textarea, select, [contenteditable="true"], [role="slider"]'));
      const outside = Boolean(dialogRef.current && target instanceof Node && !dialogRef.current.contains(target));
      const action = resultViewerKeyAction(event.key, event.defaultPrevented, targetIsControl, covered || outside);
      if (action === "close") onClose();
      else if (action === "previous" && onPrev) onPrev();
      else if (action === "next" && onNext) onNext();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [covered, onClose, onPrev, onNext]);

  const onPointerDown = (event: PointerEvent<HTMLDivElement>) => {
    if ((event.target as HTMLElement).closest("video, button")) return;
    swipeStart.current = { x: event.clientX, y: event.clientY };
  };
  const onPointerUp = (event: PointerEvent<HTMLDivElement>) => {
    if (!swipeStart.current) return;
    const dx = event.clientX - swipeStart.current.x;
    const dy = event.clientY - swipeStart.current.y;
    swipeStart.current = null;
    if (Math.abs(dx) > 56 && Math.abs(dx) > Math.abs(dy) * 1.4) {
      if (dx < 0 && onNext) onNext();
      else if (dx > 0 && onPrev) onPrev();
    }
  };

  return (
    <div ref={dialogRef} tabIndex={-1} className="ph-viewer-overlay" role="dialog" aria-modal="true" aria-label={result.name}
      onKeyDown={(event) => dialogRef.current && trapTabWithin(event, dialogRef.current)}>
      <header className="ph-viewer-top">
        <div className="ph-viewer-title">
          <strong>{result.name}</strong>
          <small>
            {index + 1} of {total} · {formatBytes(result.size)} · {timeAgo(result.created)}
            {result.draft ? " · Draft" : isPartial(result.name) ? " · Partial output" : ""}
          </small>
        </div>
        <button type="button" className="ph-close" aria-label="Close viewer" onClick={onClose}>✕</button>
      </header>

      <div className="ph-viewer-body" onPointerDown={onPointerDown} onPointerUp={onPointerUp} onPointerCancel={() => { swipeStart.current = null; }}>
        {onPrev && (
          <button type="button" className="ph-nav-arrow ph-nav-prev" aria-label="Previous result" onClick={onPrev}>‹</button>
        )}
        {result.kind === "video" ? (
          <video
            key={result.name}
            src={resultUrl(result.name)}
            poster={resultFrameUrl(result.name, 0, 640)}
            controls
            playsInline
            preload="metadata"
            className="ph-fullscreen-media"
          />
        ) : (
          <img
            key={result.name}
            src={resultUrl(result.name)}
            alt={result.name}
            className="ph-fullscreen-media"
          />
        )}
        {onNext && (
          <button type="button" className="ph-nav-arrow ph-nav-next" aria-label="Next result" onClick={onNext}>›</button>
        )}
      </div>

      <footer className="ph-viewer-footer">
        {draftJob && (
          <Button look="solid" emoji="💎" className="ph-wide-btn" disabled={fullQualityPending} onClick={() => void onFullQuality(draftJob.id)}>
            {fullQualityPending ? "Queueing…" : "Swap in full quality"}
          </Button>
        )}
        <div className="ph-viewer-bar">
          {result.kind === "video" && <button type="button" className="ph-act-btn" aria-label="Compress this video" onClick={onCompress}>
            <span aria-hidden>⇣</span><span>Compress</span>
          </button>}
          <button type="button" className="ph-act-btn" onClick={onSave}>
            <span aria-hidden>⬇️</span>
            <span>Save</span>
          </button>
          {shareAvailable && (
            <button type="button" className="ph-act-btn" onClick={() => void onShare()}>
              <span aria-hidden>📤</span>
              <span>Share</span>
            </button>
          )}
          <button type="button" className="ph-act-btn" disabled={swappingFurther} onClick={() => void onSwapFurther()}>
            <span aria-hidden>🔁</span>
            <span>{swappingFurther ? "Loading…" : "Swap again"}</span>
          </button>
          <button type="button" className="ph-act-btn ph-act-danger" onClick={onDelete}>
            <span aria-hidden>🗑️</span>
            <span>Delete</span>
          </button>
        </div>
      </footer>
    </div>
  );
}
