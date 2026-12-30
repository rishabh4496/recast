import { useEffect, useId, useState, type CSSProperties } from "react";
import { api } from "../api/client";
import type { ServerSettings } from "../api/types";
import { useStore } from "../store";
import { Button, Segmented, Toggle } from "../ui/ui";
import { formatBytes } from "./format";

const NORMAL_THREADS = 3;

export function EngineSection() {
  const connected = useStore((s) => s.connected), engine = useStore((s) => s.engine), gpu = useStore((s) => s.gpu);
  const settings = useStore((s) => s.settings), changeSettings = useStore((s) => s.changeSettings);
  const [draft, setDraft] = useState(settings?.threads ?? NORMAL_THREADS);
  useEffect(() => { setDraft(settings?.threads ?? NORMAL_THREADS); }, [settings?.threads]);

  const tone = !connected ? "bad" : engine.state === "ready" ? "ok" : engine.state === "error" ? "bad" : "hot";
  const stateWord = !connected ? "Not connected" : engine.state === "ready" ? "Engine ready" : engine.state === "error" ? "Engine has a problem" : "Starting up";
  const stateLine = !connected ? "Recast's engine is not answering. Is it still running?"
    : engine.state === "ready" ? (settings?.engine === "tensorrt"
      ? settings.faster_note === "on"
        ? "TensorRT RTX is active on the NVIDIA CUDA GPU."
        : `TensorRT RTX is not active; swaps use CUDA. ${!settings.faster_installed ? "Install the faster engine first." : settings.faster_note === "off" ? "Restart Recast to apply it." : "The faster engine could not start. Check Recast's engine log for details."}`
      : engine.provider ? `Swaps run on ${engine.provider}.` : "Ready for swaps.")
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

  const [notice, setNotice] = useState<string | null>(null);
  const [pollError, setPollError] = useState<string | null>(null);
  const installed = settings?.faster_installed ?? false;
  const busy = settings?.faster_busy ?? false;
  useEffect(() => {
    if (!busy) { setPollError(null); return; }
    const timer = setInterval(() => {
      void api.settings().then((s) => { useStore.setState({ settings: s }); setPollError(null); })
        .catch(() => setPollError("Could not check the faster engine yet. Trying again."));
    }, 2000);
    return () => clearInterval(timer);
  }, [busy]);
  const chooseEngine = (choice: "cuda" | "tensorrt") => {
    if (choice === "tensorrt" && !installed) { setNotice("Install the faster engine first. Until then Recast uses CUDA."); return; }
    setNotice(null);
    void changeSettings({ engine: choice });
  };
  const changeFaster = async (action: "install" | "remove") => {
    setNotice(null);
    try {
      const next = action === "install" ? await api.installFaster() : await api.removeFaster();
      useStore.setState({ settings: next });
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "The faster engine could not be changed.");
    }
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
              How many frames are swapped side by side. {NORMAL_THREADS} is normal. More can be faster, but each one needs its own share of graphics memory.
            </p>
            <div>
              <Button look="ghost" emoji="↩️" disabled={draft === NORMAL_THREADS && settings.threads === NORMAL_THREADS}
                onClick={() => { setDraft(NORMAL_THREADS); void applyThreads(NORMAL_THREADS); }}>Back to {NORMAL_THREADS}</Button>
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
      <div className="set-block">
        <h3 className="set-h3">Processing engine</h3>
        {settings ? (
          <div className="set-card set-stack">
            <Segmented label="Processing engine" value={settings.engine} onChange={chooseEngine} options={[
              { value: "cuda", label: "CUDA", emoji: "🟢", hint: "The normal engine. Always works." },
              { value: "tensorrt", label: "TensorRT RTX", emoji: "⚡", hint: "Faster on RTX cards. Needs the optional install." },
            ]} />
            <p className="set-hint" role="status">{engineLine(settings, installed)}</p>
            {notice && <p className="set-hint" role="alert">{notice}</p>}
            {settings.engine === "tensorrt" && installed && (
              <>
                <Segmented label="Precision" value={settings.precision} onChange={(precision) => void changeSettings({ precision })} options={[
                  { value: "mixed", label: "Mixed", emoji: "🎯", hint: "Fastest with nearly the same picture. Recommended." },
                  { value: "fp32", label: "FP32", emoji: "🔬", hint: "Full precision. Slower." },
                  { value: "fp16", label: "FP16", emoji: "🪶", hint: "Half precision everywhere. Masks and faces can differ visibly." },
                ]} />
                <p className="set-hint">A new precision applies after Recast restarts, and its first start takes longer.</p>
              </>
            )}
            {busy ? (
              <>
                <p className="set-hint" role="status">Working on the faster engine. This can take a few minutes.</p>
                {pollError && <p className="set-hint" role="alert">{pollError}</p>}
              </>
            ) : installed ? (
              <div>
                <Button look="ghost" emoji="🗑️" disabled={!settings.faster_can_remove} onClick={() => void changeFaster("remove")}>Remove faster engine</Button>
                {!settings.faster_can_remove && <p className="set-hint">
                  {engine.state === "starting" ? "Wait for the engine to finish starting before removing it."
                    : "Choose CUDA and restart Recast before removing the faster engine."}
                </p>}
              </div>
            ) : (
              <div>
                <Button look="soft" emoji="📦" onClick={() => void changeFaster("install")}>Install faster engine</Button>
                <p className="set-hint">Optional. It downloads about 0.2 GB and needs 1 GB free. Recast works without it.</p>
              </div>
            )}
          </div>
        ) : null}
      </div>
    </section>
  );
}

function engineLine(s: ServerSettings, installed: boolean) {
  const running = s.faster_note === "on";
  if (s.engine === "cuda") return running ? "Swaps use the faster engine until Recast restarts." : "Swaps use CUDA. This is the normal choice.";
  if (!installed) return "Install the faster engine first. Until then Recast uses CUDA.";
  if (running) return "Swaps use the faster engine.";
  if (s.faster_note === "off") return "Applies after Recast restarts.";
  return "The faster engine could not start. Recast uses CUDA. Check Recast's engine log for details.";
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
