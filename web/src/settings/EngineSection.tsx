import { useEffect, useId, useState, type CSSProperties } from "react";
import { useStore } from "../store";
import { Button, Toggle } from "../ui/ui";
import { formatBytes } from "./format";

const NORMAL_THREADS = 2;

export function EngineSection() {
  const connected = useStore((s) => s.connected), engine = useStore((s) => s.engine), gpu = useStore((s) => s.gpu);
  const settings = useStore((s) => s.settings), changeSettings = useStore((s) => s.changeSettings);
  const [draft, setDraft] = useState(settings?.threads ?? NORMAL_THREADS);
  useEffect(() => { setDraft(settings?.threads ?? NORMAL_THREADS); }, [settings?.threads]);

  const tone = !connected ? "bad" : engine.state === "ready" ? "ok" : engine.state === "error" ? "bad" : "hot";
  const stateWord = !connected ? "Not connected" : engine.state === "ready" ? "Engine ready" : engine.state === "error" ? "Engine has a problem" : "Starting up";
  const stateLine = !connected ? "Recast's engine is not answering. Is it still running?"
    : engine.state === "ready" ? (engine.provider ? `Swaps run on ${engine.provider}.` : "Ready for swaps.")
    : engine.message || "Loading the models.";

  const applyThreads = async (value: number) => {
    const current = useStore.getState().settings;
    if (!current || current.threads === value) return;
    await changeSettings({ threads: value });
    const saved = useStore.getState().settings;
    if (saved && saved.threads !== value) setDraft(saved.threads);
  };
  const commit = () => { if (settings) void applyThreads(draft); };
  const setKeep = async (keep_models: boolean) => {
    if (!useStore.getState().settings) return;
    await changeSettings({ keep_models });
  };

  return (
    <section className="set-section" aria-labelledby="set-h-engine">
      <header className="set-section-head">
        <h2 id="set-h-engine"><span aria-hidden>⚡</span> Engine</h2>
        <p>What is doing the work right now, and how much of your computer it may use.</p>
      </header>
      <div className="set-facts">
        <EngineFact tone={tone} label={stateWord} line={stateLine} />
        <GpuFact gpu={gpu} ready={engine.state === "ready"} />
      </div>
      <div className="set-block">
        <h3 className="set-h3">How much work at once</h3>
        {settings ? (
          <div className="set-card set-stack">
            <Threads draft={draft} setDraft={setDraft} commit={commit} current={settings.threads} />
            <p className="set-hint">
              How many frames are swapped side by side. 2 is normal. More can be faster, but each one needs its own share of graphics memory.
            </p>
            <div>
              <Button look="ghost" emoji="↩️" disabled={draft === NORMAL_THREADS && settings.threads === NORMAL_THREADS}
                onClick={() => { setDraft(NORMAL_THREADS); void applyThreads(NORMAL_THREADS); }}>Back to 2</Button>
            </div>
            <hr className="set-rule" />
            <Toggle emoji="🧠" label="Keep models ready between swaps" checked={settings.keep_models}
              onChange={(on) => void setKeep(on)} hint="The next swap starts at once, but the graphics memory stays in use." />
          </div>
        ) : (
          <div className="set-card set-empty" role="status">
            <p>Waiting for the engine to send its settings. This page fills in as soon as the engine answers.</p>
          </div>
        )}
      </div>
    </section>
  );
}

function EngineFact({ tone, label, line }: { tone: "ok" | "hot" | "bad"; label: string; line: string }) {
  return (
    <div className="set-fact" data-tone={tone}>
      <span className="set-fact-top"><i className="set-dot" aria-hidden /> <strong>{label}</strong></span>
      <p>{line}</p>
    </div>
  );
}

function GpuFact({ gpu, ready }: { gpu: { name: string; memory_used: number; memory_total: number } | null; ready: boolean }) {
  if (!gpu) {
    return (
      <div className="set-fact">
        <span className="set-fact-top"><span aria-hidden>🖥️</span> <strong>No graphics card reported</strong></span>
        <p>{ready ? "Recast has not reported a graphics card. Swaps may run on the processor instead, which is much slower." : "It will show up here once the engine has started."}</p>
      </div>
    );
  }
  const share = gpu.memory_total > 0 ? Math.min(1, Math.max(0, gpu.memory_used / gpu.memory_total)) : 0;
  const free = Math.max(0, gpu.memory_total - gpu.memory_used);
  return (
    <div className="set-fact">
      <span className="set-fact-top"><span aria-hidden>🖥️</span> <strong>{gpu.name}</strong></span>
      <div className="set-meter" role="progressbar" aria-label="Graphics memory in use" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(share * 100)}>
        <span style={{ "--share": share } as CSSProperties} data-high={share > 0.9 || undefined} />
      </div>
      <p><span className="set-strong">{formatBytes(gpu.memory_used)}</span> of {formatBytes(gpu.memory_total)} in use · {formatBytes(free)} free</p>
    </div>
  );
}

function Threads({ draft, setDraft, commit, current }: { draft: number; setDraft: (value: number) => void; commit: () => void; current: number }) {
  const id = useId();
  const label = (value: number) => `${value} ${value === 1 ? "frame" : "frames"} at once${value === NORMAL_THREADS ? " (normal)" : ""}`;
  return (
    <>
      <div className="field" onPointerUp={commit} onPointerCancel={commit} onKeyUp={commit} onBlur={commit}>
        <label htmlFor={id}><span aria-hidden>🧵</span> Parallel work</label>
        <output htmlFor={id}>{draft === NORMAL_THREADS ? `${draft} · normal` : draft}</output>
        <input id={id} type="range" min={1} max={8} step={1} value={draft} aria-valuetext={label(draft)}
          aria-describedby={`${id}-hint`} style={{ "--fill": `${((draft - 1) / 7) * 100}%` } as CSSProperties}
          onChange={(event) => setDraft(Number(event.target.value))} />
      </div>
      <p id={`${id}-hint`} className="set-hint" role="status">
        {draft !== current ? `Let go to set parallel work to ${draft === 1 ? "1 frame" : `${draft} frames`} at once.` : label(draft)}
      </p>
    </>
  );
}
