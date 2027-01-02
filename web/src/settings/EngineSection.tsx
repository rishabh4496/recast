import { useEffect, useId, useRef, useState, type CSSProperties } from "react";
import { api } from "../api/client";
import type { ServerSettings } from "../api/types";
import { useStore } from "../store";
import { Button, Segmented, Toggle } from "../ui/ui";
import { SettingInfo } from "../ui/SettingInfo";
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
        ? `Startup summary reports TensorRT RTX active. Status is not per-model; compatible sessions may fall back to ${engine.provider || "the available provider"}.`
        : `TensorRT RTX is not reported active at startup; Recast uses ${engine.provider || "the available provider"}. ${!settings.faster_installed ? "Install the faster engine first." : settings.faster_note === "off" ? "Restart Recast to apply it." : "The startup summary can reflect one model failure even if other sessions started. Check Recast's runtime log in its data/logs folder."}`
      : engine.provider ? `Swaps run on ${engine.provider}.` : "Ready for swaps.")
    : engine.message || "Loading the models.";

  const threadsTicket = useRef(0);
  const threadsInFlight = useRef(false);
  const applyThreads = async (value: number) => {
    const current = useStore.getState().settings;
    if (!current || (current.threads === value && !threadsInFlight.current)) return;
    const ticket = ++threadsTicket.current;
    threadsInFlight.current = true;
    try {
      await changeSettings({ threads: value });
    } finally {
      if (ticket === threadsTicket.current) threadsInFlight.current = false;
    }
    if (ticket !== threadsTicket.current) return;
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
  const [fasterPending, setFasterPending] = useState(false);
  const fasterBusyRef = useRef(false);
  const installed = settings?.faster_installed ?? false;
  const busy = settings?.faster_busy ?? false;
  useEffect(() => {
    if (!busy) { setPollError(null); return; }
    let alive = true;
    let inFlight = false;
    const timer = setInterval(() => {
      if (inFlight) return;
      inFlight = true;
      void api.settings().then((fresh) => {
        if (!alive) return;
        // Only the faster-engine fields: an answer read before a change must not undo that change.
        useStore.setState((state) => (state.settings ? {
          settings: {
            ...state.settings,
            faster_installed: fresh.faster_installed, faster_busy: fresh.faster_busy,
            faster_note: fresh.faster_note, faster_can_remove: fresh.faster_can_remove,
          },
        } : {}));
        setPollError(null);
      })
        .catch(() => { if (alive) setPollError("Could not check the faster engine yet. Trying again."); })
        .finally(() => { inFlight = false; });
    }, 2000);
    return () => { alive = false; clearInterval(timer); };
  }, [busy]);
  const chooseEngine = (choice: "cuda" | "tensorrt") => {
    if (choice === "tensorrt" && !installed) { setNotice("Install the faster engine first. Until then Recast uses CUDA."); return; }
    setNotice(null);
    void changeSettings({ engine: choice });
  };
  const changeFaster = async (action: "install" | "remove") => {
    if (fasterBusyRef.current) return;
    fasterBusyRef.current = true;
    setFasterPending(true);
    setNotice(null);
    try {
      const next = action === "install" ? await api.installFaster() : await api.removeFaster();
      useStore.setState((state) => (state.settings ? {
        settings: {
          ...state.settings,
          faster_installed: next.faster_installed, faster_busy: next.faster_busy,
          faster_note: next.faster_note, faster_can_remove: next.faster_can_remove,
        },
      } : { settings: next }));
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "The faster engine could not be changed.");
    } finally {
      fasterBusyRef.current = false;
      setFasterPending(false);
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
      <GpuFact gpu={gpu} ready={engine.state === "ready"} provider={engine.provider} />
      </div>
      <div className="set-block">
        <h3 className="set-h3">How much work at once</h3>
        {settings ? (
          <div className="set-card set-stack">
            <Threads draft={draft} setDraft={setDraft} commit={commit} current={settings.threads} />
            <p className="set-hint">
              Controls how many frames can be worked on together. {NORMAL_THREADS} is the standard setting.
            </p>
            <SettingInfo label="Parallel work" what="This sets worker concurrency for frame processing; it does not create a fixed number of GPU lanes."
              benefits={["More workers can overlap parts of the video pipeline."]}
              tradeoffs={["More workers use more CPU and memory, and can increase graphics-memory pressure.", "If swaps run out of graphics memory, try 1 or 2 workers."]} />
            <div>
              <Button look="ghost" emoji="↩️" disabled={draft === NORMAL_THREADS && settings.threads === NORMAL_THREADS}
                onClick={() => { setDraft(NORMAL_THREADS); void applyThreads(NORMAL_THREADS); }}>Back to {NORMAL_THREADS}</Button>
            </div>
            <hr className="set-rule" />
            <Toggle emoji="🧠" label="Keep models ready between swaps" checked={settings.keep_models}
              onChange={(on) => void setKeep(on)} hint="Avoids reloading common models between swaps, but keeps graphics memory in use." />
            <SettingInfo label="Keep models ready between swaps" what="Keeps the common model sessions loaded for later previews and jobs."
              benefits={["Reduces model reload delays between swaps."]}
              tradeoffs={["Uses graphics memory while Recast is idle.", "Turn it off if another app needs more graphics memory; the next swap may take longer to load models."]} />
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
              { value: "cuda", label: "CUDA", emoji: "🟢", hint: "Uses CUDA when an NVIDIA device is detected at startup; CPU is selected if no CUDA device is available." },
              { value: "tensorrt", label: "TensorRT RTX", emoji: "⚡", hint: "Selected by default when installed; accelerates compatible ONNX models on supported NVIDIA RTX hardware." },
            ]} />
            <p className="set-hint" role="status">{engineLine(settings, installed)}</p>
            <SettingInfo label="Processing engine" what="TensorRT RTX is selected by default on first run when its package is ready. CUDA remains available; unsupported models use the base provider selected at startup (CUDA when detected, otherwise CPU)."
              benefits={["TensorRT RTX may improve throughput for some compatible models."]}
              tradeoffs={["Setup needs 1 GB free, and compiled model caches can use several more GB. First use can take longer while a model engine is built.", "This Recast build's default portable targets do not include RTX 20-series (Turing) GPUs.", "CLIP and DMDNet use separate PyTorch paths, not TensorRT RTX."]}
              note={<span>Compatibility depends on GPU generation and driver. Check NVIDIA's <a href="https://docs.nvidia.com/deeplearning/tensorrt-rtx/latest/getting-started/support-matrix.html" target="_blank" rel="noreferrer">TensorRT RTX support matrix</a>.</span>} />
            {notice && <p className="set-hint" role="alert">{notice}</p>}
            {settings.engine === "tensorrt" && installed && (
              <>
                <Segmented label="Precision" value={settings.precision} onChange={(precision) => void changeSettings({ precision })} options={[
                  { value: "mixed", label: "Mixed", emoji: "🎯", hint: "Keeps selected sensitive regions in FP32; many other models use the same graph as FP16." },
                  { value: "fp32", label: "FP32", emoji: "🔬", hint: "Uses the precision already present in each model graph." },
                  { value: "fp16", label: "FP16", emoji: "🪶", hint: "Converts supported operations to FP16; some operations stay FP32 for compatibility." },
                ]} />
                <p className="set-hint">A new precision applies after Recast restarts, and its first start takes longer.</p>
                <SettingInfo label="TensorRT precision" what="This choice only affects TensorRT RTX. CUDA ignores it. Mixed keeps selected sensitive regions in FP32; many other models use the same converted graph as FP16."
                  benefits={["Reduced precision may use less memory or run faster on supported models."]}
                  tradeoffs={["Mixed and FP16 can change masks or facial details.", "FP32 can be slower, and changing precision rebuilds affected model engines on first use."]}
                  note="FP32 uses each model graph's existing data types. Recast's optimized InSwapper and GPEN graphs can already contain FP16 operations even when FP32 is selected." />
              </>
            )}
            {busy ? (
              <>
                <p className="set-hint" role="status">Working on the faster engine. This can take a few minutes.</p>
                {pollError && <p className="set-hint" role="alert">{pollError}</p>}
              </>
            ) : installed ? (
              <div>
                <Button look="ghost" emoji="🗑️" disabled={!settings.faster_can_remove || fasterPending} onClick={() => void changeFaster("remove")}>{fasterPending ? "Removing…" : "Remove faster engine"}</Button>
                {!settings.faster_can_remove && <p className="set-hint">
                  {engine.state === "starting" ? "Wait for the engine to finish starting before removing it."
                    : "Choose CUDA and restart Recast before removing the faster engine."}
                </p>}
              </div>
            ) : (
              <div>
                <Button look="soft" emoji="📦" disabled={fasterPending} onClick={() => void changeFaster("install")}>{fasterPending ? "Starting…" : "Install faster engine"}</Button>
                <p className="set-hint">Optional. It downloads about 0.2 GB and needs 1 GB free. Recast works without it. A compatible NVIDIA RTX GPU is required to use it.</p>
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
  const baseProvider = "CUDA when detected at startup, otherwise CPU";
  if (s.engine === "cuda") return running ? "CUDA is selected; TensorRT RTX may keep running for compatible models until Recast restarts." : "CUDA is selected. CPU is used at startup only if no CUDA device is detected.";
  if (!installed) return `TensorRT RTX is not installed. Recast uses its base provider (${baseProvider}) until the runtime is installed and Recast restarts.`;
  if (running) return `Startup summary reports TensorRT RTX active. Status is not per-model; compatible sessions may fall back to ${baseProvider}.`;
  if (s.faster_note === "off") return "TensorRT RTX is selected and will take effect after Recast restarts.";
  return `The startup summary reports a TensorRT RTX issue. It is not per-model, so some sessions may still use TensorRT RTX. Other work uses ${baseProvider}. Check Recast's runtime log in its data/logs folder.`;
}

function EngineFact({ tone, label, line }: { tone: "ok" | "hot" | "bad"; label: string; line: string }) {
  return (
    <div className="set-fact" data-tone={tone}>
      <span className="set-fact-top"><i className="set-dot" aria-hidden /> <strong>{label}</strong></span>
      <p>{line}</p>
    </div>
  );
}

function GpuFact({ gpu, ready, provider }: { gpu: { name: string; memory_used: number; memory_total: number } | null; ready: boolean; provider: string | null }) {
  if (!gpu) {
    return (
      <div className="set-fact">
        <span className="set-fact-top"><span aria-hidden>🖥️</span> <strong>{ready && provider === "CPU" ? "Using the processor" : "GPU details unavailable"}</strong></span>
        <p>{ready && provider === "CPU" ? "No CUDA device was detected when the engine started." : "GPU memory details appear when Recast reports an active CUDA device."}</p>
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
      <p><span className="set-strong">{formatBytes(gpu.memory_used)}</span> of {formatBytes(gpu.memory_total)} in use across the system · {formatBytes(free)} free. Other apps are included.</p>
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
