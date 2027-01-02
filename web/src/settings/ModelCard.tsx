import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import type { ManagedModel, ModelKind } from "../api/types";
import type { ModelCard as ModelCopyCard } from "../controls/modelInfo";
import { Button } from "../ui/ui";
import { errorText, formatBytes } from "./format";

type ActionKind = "download" | "stop" | "remove";
type FocusTarget = "download" | "stop" | "delete" | "cancel" | null;

const listFormat = new Intl.ListFormat("en", { style: "long", type: "conjunction" });

function formatMbPair(done: number, total: number): string {
  const toMb = (value: number) => (Math.max(0, value) / (1024 * 1024)).toFixed(1);
  if (total <= 0) return `${toMb(done)} MB`;
  return `${toMb(done)} / ${toMb(total)} MB`;
}

function formatDownloadSize(mb: number): string {
  if (!Number.isFinite(mb) || mb <= 0) return "";
  return formatBytes(mb * 1024 * 1024);
}

function formatEta(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds <= 0) return "";
  const total = Math.ceil(seconds);
  if (total < 60) return `${total} s left`;
  const mins = Math.floor(total / 60);
  const secs = total % 60;
  if (mins < 60) return secs > 0 ? `${mins} min ${secs} s left` : `${mins} min left`;
  const hours = Math.floor(mins / 60);
  const remMins = mins % 60;
  return remMins > 0 ? `${hours} h ${remMins} min left` : `${hours} h left`;
}

function downloadPercent(done: number, total: number): number {
  if (total <= 0) return 0;
  return Math.min(100, Math.max(0, Math.round((done / total) * 100)));
}

export function ModelCard({
  model,
  copy,
  inUse,
  takesAlongNames,
  readOnly,
  onDownload,
  onStop,
  onRemove,
}: {
  model: ManagedModel;
  copy: ModelCopyCard;
  inUse: boolean;
  takesAlongNames: string[];
  readOnly: boolean;
  onDownload: (kind: ModelKind, id: string) => Promise<void>;
  onStop: (kind: ModelKind, id: string) => Promise<void>;
  onRemove: (kind: ModelKind, id: string) => Promise<void>;
}) {
  const titleId = useId();
  const busyId = useId();
  const confirmId = useId();
  const [confirming, setConfirming] = useState(false);
  const [pendingAction, setPendingAction] = useState<ActionKind | null>(null);
  const [localError, setLocalError] = useState<{ action: ActionKind; message: string } | null>(null);

  const pendingFocus = useRef<FocusTarget>(null);
  const downloadBtnRef = useRef<HTMLButtonElement | null>(null);
  const stopBtnRef = useRef<HTMLButtonElement | null>(null);
  const deleteBtnRef = useRef<HTMLButtonElement | null>(null);
  const cancelBtnRef = useRef<HTMLButtonElement | null>(null);
  const mountedRef = useRef(true);
  const actionBusyRef = useRef(false);

  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);

  // Close inline delete confirmation if the model becomes unavailable for deletion.
  useEffect(() => {
    if (confirming && (!model.installed || model.standard || model.download !== null || model.busy !== null)) {
      setConfirming(false);
    }
  }, [confirming, model.busy, model.download, model.installed, model.standard]);

  // Drop stale local errors once the action they describe is no longer valid for the model's current state.
  useEffect(() => {
    if (!localError) return;
    const isActiveNow = model.download !== null;
    if (
      (localError.action === "download" && (model.installed || isActiveNow)) ||
      (localError.action === "remove" && (!model.installed || isActiveNow)) ||
      (localError.action === "stop" && !isActiveNow)
    ) {
      setLocalError(null);
    }
  }, [localError, model.download, model.installed]);

  // Move focus to the sensible control after actions that swap or toggle buttons.
  useEffect(() => {
    const target = pendingFocus.current;
    if (!target) return;
    const node =
      target === "download" ? downloadBtnRef.current
        : target === "stop" ? stopBtnRef.current
          : target === "delete" ? deleteBtnRef.current
            : cancelBtnRef.current;
    if (node) {
      pendingFocus.current = null;
      node.focus();
      return;
    }
    // Clear stale target once the action has settled if that button is not present.
    if (pendingAction === null) pendingFocus.current = null;
  });

  const download = model.download;
  const isWaiting = download?.state === "waiting";
  const isDownloading = download?.state === "downloading";
  const isBuilding = download?.state === "building";
  const isActive = download !== null;
  const percent = download ? downloadPercent(download.done, download.total) : 0;

  const badge = isWaiting
    ? { emoji: "⏳", text: "Waiting", tone: "working" }
    : isDownloading
      ? { emoji: "⬇️", text: `Downloading ${percent}%`, tone: "working" }
      : isBuilding
        ? { emoji: "⚙️", text: "Building", tone: "working" }
        : model.installed
          ? { emoji: "✅", text: "Ready", tone: "ready" }
          : { emoji: "⬇️", text: "Not downloaded", tone: "idle" };

  const sizeLabel = model.installed && model.bytes > 0
    ? formatBytes(model.bytes)
    : !model.installed && model.download_mb > 0
      ? formatDownloadSize(model.download_mb)
      : "";

  const downloadSize = formatDownloadSize(model.download_mb);
  const shownError = localError?.message ?? model.error;
  const canStop = isWaiting || isDownloading;
  const working = pendingAction !== null;

  const runAction = async (action: ActionKind, fn: () => Promise<void>, afterSuccess?: () => void) => {
    if (actionBusyRef.current) return;
    actionBusyRef.current = true;
    setLocalError(null);
    setPendingAction(action);
    try {
      await fn();
      afterSuccess?.();
    } catch (caught) {
      if (mountedRef.current) setLocalError({ action, message: errorText(caught) });
    } finally {
      actionBusyRef.current = false;
      if (mountedRef.current) setPendingAction(null);
    }
  };

  const handleDownload = () =>
    runAction("download", () => onDownload(model.kind, model.id), () => {
      if (mountedRef.current) pendingFocus.current = "stop";
    });

  const handleStop = () =>
    runAction("stop", () => onStop(model.kind, model.id), () => {
      if (mountedRef.current) pendingFocus.current = "download";
    });

  const openConfirm = () => {
    setLocalError(null);
    setConfirming(true);
    pendingFocus.current = "cancel";
  };

  const closeConfirm = () => {
    setConfirming(false);
    pendingFocus.current = "delete";
  };

  const handleConfirmKey = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Escape" && !working) {
      event.preventDefault();
      event.stopPropagation();
      closeConfirm();
    }
  };

  const handleRemove = () =>
    runAction("remove", () => onRemove(model.kind, model.id), () => {
      if (mountedRef.current) {
        setConfirming(false);
        pendingFocus.current = "download";
      }
    });

  const handleRetry = () => {
    if (localError?.action === "remove" && model.installed && !isActive) {
      void handleRemove();
      return;
    }
    if (localError?.action === "stop" && isActive) {
      void handleStop();
      return;
    }
    if (!model.installed && !isActive) void handleDownload();
  };

  const eta = isDownloading && download && download.speed > 0 && download.total > download.done
    ? formatEta((download.total - download.done) / download.speed)
    : "";
  const speedText = isDownloading && download && download.speed > 0
    ? `${formatBytes(download.speed)}/s`
    : "";

  const deleteSummary = model.bytes > 0
    ? `Delete ${copy.name}? This frees ${formatBytes(model.bytes)}.`
    : `Delete ${copy.name}?`;

  return (
    <li
      className="mod-card"
      aria-labelledby={titleId}
      data-state={badge.tone}
      data-confirming={confirming || undefined}
      data-error={shownError ? true : undefined}
    >
      <div className="mod-card-top">
        <span className="mod-card-emoji" aria-hidden>{copy.emoji}</span>
        <div className="mod-card-heading">
          <div className="mod-card-title-row">
            <h4 id={titleId} className="mod-card-name">{copy.name}</h4>
            {inUse && <span className="mod-chip mod-chip-use">In use</span>}
          </div>
          {copy.line && <p className="mod-card-line">{copy.line}</p>}
        </div>
      </div>

      <div className="mod-card-meta">
        <span className={`set-badge mod-badge mod-badge-${badge.tone}`}>
          <span aria-hidden>{badge.emoji}</span> {badge.text}
        </span>
        {sizeLabel && <span className="mod-card-size mono">{sizeLabel}</span>}
      </div>

      {isActive && download && (
        <div className="mod-progress-wrap">
          {isDownloading ? (
            <>
              <div
                className="mod-progress"
                role="progressbar"
                aria-label={`Downloading ${copy.name}`}
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={percent}
                aria-valuetext={`${percent}% done, ${formatMbPair(download.done, download.total)}`}
              >
                <span className="mod-progress-fill mod-progress-shimmer" style={{ width: `${percent}%` }} />
              </div>
              <div className="mod-progress-meta mono">
                <span>{formatMbPair(download.done, download.total)}</span>
                {speedText && <span>{speedText}</span>}
                {eta && <span>{eta}</span>}
              </div>
            </>
          ) : isBuilding ? (
            <>
              <div
                className="mod-progress"
                role="progressbar"
                aria-label={`Building ${copy.name}`}
                aria-valuetext="Making it on your computer, about a minute"
              >
                <span className="mod-progress-fill mod-progress-endless" />
              </div>
              <p className="mod-progress-note">Making it on your computer, about a minute</p>
            </>
          ) : (
            <>
              <div
                className="mod-progress"
                role="progressbar"
                aria-label={`Waiting to download ${copy.name}`}
                aria-valuetext="Waiting to start"
              >
                <span className="mod-progress-fill mod-progress-waiting" />
              </div>
              <p className="mod-progress-note">Waiting to start…</p>
            </>
          )}
        </div>
      )}

      {shownError && (
        <div className="mod-card-error" role="alert">
          <p><span aria-hidden>⚠️</span> <span>{shownError}</span></p>
          {!readOnly && !isActive && (
            <Button look="ghost" emoji="🔄" disabled={working} onClick={handleRetry}>
              Try again
            </Button>
          )}
        </div>
      )}

      {confirming && !readOnly ? (
        <div
          id={confirmId}
          className="mod-confirm"
          role="group"
          aria-label={`Delete ${copy.name}`}
          onKeyDown={handleConfirmKey}
        >
          <p className="mod-confirm-title"><span aria-hidden>⚠️</span> <span>{deleteSummary}</span></p>
          {takesAlongNames.length > 0 && (
            <p className="mod-confirm-note">This also removes {listFormat.format(takesAlongNames)}.</p>
          )}
          <p className="mod-confirm-note">It can be downloaded again at any time.</p>
          <div className="mod-card-actions">
            <Button
              className="set-danger-btn"
              emoji="🗑️"
              disabled={working}
              onClick={() => void handleRemove()}
            >
              {pendingAction === "remove" ? "Deleting…" : "Delete"}
            </Button>
            <button
              ref={cancelBtnRef}
              type="button"
              className="btn btn-soft"
              disabled={working}
              onClick={closeConfirm}
            >
              <span className="btn-emoji" aria-hidden>✋</span>
              <span>Keep</span>
            </button>
          </div>
        </div>
      ) : (model.standard || !readOnly) ? (
        <div className="mod-card-foot">
          {model.standard && (
            <span className="mod-standard"><span aria-hidden>🛡️</span> Part of the standard setup</span>
          )}
          {!readOnly && (
            <div className="mod-card-actions">
              {isActive ? (
                canStop && (
                  <button
                    ref={stopBtnRef}
                    type="button"
                    className="btn btn-soft"
                    aria-label={`Stop downloading ${copy.name}`}
                    disabled={working}
                    onClick={() => void handleStop()}
                  >
                    <span className="btn-emoji" aria-hidden>⏹️</span>
                    <span>{pendingAction === "stop" ? "Stopping…" : "Stop"}</span>
                  </button>
                )
              ) : !model.installed ? (
                <button
                  ref={downloadBtnRef}
                  type="button"
                  className="btn btn-solid"
                  aria-label={downloadSize ? `Download ${copy.name} (${downloadSize})` : `Download ${copy.name}`}
                  disabled={working}
                  onClick={() => void handleDownload()}
                >
                  <span className="btn-emoji" aria-hidden>⬇️</span>
                  <span>{pendingAction === "download" ? "Starting…" : downloadSize ? `Download (${downloadSize})` : "Download"}</span>
                </button>
              ) : !model.standard ? (
                <>
                  <button
                    ref={deleteBtnRef}
                    type="button"
                    className="btn btn-soft mod-delete-btn"
                    aria-label={`Delete ${copy.name}`}
                    aria-describedby={model.busy ? busyId : undefined}
                    disabled={working || model.busy !== null}
                    onClick={openConfirm}
                  >
                    <span className="btn-emoji" aria-hidden>🗑️</span>
                    <span>Delete</span>
                  </button>
                  {model.busy && <span id={busyId} className="mod-busy-note">{model.busy}</span>}
                </>
              ) : null}
            </div>
          )}
        </div>
      ) : null}
    </li>
  );
}
