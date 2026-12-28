import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore, type CSSProperties, type KeyboardEvent, type PointerEvent } from "react";
import { createPortal } from "react-dom";
import { api, frameUrl } from "../api/client";
import type { Catalogue, Paint, Selection, Target, TargetFace } from "../api/types";
import { modelCards, type ModelCard, type ModelCopy } from "../controls/modelInfo";
import { usefulPaint } from "../paint/strokes";
import { currentSelection, missingFor, useStore } from "../store";
import { Button, Segmented, Slider } from "../ui/ui";
import { keyOf, Runner, type Pair, type Run, type RunsState } from "./runs";
import "./compare.css";

/** A part of the picture, in its own pixels. */
type Crop = { x: number; y: number; w: number; h: number };
/** How close to look, and where: the centre of the view as shares of the crop, so every picture shows the same spot. */
type Spot = { zoom: number; u: number; v: number };
type Ready = { target: Target; frame: number; selection: Selection; paint: Paint[]; pick: Pair };

const clamp = (value: number, low: number, high: number) => Math.min(high, Math.max(low, value));
const EMPTY: RunsState = { runs: new Map(), fatal: null };
const messageOf = (error: unknown) => (error instanceof Error ? error.message : String(error));
const area = (face: TargetFace) => (face.box[2] - face.box[0]) * (face.box[3] - face.box[1]);
const original: ModelCopy = { emoji: "🙂", name: "Original", line: "The frame as it is now." };

/** The square around a face: the face with a margin of 60% of its size on each side. */
function faceCrop(face: TargetFace, size: Target): Crop {
  const [x1, y1, x2, y2] = face.box, side = Math.min(size.width, size.height, Math.max(x2 - x1, y2 - y1) * 2.2);
  return {
    x: clamp((x1 + x2) / 2 - side / 2, 0, size.width - side), y: clamp((y1 + y2) / 2 - side / 2, 0, size.height - side), w: side, h: side,
  };
}

/** The frame's shape and where the picture sits in it, as CSS. The picture is always shown at the same zoom and spot. */
function placeOf(crop: Crop, spot: Spot, size: Target) {
  const w = crop.w / spot.zoom, h = crop.h / spot.zoom;
  const x = crop.x + clamp(spot.u * crop.w - w / 2, 0, crop.w - w), y = crop.y + clamp(spot.v * crop.h - h / 2, 0, crop.h - h);
  return {
    aspect: `${w} / ${h}`,
    image: { width: `${(size.width / w) * 100}%`, left: `${(-x / w) * 100}%`, top: `${(-y / h) * 100}%` } as CSSProperties,
  };
}

/** What the window works on, read once when it opens. A string says why it cannot. */
function snapshot(): Ready | string {
  const state = useStore.getState(), target = state.targets.find((item) => item.id === state.targetId);
  const selection = currentSelection(state);
  if (!target || !state.targetId) return "Choose a photo or video first 🎬";
  if (state.engine.state !== "ready") return state.engine.message;
  if (!selection) return missingFor(state, state.targetId) ?? "Nothing to compare yet";
  const { swapper, enhancer } = selection.options;
  return { target, frame: state.frame, selection, paint: usefulPaint(state.paint[state.targetId]), pick: { swapper, enhancer } };
}

/** The pairs to ask for: the chosen swapper first, then the other swappers, then the enhancers made with the chosen swapper. */
function planOf(catalogue: Catalogue, base: Pair, pick: Pair, usable: Set<string>): Pair[] {
  const swappers = catalogue.swappers.map((model) => ({ swapper: model.id as Pair["swapper"], enhancer: base.enhancer }));
  const enhancers = catalogue.enhancers.map((model) => ({ swapper: pick.swapper, enhancer: model.id as Pair["enhancer"] }));
  return [{ swapper: pick.swapper, enhancer: base.enhancer }, ...swappers, ...enhancers]
    .filter((pair) => usable.has(pair.swapper) && usable.has(pair.enhancer));
}

/** The step's first finished pair when every installed one of the step is done. */
function fastestOf(pairs: Pair[], runs: Map<string, Run>, usable: Set<string>): string | null {
  const among = pairs.filter((pair) => usable.has(pair.swapper) && usable.has(pair.enhancer)).map((pair) => runs.get(keyOf(pair)));
  if (!among.length || among.some((run) => run?.state !== "done")) return null;
  const [best] = [...among].sort((a, b) => (a?.seconds ?? 0) - (b?.seconds ?? 0));
  return best ? keyOf(best) : null;
}

/** A finished run may have downloaded models, so the catalogue is read again and their cards can be chosen. */
function settled(run: Run) {
  const { catalogue } = useStore.getState();
  const installed = (id: string) => [...(catalogue?.swappers ?? []), ...(catalogue?.enhancers ?? [])].some((m) => m.id === id && m.installed);
  if (!installed(run.swapper) || !installed(run.enhancer)) {
    api.options().then((next) => useStore.setState({ catalogue: next })).catch(() => {});
  }
}

/** Arrow keys move the choice round the group, as in a radio group. */
function arrows(event: KeyboardEvent<HTMLButtonElement>) {
  const step = event.key === "ArrowDown" || event.key === "ArrowRight" ? 1 : event.key === "ArrowUp" || event.key === "ArrowLeft" ? -1 : 0;
  if (!step) return;
  event.preventDefault();
  const group = event.currentTarget.closest("[role=radiogroup]")!;
  const radios = [...group.querySelectorAll<HTMLButtonElement>('[role="radio"]:not([aria-disabled="true"])')];
  const next = radios[(radios.indexOf(event.currentTarget) + step + radios.length) % radios.length];
  next.focus();
  next.click();
}

/** The face search of each opening, so that a second effect run does not ask the engine again. */
const finding = new WeakMap<Ready, Promise<TargetFace[]>>();

/** Opens when the stage asks for it, and works on the frame that is on the stage then. */
export function Compare() {
  const comparing = useStore((s) => s.comparing);
  const [attempt, setAttempt] = useState(0);
  if (!comparing) return null;
  return <Window key={attempt} again={() => setAttempt((n) => n + 1)} />;
}

function Window({ again }: { again(): void }) {
  const [ready] = useState(snapshot);
  const textSize = useStore((s) => s.prefs.textSize);
  const panel = useRef<HTMLDivElement>(null);
  const close = () => useStore.getState().setComparing(false);
  useEffect(() => { // the page behind is inert; focus goes back to what had it
    const page = document.getElementById("root"), before = document.activeElement as HTMLElement | null;
    page?.setAttribute("inert", "");
    panel.current?.focus();
    return () => {
      page?.removeAttribute("inert");
      before?.focus();
    };
  }, []);
  const keys = (event: KeyboardEvent<HTMLDivElement>) => {
    event.stopPropagation(); // the stage and the editor listen to the whole window
    if (event.type === "keyup") return;
    if (event.key === "Escape") return close();
    if (event.key !== "Tab") return;
    const items = [...event.currentTarget.querySelectorAll<HTMLElement>("button, input")].filter((item) => !(item as HTMLButtonElement).disabled && item.tabIndex >= 0);
    const first = items[0], last = items[items.length - 1];
    if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus(); }
    else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus(); }
  };
  return createPortal(
    <div className="cmp-veil" onKeyDown={keys} onKeyUp={keys}>
      <div ref={panel} className="cmp-dialog" role="dialog" aria-modal="true" aria-labelledby="cmp-title" tabIndex={-1} style={{ "--text": textSize } as CSSProperties}>
        <header className="cmp-head">
          <div>
            <h2 id="cmp-title"><span aria-hidden>🧪</span> Try all models</h2>
            <p>Each picture is this frame, swapped. Click the one that looks best.</p>
          </div>
          <button type="button" className="cmp-close" aria-label="Close" title="Close (Esc)" onClick={close}><span aria-hidden>✕</span></button>
        </header>
        {typeof ready === "string" ? (
          <>
            <div className="cmp-body"><Note message={ready} again={again} /></div>
            <footer className="cmp-bar"><Button look="ghost" onClick={close}>Close</Button></footer>
          </>
        ) : <Choices ready={ready} close={close} again={again} />}
      </div>
    </div>,
    document.body,
  );
}

function Choices({ ready, close, again }: { ready: Ready; close(): void; again(): void }) {
  const catalogue = useStore((s) => s.catalogue);
  const [pick, setPick] = useState(ready.pick);
  const [allowed, setAllowed] = useState<string[]>([]); // models the user has agreed to download
  const [mode, setMode] = useState<"face" | "whole">("face");
  const [index, setIndex] = useState(0);
  const [spot, setSpot] = useState<Spot>({ zoom: 1, u: 0.5, v: 0.5 });
  const [faces, setFaces] = useState<TargetFace[] | null>(null);
  const [runner, setRunner] = useState<Runner | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const state = useSyncExternalStore(
    useCallback((listen: () => void) => runner?.subscribe(listen) ?? (() => {}), [runner]),
    () => runner?.state ?? EMPTY,
  );

  const usable = useMemo(() => new Set([
    ...(catalogue?.swappers ?? []), ...(catalogue?.enhancers ?? []),
  ].filter((m) => m.installed || allowed.includes(m.id)).map((m) => m.id)), [catalogue, allowed]);
  const plan = useMemo(() => (catalogue ? planOf(catalogue, ready.pick, pick, usable) : []), [catalogue, ready.pick, pick, usable]);

  useEffect(() => { // the faces first, then the swaps: the engine does one thing at a time
    let live = true, made: Runner | null = null;
    if (!finding.has(ready)) finding.set(ready, api.findFaces(ready.target.id, ready.frame)); // StrictMode runs this twice
    finding.get(ready)!.then((found) => {
      if (!live) return;
      setFaces([...found].sort((a, b) => area(b) - area(a)));
      made = new Runner(ready.selection, ready.target.id, ready.frame, ready.paint, settled);
      setRunner(made);
    }).catch((error) => { if (live) setFailed(messageOf(error)); });
    return () => {
      live = false;
      made?.dispose();
    };
  }, [ready]);
  useEffect(() => { runner?.want(plan); }, [runner, plan]);

  if (!catalogue) return <div className="cmp-body"><Note message="Loading the models…" again={again} /></div>;
  const blocked = failed ?? state.fatal;
  const models = [...catalogue.swappers, ...catalogue.enhancers];
  const sizes = new Map(models.map((m) => [m.id, m.download_mb]));
  const swappers = modelCards("swappers", catalogue.swappers), enhancers = modelCards("enhancers", catalogue.enhancers);
  const name = (list: ModelCard[], id: string) => list.find((m) => m.id === id)?.name ?? id;
  const label = `${name(swappers, pick.swapper)} + ${name(enhancers, pick.enhancer)}`;

  const target = ready.target;
  const whole: Crop = { x: 0, y: 0, w: target.width, h: target.height };
  const face = faces?.[index];
  const shown = mode === "face" && face ? faceCrop(face, target) : whole;
  const view = placeOf(shown, spot, target);
  const originalUrl = frameUrl(ready.target.id, ready.frame);
  const swapperStep = (model: ModelCard): Pair => ({ swapper: model.id as Pair["swapper"], enhancer: ready.pick.enhancer });
  const enhancerStep = (model: ModelCard): Pair => ({ swapper: pick.swapper, enhancer: model.id as Pair["enhancer"] });
  const fastest1 = fastestOf(swappers.map(swapperStep), state.runs, usable);
  const fastest2 = fastestOf(enhancers.map(enhancerStep), state.runs, usable);
  const pan = (dx: number, dy: number) => setSpot((s) => ({ ...s, u: clamp(s.u - dx / s.zoom, 0, 1), v: clamp(s.v - dy / s.zoom, 0, 1) }));

  /** A card of a step. Models that are not there yet have a download button; the others are chosen by a click. */
  const card = (model: ModelCard, pair: Pair, chosen: boolean, fastest: string | null, choose: () => void) => {
    const missing = [pair.swapper, pair.enhancer].filter((id) => !usable.has(id)), key = keyOf(pair);
    return (
      <Card key={model.id} copy={model} kind="model" installed={model.installed} chosen={chosen} fastest={fastest === key}
        run={state.runs.get(key) ?? null} lock={missing.length ? missing.reduce((sum, id) => sum + (sizes.get(id) ?? 0), 0) : null}
        view={view} original={originalUrl} onChoose={choose} onPan={pan}
        onRetry={() => runner?.retry(key)} onDownload={() => setAllowed((list) => [...list, ...missing.filter((id) => !list.includes(id))])} />
    );
  };
  const originalCard = (
    <Card key="original" copy={original} kind="original" installed chosen={false} fastest={false} run={null} lock={null} view={view}
      original={originalUrl} onChoose={() => {}} onPan={pan} onRetry={() => {}} onDownload={() => {}} />
  );

  const use = () => {
    const { setOptions, setComparing, toast } = useStore.getState();
    setOptions(pick);
    setComparing(false);
    toast(`Now using ${label} ✨`, "success");
  };
  const choosePerson = (i: number) => { setIndex(i); setSpot((s) => ({ ...s, u: 0.5, v: 0.5 })); };

  return (
    <>
      <div className="cmp-body">
        {blocked ? <Note message={blocked} again={again} /> : (
          <>
            <div className="cmp-tools">
              <Segmented label="What to show" value={faces && !faces.length ? "whole" : mode} onChange={(next) => { setMode(next); setSpot((s) => ({ ...s, u: 0.5, v: 0.5 })); }}
                options={[{ value: "face", label: "Face", emoji: "🙂" }, { value: "whole", label: "Whole picture", emoji: "🖼️" }]} />
              <Slider label="Zoom" emoji="🔍" value={spot.zoom} min={1} max={4} step={0.1} format={(v) => `${v.toFixed(1)}×`}
                onChange={(zoom) => setSpot((s) => ({ ...s, zoom }))} />
              {faces && faces.length > 1 && mode === "face" && (
                <div className="cmp-faces" role="group" aria-label="Which face">
                  {faces.map((item, i) => (
                    <button key={item.id} type="button" className="cmp-face" aria-pressed={i === index} aria-label={`Face ${i + 1}`} title={`Face ${i + 1}`}
                      onClick={() => choosePerson(i)}>
                      <img src={item.thumb} alt="" draggable={false} />
                    </button>
                  ))}
                </div>
              )}
            </div>
            {faces && !faces.length && <p className="cmp-say">🔍 No face in this frame, so these are whole pictures.</p>}
            <section className="cmp-step" aria-labelledby="cmp-one">
              <h3 id="cmp-one">1. Face swapper</h3>
              <p>Each one swaps this frame, with {name(enhancers, ready.pick.enhancer)} as the enhancer.</p>
              <div className="cmp-grid" role="radiogroup" aria-labelledby="cmp-one">
                {originalCard}
                {swappers.map((model) => card(model, swapperStep(model), pick.swapper === model.id, fastest1,
                  () => model.installed && setPick((p) => ({ ...p, swapper: model.id as Pair["swapper"] }))))}
              </div>
            </section>
            <section className="cmp-step" aria-labelledby="cmp-two">
              <h3 id="cmp-two">2. Enhancer</h3>
              <p>Each one finishes the {name(swappers, pick.swapper)} swap.</p>
              <div className="cmp-grid" role="radiogroup" aria-labelledby="cmp-two">
                {originalCard}
                {enhancers.map((model) => card(model, enhancerStep(model), pick.enhancer === model.id, fastest2,
                  () => model.installed && setPick((p) => ({ ...p, enhancer: model.id as Pair["enhancer"] }))))}
              </div>
            </section>
          </>
        )}
      </div>
      <footer className="cmp-bar">
        <p>🎯 Chosen: <strong>{label}</strong></p>
        <Button look="ghost" onClick={close}>Cancel</Button>
        <Button look="solid" emoji="✅" onClick={use} disabled={!!blocked}>Use these</Button>
      </footer>
    </>
  );
}

type CardProps = {
  copy: ModelCopy; kind: "original" | "model"; installed: boolean; chosen: boolean; fastest: boolean;
  run: Run | null; lock: number | null; view: ReturnType<typeof placeOf>; original: string;
  onChoose(): void; onPan(dx: number, dy: number): void; onRetry(): void; onDownload(): void;
};

/** One picture to compare. Dragging on it moves every picture; holding the Hold button shows the original at the same spot. */
function Card({ copy, kind, installed, chosen, fastest, run, lock, view, original: originalUrl, onChoose, onPan, onRetry, onDownload }: CardProps) {
  const [peek, setPeek] = useState(false);
  const drag = useRef<{ x: number; y: number } | null>(null), moved = useRef(false);
  const status = kind === "original" ? "original" : lock !== null ? "locked" : run?.state ?? "waiting";
  const picture = kind === "original" || peek ? originalUrl : run?.state === "done" ? run.url ?? null : null;
  const down = (event: PointerEvent<HTMLSpanElement>) => {
    if (event.button !== 0) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    drag.current = { x: event.clientX, y: event.clientY };
    moved.current = false;
  };
  const move = (event: PointerEvent<HTMLSpanElement>) => {
    const last = drag.current;
    if (!last) return;
    const dx = event.clientX - last.x, dy = event.clientY - last.y, box = event.currentTarget.getBoundingClientRect();
    if (!dx && !dy) return;
    drag.current = { x: event.clientX, y: event.clientY };
    moved.current = true;
    onPan(dx / box.width, dy / box.height);
  };
  const choose = () => {
    if (moved.current) { moved.current = false; return; } // a drag over the picture is not a choice
    onChoose();
  };
  const hold = {
    onPointerDown: () => setPeek(true), onPointerUp: () => setPeek(false), onPointerLeave: () => setPeek(false), onBlur: () => setPeek(false),
    onKeyDown: (event: KeyboardEvent<HTMLButtonElement>) => {
      if ((event.key === " " || event.key.toLowerCase() === "o") && !event.repeat) { event.preventDefault(); setPeek(true); }
    },
    onKeyUp: (event: KeyboardEvent<HTMLButtonElement>) => { if (event.key === " " || event.key.toLowerCase() === "o") setPeek(false); },
  };
  const inside = (
    <>
      <span className="cmp-shot" style={{ aspectRatio: view.aspect }} onPointerDown={down} onPointerMove={move}
        onPointerUp={() => { drag.current = null; }} onPointerCancel={() => { drag.current = null; }}>
        {picture ? <img src={picture} alt={kind === "original" ? "Original" : `${copy.name}, swapped`} draggable={false} style={view.image} />
          : <span className="cmp-empty" aria-hidden>{status === "locked" ? "⬇️" : status === "error" ? "⚠️" : "🪄"}</span>}
        {peek && <span className="cmp-tag">👁️ Original</span>}
        {chosen && <span className="cmp-tick">✅ Chosen</span>}
      </span>
      <span className="cmp-name"><span aria-hidden>{copy.emoji}</span><strong>{copy.name}</strong></span>
      <small className="cmp-line">{copy.line}</small>
    </>
  );
  return (
    <div className="cmp-card" data-state={status} data-chosen={chosen || undefined}>
      {kind === "original" ? <div className="cmp-pick">{inside}</div> : (
        <button type="button" role="radio" className="cmp-pick" aria-label={copy.name} aria-checked={chosen}
          aria-disabled={!installed} tabIndex={chosen ? 0 : -1} onClick={choose} onKeyDown={arrows}>
          {inside}
        </button>
      )}
      <div className="cmp-status" aria-live="polite">
        {status === "locked" && <Button look="soft" className="cmp-mini" emoji="⬇️" onClick={onDownload}>{`Download ${lock} MB and try`}</Button>}
        {status === "waiting" && <span>⏳ Waiting its turn</span>}
        {status === "working" && <span>🪄 {installed ? "Swapping…" : "Downloading, then swapping…"}</span>}
        {status === "done" && (
          <>
            <span className="mono">{run?.seconds?.toFixed(2)} s per frame</span>
            {fastest && <span className="cmp-fast">⚡ Fastest</span>}
            <Button look="ghost" className="cmp-mini" emoji="👁️" title="Hold to see the original (or hold Space or O)" {...hold}>Hold</Button>
          </>
        )}
        {status === "error" && (
          <>
            <span className="cmp-error">⚠️ {run?.error}</span>
            <Button look="soft" className="cmp-mini" emoji="🔄" onClick={onRetry}>Try again</Button>
          </>
        )}
      </div>
    </div>
  );
}

function Note({ message, again }: { message: string; again(): void }) {
  return (
    <div className="cmp-note" role="alert">
      <p><span aria-hidden>⚠️</span> {message}</p>
      <Button look="solid" emoji="🔄" onClick={again}>Try again</Button>
    </div>
  );
}
