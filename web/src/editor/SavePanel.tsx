import { useRef, useState } from "react";
import { resultUrl } from "../api/client";
import { useStore } from "../store";
import { Button } from "../ui/ui";
import { outputSize, totalSeconds } from "./model";
import { useEditor, useTargets } from "./store";

const FORMAT_NAMES = { mp4: "MP4", webm: "WebM", gif: "GIF", png: "PNG", jpg: "JPG", webp: "WebP" } as const;

/** 0:12, or 1:02:03 for long ones. */
export function clock(seconds: number) {
  const safe = Number.isFinite(seconds) && seconds > 0 ? seconds : 0;
  const total = Math.round(safe), hours = Math.floor(total / 3600), minutes = Math.floor((total % 3600) / 60);
  const rest = String(total % 60).padStart(2, "0");
  return hours ? `${hours}:${String(minutes).padStart(2, "0")}:${rest}` : `${minutes}:${rest}`;
}

/** The fixed foot of the tools: saving, its progress and what came out. */
export function SavePanel() {
  const clips = useEditor((s) => s.clips), out = useEditor((s) => s.out), busy = useEditor((s) => s.busy), editId = useEditor((s) => s.editId);
  const targets = useTargets();
  const edits = useStore((s) => s.edits), edit = edits.find((other) => other.id === editId);
  const working = edits.filter((other) => other.state === "queued" || other.state === "running"); // also the ones from before "Start over"
  const swapResult = useStore((s) => s.swapResult);
  const openResult = useEditor((s) => s.openResult);
  const photo = clips[0] !== undefined && targets.get(clips[0].target_id)?.kind === "image";
  const size = clips.length ? outputSize({ clips, out }, targets) : null;
  const summary = [photo ? null : clock(totalSeconds(clips, targets)), size && `${size.width}×${size.height}`,
    FORMAT_NAMES[photo ? out.photo : out.format]].filter(Boolean).join(" · ");
  const [stopping, setStopping] = useState<Record<string, boolean>>({});
  const stoppingRef = useRef<Set<string>>(new Set());
  const stopEdit = (id: string) => {
    if (stoppingRef.current.has(id)) return;
    stoppingRef.current.add(id);
    setStopping((prev) => ({ ...prev, [id]: true }));
    void useEditor.getState().stop(id).finally(() => {
      stoppingRef.current.delete(id);
      setStopping((prev) => {
        const next = { ...prev };
        delete next[id];
        return next;
      });
    });
  };
  const result = edit?.state === "done" ? edit.result : null;

  return (
    <footer className="tool-foot">
      {working.map(({ id, name, progress, message }) => {
        const safe = Number.isFinite(progress) ? Math.min(1, Math.max(0, progress)) : 0;
        const pct = Math.round(safe * 100);
        return (
        <div className="tool-progress-box" key={id} title={name}>
          <div className="tool-progress" role="progressbar" aria-label={`Making ${name}`} aria-valuemin={0} aria-valuemax={100}
            aria-valuenow={pct} aria-valuetext={message}>
            <span style={{ width: `${safe * 100}%` }} />
          </div>
          <div className="tool-row">
            <p className="tool-status">{pct}% · {message}</p>
            <Button look="ghost" emoji="⏹️" disabled={Boolean(stopping[id])} onClick={() => stopEdit(id)}>{stopping[id] ? "Stopping…" : "Stop"}</Button>
          </div>
        </div>
        );
      })}
      {result && (
        <div className="tool-done">
          <div className="tool-done-head">
            <span aria-hidden>🎉</span><strong title={result}>{result}</strong>
            <button type="button" className="tool-close" title="Close" aria-label="Close this message" onClick={() => useEditor.setState({ editId: null })}>✕</button>
          </div>
          <Button look="solid" emoji="🎬" disabled={busy !== null} onClick={() => swapResult(result)}>Open in Studio</Button>
          <div className="tool-row">
            <Button emoji="✂️" title="Start a new edit with this file" disabled={busy !== null} onClick={() => openResult(result)}>Edit it</Button>
            <a className="btn btn-soft" href={resultUrl(result, true)} download>
              <span className="btn-emoji" aria-hidden>⬇️</span><span>Download</span>
            </a>
          </div>
        </div>
      )}
      {edit?.state === "error" && <p className="tool-error" role="alert">{edit.message}</p>}
      {edit?.state === "cancelled" && <p className="tool-status">{edit.message ? `${edit.message}. ` : ""}Nothing was saved.</p>}
      <Button look="solid" emoji="💾" className="tool-save" disabled={!clips.length || busy !== null} onClick={() => useEditor.getState().save()}>
        Save as new file
      </Button>
      <p className="tool-summary">{clips.length ? summary : "Add a file first, then save it here."}</p>
      {!result && <p className="tool-small">Your original files are never changed.</p>}
    </footer>
  );
}
