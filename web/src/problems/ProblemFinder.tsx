import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { resultFrameUrl } from "../api/client";
import type { Problem, Result, SwapOptions } from "../api/types";
import { useStore } from "../store";
import { Button, Panel, Segmented } from "../ui/ui";
import "./problems.css";

type Kind = Problem["kind"] | "all";
const labels: Record<Problem["kind"], { emoji: string; name: string }> = {
  missing: { emoji: "👻", name: "Face lost" },
  unswapped: { emoji: "🪞", name: "Original showing" },
  likeness: { emoji: "🎭", name: "Less like source" },
  flicker: { emoji: "⚡", name: "Flicker" },
};
const clock = (seconds: number) => `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, "0")}`;
const kinds: { value: Kind; label: string }[] = [
  { value: "all", label: "All" }, { value: "missing", label: "Lost" }, { value: "unswapped", label: "Original" },
  { value: "likeness", label: "Likeness" }, { value: "flicker", label: "Flicker" },
];
const methods = [
  { value: "harder" as const, label: "Look harder", hint: "Also finds faces that are hard to see, turned or upside down." },
  { value: "calmer" as const, label: "Calmer", hint: "The same settings with Steady video, against jumps and flashes." },
  { value: "studio" as const, label: "Studio settings", hint: "What is chosen in the Studio right now." },
];

export function ProblemFinder({ result, open, onClose, onJump, duration, currentOptions }: {
  result: Result; open: boolean; onClose: () => void; onJump: (start: number, end: number) => void;
  duration: number; currentOptions: SwapOptions | null;
}) {
  const scan = useStore((s) => s.problems[result.name]);
  const find = useStore((s) => s.findProblems), stop = useStore((s) => s.stopProblems), redo = useStore((s) => s.redoProblems);
  const [filter, setFilter] = useState<Kind>("all");
  const [selected, setSelected] = useState<string[]>([]);
  const [method, setMethod] = useState<"harder" | "calmer" | "studio">("harder");
  const [startFailed, setStartFailed] = useState(false);
  const [sending, setSending] = useState(false);
  const sendingRef = useRef(false);
  const currentResultRef = useRef(result.name);
  currentResultRef.current = result.name;
  const startScan = !scan;
  // The store answers false when the check could not start. The panel then offers a retry instead of waiting forever.
  const startFind = useCallback(() => {
    const target = result.name;
    setStartFailed(false);
    return find(target).then((started) => {
      if (!started && currentResultRef.current === target) setStartFailed(true);
    });
  }, [find, result.name]);
  useEffect(() => {
    setStartFailed(false);
    setFilter("all");
  }, [result.name]);
  useEffect(() => {
    if (open && startScan) void startFind();
  }, [open, startScan, startFind]);
  useEffect(() => {
    if (scan?.state === "done") setSelected(scan.problems.slice(0, 5).map((problem) => problem.id));
  }, [result.name, scan?.state]);

  const there = kinds.filter(({ value }) => value === "all" || scan?.problems.some((problem) => problem.kind === value));
  const activeFilter: Kind = there.some((item) => item.value === filter) ? filter : "all";
  const problems = useMemo(() => scan?.problems.filter((problem) => activeFilter === "all" || problem.kind === activeFilter) ?? [], [scan, activeFilter]);
  const picked = scan?.problems.filter((problem) => selected.includes(problem.id)) ?? [];
  // Picks the filter hides are still swapped, so the panel says how many.
  const hiddenPicks = picked.filter((problem) => !problems.includes(problem)).length;
  const selectedOptions = (): SwapOptions | null => {
    const base = scan?.options ?? currentOptions;
    if (!base) return null;
    if (method === "calmer") return { ...base, steady_video: true };
    if (method === "studio") return currentOptions;
    return { ...base, detection_threshold: 0.3, no_face: "retry_rotated", auto_rotate: true };
  };
  const sendRedo = async () => {
    const options = selectedOptions();
    if (!options || !picked.length || sendingRef.current) return;
    const target = result.name;
    sendingRef.current = true;
    setSending(true);
    try {
      const ok = await redo(target, picked.map(({ start, end }) => [start, end]), options);
      if (ok && currentResultRef.current === target) onClose();
    } finally {
      sendingRef.current = false;
      setSending(false);
    }
  };
  const seconds = (frame: number) => duration && scan?.frames ? duration * frame / scan.frames : frame / (scan?.fps || 25);
  if (!open) return null;
  return (
    <div className="stage-problems stage-ui" role="region" aria-label="Problem finder">
      <Panel title="Problem finder" emoji="🔎" actions={<Button look="ghost" aria-label="Close problem finder" onClick={onClose}>Close</Button>} className="problem-panel">
        <div className="problem-body">
        {!scan && startFailed ? (
          <div className="problem-empty" role="alert"><p>We could not start checking this video.</p>
            <Button emoji="🔎" onClick={() => void startFind()}>Try again</Button></div>
        ) : !scan || scan.state === "running" ? (
          <div className="problem-progress">
            <p>{scan?.message ?? "Getting ready"}</p>
            <div className="problem-progress-track" role="progressbar" aria-label="Frames checked" aria-valuemin={0} aria-valuemax={100}
              aria-valuenow={Math.round((scan?.progress ?? 0) * 100)}><span style={{ width: `${Math.round((scan?.progress ?? 0) * 100)}%` }} /></div>
            <Button look="ghost" emoji="⏹️" onClick={() => void stop(result.name)}>Stop scan</Button>
          </div>
        ) : scan.state === "error" ? (
          <div className="problem-empty" role="alert"><p>We could not check this video.</p><small>{scan.message}</small>
            {startFailed && <small role="alert">Could not start checking this video again.</small>}
            <Button emoji="🔎" onClick={() => void startFind()}>Try again</Button></div>
        ) : scan.state === "cancelled" ? (
          <div className="problem-empty"><p>The scan stopped.</p>
            {startFailed && <small role="alert">Could not start checking this video again.</small>}
            <Button emoji="🔎" onClick={() => void startFind()}>Check again</Button></div>
        ) : scan.problems.length === 0 ? (
          <div className="problem-empty"><p>✨ This video looks good. We didn’t find any problem frames.</p>
            {!scan.can_redo && scan.why_not && <small>{scan.why_not}</small>}</div>
        ) : (
          <>
            <div className="problem-summary">
              <p>{scan.problems.length} {scan.problems.length === 1 ? "place" : "places"} to look at</p>
              {scan.compared && <small>Compared with the original video.</small>}
              {!scan.can_redo && scan.why_not && <small>{scan.why_not}</small>}
            </div>
            <div className="problem-strip" aria-label="Problem places across the video">
              {scan.problems.map((problem) => <button key={problem.id} type="button" className={`problem-mark is-${problem.kind}`}
                style={{ left: `${problem.start / Math.max(1, scan.frames) * 100}%`, width: `${Math.max(1, (problem.end - problem.start) / Math.max(1, scan.frames) * 100)}%` }}
                aria-label={`${labels[problem.kind].name} at ${clock(seconds(problem.start))}`} title={`${labels[problem.kind].name} · ${clock(seconds(problem.start))}`}
                onClick={() => onJump(seconds(problem.start), seconds(problem.end))} />)}
            </div>
            {there.length > 2 && <Segmented label="Filter problems" value={activeFilter} options={there} onChange={setFilter} />}
            <div className="problem-list">
              {problems.map((problem) => <ProblemRow key={problem.id} problem={problem} name={result.name} selected={selected.includes(problem.id)}
                disabled={!scan.can_redo} start={seconds(problem.start)} end={seconds(problem.end)} onToggle={() => setSelected((before) =>
                  before.includes(problem.id) ? before.filter((id) => id !== problem.id) : [...before, problem.id])}
                onJump={() => onJump(seconds(problem.start), seconds(problem.end))} />)}
              {problems.length === 0 && <small>No problems of this kind.</small>}
            </div>
            {scan.can_redo && <div className="problem-redo">
              <Segmented label="How to swap again" value={method} options={methods} onChange={setMethod} />
              <small>{methods.find(({ value }) => value === method)?.hint}</small>
              <Button look="solid" emoji="🔁" disabled={!picked.length || !selectedOptions() || sending} onClick={() => void sendRedo()}>
                {sending ? "Starting…" : `Swap these ${picked.length} ${picked.length === 1 ? "place" : "places"} again`}
              </Button>
              {hiddenPicks > 0 && <small>Includes {hiddenPicks} hidden by the filter above.</small>}
            </div>}
          </>
        )}
        </div>
      </Panel>
    </div>
  );
}

function ProblemRow({ problem, name, selected, disabled, start, end, onToggle, onJump }: {
  problem: Problem; name: string; selected: boolean; disabled: boolean; start: number; end: number;
  onToggle: () => void; onJump: () => void;
}) {
  const kind = labels[problem.kind];
  return (
    <article className="problem-row">
      <label className="problem-check"><input type="checkbox" checked={selected} disabled={disabled} onChange={onToggle}
        aria-label={`Select ${kind.name} at ${clock(start)} to swap again`} /></label>
      <button type="button" className="problem-thumb" onClick={onJump} aria-label={`Play ${kind.name} from ${clock(start)} to ${clock(end)}`}>
        <img src={resultFrameUrl(name, problem.start, 240)} alt="" loading="lazy" />
        <span aria-hidden>{kind.emoji}</span>
      </button>
      <button type="button" className="problem-description" onClick={onJump}>
        <strong>{kind.name}</strong><small>{clock(start)} · {problem.note}</small>
      </button>
      <span className="problem-score" title="How strong the warning is">{Math.round(problem.score * 100)}%</span>
    </article>
  );
}
