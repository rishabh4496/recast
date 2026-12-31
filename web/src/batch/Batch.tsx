import { useEffect, useMemo, useState } from "react";
import { missingFor, useStore } from "../store";
import { Button, Panel } from "../ui/ui";
import { ClipBoard } from "./ClipBoard";
import { PresetBar } from "./PresetBar";
import { Queue } from "./Queue";
import { SetupEditor } from "./SetupEditor";
import "./batch.css";

export function Batch() {
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [name, setName] = useState("Batch swap");
  const targets = useStore((s) => s.targets);
  const skipped = useStore((s) => s.skipped);
  const starting = useStore((s) => s.starting);
  const trims = useStore((s) => s.trims);
  const startBatch = useStore((s) => s.startBatch);
  useEffect(() => {
    const available = new Set(targets.map((target) => target.id));
    setSelectedIds((ids) => ids.filter((id) => available.has(id)));
  }, [targets]);
  const activeTargets = useMemo(() => targets.filter((target) => !skipped[target.id]), [targets, skipped]);
  const totalFrames = useMemo(() => activeTargets.reduce((sum, target) => {
    const trim = trims[target.id];
    return sum + (trim ? trim[1] - trim[0] : target.frames);
  }, 0), [activeTargets, trims]);
  const blocker = useStore((state) => {
    if (!state.targets.length) return "Add a clip before starting a batch.";
    const included = state.targets.filter((target) => !state.skipped[target.id]);
    if (!included.length) return "Include at least one clip in the batch.";
    for (const target of included) {
      const missing = missingFor(state, target.id);
      if (missing) return `${target.name}: ${missing}`;
    }
    if (state.engine.state !== "ready") return `The engine is not ready yet: ${state.engine.message}`;
    return null;
  });
  const setPage = useStore((s) => s.setPage);
  const firstBlocked = useStore((state) => state.targets.find((target) =>
    !state.skipped[target.id] && Boolean(missingFor(state, target.id)))?.id ?? null);
  const working = useStore((s) => s.jobs.some((job) => job.state === "running" || job.state === "queued"));
  const canStart = activeTargets.length > 0 && blocker === null && !starting;

  const run = () => {
    if (!canStart) return;
    void startBatch(activeTargets.map((target) => target.id), name.trim() || undefined);
  };
  const fix = () => {
    if (!firstBlocked) return;
    useStore.getState().selectTarget(firstBlocked);
    setPage("studio");
  };

  return (
    <Panel className="bat-panel">
      <div className="bat-scroll">
        <header className="bat-header">
          <div className="bat-title-block">
            <span className="bat-orbit" aria-hidden>🪐</span>
            <div>
              <h1>Batch</h1>
              <p>Swap many clips in one go, with the same settings or with their own.</p>
            </div>
          </div>
          <div className="bat-launch">
            <label className="bat-name-field">
              <span>Batch name</span>
              <input value={name} maxLength={80} onChange={(event) => setName(event.target.value)} placeholder="Name this run" />
            </label>
            <div className="bat-launch-main">
              <Button look="solid" emoji="🚀" className="bat-start" disabled={!canStart} onClick={run}>
                {starting ? "Starting…" : `Swap ${activeTargets.length} ${activeTargets.length === 1 ? "clip" : "clips"}`}
              </Button>
              <span className="bat-total">{totalFrames.toLocaleString()} {totalFrames === 1 ? "frame" : "frames"}</span>
            </div>
            {blocker ? (
              <div className="bat-blocker" role="status">
                <span>{blocker}</span>
                {firstBlocked && <Button look="ghost" emoji="🛠️" onClick={fix}>Fix in studio</Button>}
              </div>
            ) : (
              <p className="bat-ready-note">Clips are swapped one after another, in this order.</p>
            )}
          </div>
        </header>

        <div className="bat-columns">
          <div className="bat-side">
            {working && <Queue />}
            <ClipBoard selectedIds={selectedIds} onSelectionChange={setSelectedIds} />
            {!working && <Queue />}
          </div>
          <aside className="bat-side">
            <SetupEditor targetIds={selectedIds} />
            <PresetBar targetIds={selectedIds} />
          </aside>
        </div>
      </div>
    </Panel>
  );
}
