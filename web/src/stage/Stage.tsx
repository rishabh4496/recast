import { useEffect, useRef, useState, type DragEvent } from "react";
import type { PreviewTimings, Target } from "../api/types";
import { PaintBar } from "../paint/PaintBar";
import { currentSelection, useRunningJob, useStore, useTarget } from "../store";
import { Button } from "../ui/ui";
import { Picture, planeWidth, useStill, type Mode } from "./Picture";
import { ResultView } from "./ResultView";
import { Loupe, MiniMap, ZoomBar } from "./ViewTools";
import { Viewport } from "./viewport";
import "./stage.css";

const MODES: { id: Mode; label: string; emoji: string }[] = [
  { id: "swapped", label: "Swapped", emoji: "✨" },
  { id: "split", label: "Split", emoji: "🌗" },
  { id: "side", label: "Side by side", emoji: "👯" },
  { id: "original", label: "Original", emoji: "🙂" },
];
const isMedia = (file: File) => /^(image|video)\//.test(file.type) || /\.(mkv|avi|mov|webm|heic|avif)$/i.test(file.name);
const isTyping = (event: Event) => event.target instanceof Element && (event.target.matches("textarea, select, input:not([type=range], [type=checkbox])") || (event.target instanceof HTMLElement && event.target.isContentEditable));
const hasOverlay = () => Boolean(document.querySelector("[role=dialog], dialog[open], [aria-modal=true], .menu-panel, .tl-keys-pop"));

/** Larger or smaller by a step that feels the same at every size. */
function stepBrush(step: 1 | -1) {
  const { brush, setBrush } = useStore.getState();
  setBrush({ size: step > 0 ? Math.max(brush.size * 1.15, brush.size + 0.005) : Math.min(brush.size / 1.15, brush.size - 0.005) });
}

export function Stage() {
  const [viewport] = useState(() => new Viewport());
  const root = useRef<HTMLElement>(null);
  const target = useTarget();
  const result = useStore((s) => s.results.find((item) => item.name === s.viewing) ?? null);
  const calm = useStore((s) => s.calm);
  const drop = useDrop();
  useEffect(() => viewport.attach(root.current!), [viewport]);
  useEffect(() => { viewport.onBrush = stepBrush; }, [viewport]);
  useEffect(() => { viewport.calm = calm; }, [viewport, calm]);
  useEffect(() => {
    const press = (event: KeyboardEvent) => {
      if (isTyping(event) || hasOverlay()) return;
      const state = useStore.getState();
      const canPaint = !state.viewing && Boolean(state.targetId);
      const key = event.key.toLowerCase();
      if (canPaint && state.paintMode && (event.ctrlKey || event.metaKey) && !event.altKey && (key === "z" || key === "y")) {
        event.preventDefault();
        return key === "y" || event.shiftKey ? state.redoPaint() : state.undoPaint();
      }
      if (event.ctrlKey || event.metaKey || event.altKey) return;
      if (canPaint && key === "b" && !event.repeat) state.setPaintMode(!state.paintMode);
      else if (canPaint && state.paintMode && key === "escape") state.setPaintMode(false);
      else if (canPaint && state.paintMode && (key === "[" || key === "]")) stepBrush(key === "]" ? 1 : -1);
      else if (event.key === "+" || event.key === "=") viewport.zoomBy(1.4);
      else if (event.key === "-") viewport.zoomBy(1 / 1.4);
      else if (event.key === "0") viewport.fit();
      else if (event.key === "1") viewport.zoomTo(1);
    };
    addEventListener("keydown", press);
    return () => removeEventListener("keydown", press);
  }, [viewport]);
  return (
    <section ref={root} className="stage" tabIndex={-1} aria-label="Preview" {...drop.handlers}>
      {result ? <ResultView key={result.name} result={result} viewport={viewport} />
        : target ? <Editor target={target} viewport={viewport} stage={root} /> : <Invitation />}
      {drop.over && <div className="stage-drop" aria-hidden><span>🪂</span>Let go to add it</div>}
    </section>
  );
}

function Editor({ target, viewport, stage }: { target: Target; viewport: Viewport; stage: React.RefObject<HTMLElement | null> }) {
  const [mode, setMode] = useState<Mode>("swapped");
  const [split, setSplit] = useState(50);
  const [peek, setPeek] = useState(false);
  const [loupe, setLoupe] = useState(false);
  const still = useStill(target, viewport);
  const livePreview = useStore((s) => s.livePreview), setLivePreview = useStore((s) => s.setLivePreview);
  const paintMode = useStore((s) => s.paintMode), setPaintMode = useStore((s) => s.setPaintMode);
  const setComparing = useStore((s) => s.setComparing);
  const width = planeWidth(target, mode);
  useEffect(() => viewport.setMedia(width, target.height), [viewport, width, target]);
  useEffect(() => { if (paintMode) setMode((old) => (old === "original" ? old : "swapped")); }, [paintMode]);
  const choose = (next: Mode) => {
    setMode(next);
    if (next === "split" || next === "side") setPaintMode(false); // painting needs one whole picture
  };
  useEffect(() => { // hold O to see the original
    const key = (event: KeyboardEvent) => {
      if (event.key.toLowerCase() !== "o" || isTyping(event)) return;
      if (event.type === "keydown") {
        if (event.ctrlKey || event.metaKey || event.altKey || hasOverlay()) return;
        setPeek(true);
      } else setPeek(false);
    };
    const release = () => setPeek(false);
    addEventListener("keydown", key);
    addEventListener("keyup", key);
    addEventListener("blur", release);
    return () => { removeEventListener("keydown", key); removeEventListener("keyup", key); removeEventListener("blur", release); };
  }, []);
  const fullscreen = () => void (document.fullscreenElement ? document.exitFullscreen() : stage.current?.requestFullscreen())?.catch(() => {});
  return (
    <>
      <Picture target={target} still={still} mode={mode} split={split} onSplit={setSplit} peek={peek} viewport={viewport} />
      <div className="stage-top">
        <div className="stage-bar stage-ui" role="toolbar" aria-label="Preview tools">
          {MODES.map((item) => (
            <button key={item.id} type="button" className="stage-tool" aria-pressed={mode === item.id} title={item.label} onClick={() => choose(item.id)}>
              <span aria-hidden>{item.emoji}</span><span>{item.label}</span>
            </button>
          ))}
          <i className="stage-gap" />
          <button type="button" className="stage-tool" aria-pressed={peek} title="Hold to see the original (O)" onPointerDown={() => setPeek(true)}
            onPointerUp={() => setPeek(false)} onPointerCancel={() => setPeek(false)} onPointerLeave={() => setPeek(false)} onBlur={() => setPeek(false)}><span aria-hidden>👁️</span><span>Hold</span></button>
          <button type="button" className="stage-tool" aria-pressed={paintMode} title="Paint what should stay original (B)" onClick={() => setPaintMode(!paintMode)}>
            <span aria-hidden>🖌️</span><span>Paint</span></button>
          <button type="button" className="stage-tool" aria-pressed={loupe} title="Magnifier: original and swapped" onClick={() => setLoupe(!loupe)}>
            <span aria-hidden>🔍</span><span>Magnify</span></button>
          <button type="button" className="stage-tool" title="Swap this frame with every model and pick the best" onClick={() => setComparing(true)}>
            <span aria-hidden>🧪</span><span>Try all</span></button>
          <button type="button" className="stage-tool" aria-pressed={livePreview} title="Swap the current frame automatically" onClick={() => setLivePreview(!livePreview)}>
            <span aria-hidden>{livePreview ? "🟢" : "⚪"}</span><span>Live</span></button>
          <button type="button" className="stage-tool" title="Full screen" onClick={fullscreen}><span aria-hidden>🖥️</span><span>Full screen</span></button>
        </div>
      </div>
      {paintMode && <PaintBar target={target} viewport={viewport} />}
      <div className="stage-bottom">
        <p className="stage-bar stage-facts" title={target.name}><strong>{target.name}</strong><span className="mono">{target.width}×{target.height}</span>
          {target.kind === "video" && <span className="mono">{Math.round(target.fps * 100) / 100} fps</span>}</p>
        <ZoomBar viewport={viewport} />
        <Status />
      </div>
      {loupe && still && <Loupe viewport={viewport} original={still.url} width={target.width} height={target.height} />}
      <MiniMap viewport={viewport} src={mode === "side" ? null : still?.url ?? null} aspect={width / target.height} />
    </>
  );
}

/** One line about the preview: what it is doing, or what it needs. */
function timingDetails(timings: PreviewTimings) {
  const stageValues: [string, number | undefined][] = [
    ["Decode", timings.decode], ["Face", timings.stages.analysis], ["Swap", timings.stages.swap],
    ["Mask", timings.stages.mask], ["Enhance", timings.stages.enhance], ["Blend", timings.stages.composite], ["JPEG", timings.encode],
  ];
  const values = stageValues.flatMap(([name, value]) => value === undefined ? [] : [`${name} ${Math.round(value)}`]);
  const requests = `setup ${timings.setup.toFixed(1)}, decode ${timings.decode.toFixed(1)}, engine ${timings.engine.toFixed(1)}, JPEG ${timings.encode.toFixed(1)}, other ${timings.other.toFixed(1)}`;
  return { label: `${values.join(" · ")} ms`, title: `Server total ${timings.total.toFixed(1)} ms. Request stages in ms: ${requests}. Face stage times are accumulated across processed faces.` };
}

function Status() {
  const preview = useStore((s) => s.preview), playing = useStore((s) => s.playing), live = useStore((s) => s.livePreview);
  const engine = useStore((s) => s.engine);
  const picking = useStore((s) => s.options?.mode === "selected"), ready = useStore((s) => currentSelection(s) !== null);
  const refresh = useStore((s) => s.refreshPreview);
  const job = useRunningJob();
  const matchesFrame = useStore((s) => !s.playing && s.preview.key !== null && s.preview.key === `${s.targetId}:${s.frame}`);
  const details = matchesFrame && preview.timings ? timingDetails(preview.timings) : null;
  const noSwap = matchesFrame && !preview.loading && !preview.error && preview.timings?.stages.swap === 0;
  const [emoji, text] = engine.state !== "ready" ? ["⏳", engine.message]
    : playing ? ["🎬", "Playing the original"]
    : job ? ["🚀", "Preview waits for the swap"]
    : !ready ? picking ? ["🎯", "Choose who gets which face"] : ["🙂", "Add a face to start"]
    : preview.loading ? ["🪄", "Swapping this frame"]
    : preview.error ? ["⚠️", preview.error]
    : noSwap ? ["👀", "No face was swapped in this frame. Try another frame."]
    : !live ? ["⚪", "Live preview is off"]
    : matchesFrame && preview.seconds !== null ? ["⚡", `Swapped in ${preview.seconds.toFixed(3)} s`] : ["✨", "Ready"];
  return (
    <div className="stage-bar stage-status stage-ui">
      <p role="status" title={text}><span aria-hidden className={preview.loading ? "is-busy" : ""}>{emoji}</span> {text}
        {details && !preview.loading && <small className="stage-timing" title={details.title}>{details.label}</small>}
      </p>
      {ready && !playing && !job && (
        <button type="button" className="icon-btn" title="Swap this frame again" aria-label="Swap this frame again" disabled={preview.loading} onClick={() => void refresh()}>
          <span aria-hidden>🔄</span><small className="word" aria-hidden>Again</small></button>
      )}
    </div>
  );
}

function Invitation() {
  const input = useRef<HTMLInputElement>(null);
  const addTargets = useStore((s) => s.addTargets), busy = useStore((s) => s.uploading === "targets");
  return (
    <div className="stage-invite stage-ui">
      <div>
        <h2>Who will they become?</h2>
        <p>Drop a photo or video anywhere here to begin.</p>
      </div>
      <Button look="solid" emoji={busy ? "⏳" : "🎬"} disabled={busy} onClick={() => input.current?.click()}>{busy ? "Adding it" : "Choose a file"}</Button>
      <input ref={input} type="file" accept="image/*,video/*" multiple hidden
        onChange={(event) => { void addTargets([...(event.target.files ?? [])]); event.target.value = ""; }} />
    </div>
  );
}

function useDrop() {
  const [depth, setDepth] = useState(0); // dragenter and dragleave also fire for children
  const hasFiles = (event: DragEvent) => event.dataTransfer.types.includes("Files");
  return {
    over: depth > 0,
    handlers: {
      onDragEnter: (event: DragEvent) => { if (hasFiles(event)) setDepth((n) => n + 1); },
      onDragLeave: (event: DragEvent) => { if (hasFiles(event)) setDepth((n) => Math.max(0, n - 1)); },
      onDragOver: (event: DragEvent) => { if (hasFiles(event)) event.preventDefault(); },
      onDrop: (event: DragEvent) => {
        if (!hasFiles(event)) return;
        event.preventDefault();
        setDepth(0);
        const files = [...event.dataTransfer.files].filter(isMedia);
        if (files.length) void useStore.getState().addTargets(files);
        else useStore.getState().toast("Only photos and videos can go here 🎞️");
      },
    },
  };
}
