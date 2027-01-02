import { useEffect, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent, type PointerEvent, type RefObject } from "react";
import { useShallow } from "zustand/shallow";
import { getCachedThumb, requestThumb } from "../timeline/thumbs";
import { clamp } from "../timeline/view";
import { IconButton } from "../ui/ui";
import { locate, type Clip } from "./model";
import { useEditor, useTargets } from "./store";
import { buildLayout, buildTicks, formatClock, timeToX, TRACK_H, xToTime, type PartLayout, type TrackLayout } from "./track";
import "./strip.css";

const THUMB_W = 160, DRAG_PX = 6, EDGE_PX = 40, BUFFER_PX = 120;

type TrimDrag = {
  key: string; edge: "start" | "end"; frozen: Clip[]; pastTop: unknown; pointerId: number;
  startX: number; cssScale: number; start: number; end: number; frame: number; pxPerFrame: number;
};
type ReorderDrag = { key: string; from: number; pointerId: number; sx: number; sy: number; x: number; active: boolean; insertAt: number };

const wheelPx = (e: WheelEvent) => (e.deltaMode === 1 ? e.deltaY * 16 : e.deltaMode === 2 ? e.deltaY * 120 : e.deltaY);
const shortDur = (s: number) => (s < 60 ? `${s.toFixed(s < 10 ? 1 : 0)}s` : `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`);

function PartThumbs({ part, visStart, visEnd }: { part: PartLayout; visStart: number; visEnd: number }) {
  const { clip, target, isPhoto, x, width } = part;
  const [, setVersion] = useState(0);
  const subsRef = useRef(new Map<number, () => void>());

  const slots = useMemo(() => {
    if (isPhoto) return [{ key: "0", frame: 0, left: 0, w: width }];
    const tileW = clamp(Math.round(TRACK_H * clamp(target.width / Math.max(1, target.height), 0.6, 2)), 36, 120);
    const count = Math.max(1, Math.ceil(width / tileW)), slotW = width / count, span = Math.max(1, clip.end - clip.start);
    const first = Math.max(0, Math.floor((visStart - x) / slotW)), last = Math.min(count - 1, Math.ceil((visEnd - x) / slotW));
    const out: { key: string; frame: number; left: number; w: number }[] = [];
    for (let i = first; i <= last && out.length < 40; i++) {
      const frame = clamp(clip.start + Math.floor(((i + 0.5) / count) * span), clip.start, clip.end - 1);
      out.push({ key: `${i}:${frame}`, frame, left: i * slotW, w: slotW + 0.5 });
    }
    return out;
  }, [isPhoto, target.width, target.height, width, x, clip.start, clip.end, visStart, visEnd]);

  const framesKey = useMemo(() => [...new Set(slots.map((s) => s.frame))].join(","), [slots]);

  useEffect(() => {
    const keep = new Set<number>(framesKey ? framesKey.split(",").map(Number) : []), subs = subsRef.current;
    for (const [f, unsub] of [...subs]) if (!keep.has(f)) { unsub(); subs.delete(f); }
    for (const f of keep) {
      if (getCachedThumb(target.id, f, THUMB_W) || subs.has(f)) continue;
      subs.set(f, requestThumb(target.id, f, { width: THUMB_W, priority: 0, onLoad: () => { subs.delete(f); setVersion((v) => v + 1); } }));
    }
  }, [target.id, framesKey]);

  useEffect(() => () => { for (const unsub of subsRef.current.values()) unsub(); subsRef.current.clear(); }, []);

  return (
    <div className="strip-thumbs" aria-hidden="true">
      {slots.map((s) => {
        const url = getCachedThumb(target.id, s.frame, THUMB_W);
        return <div key={s.key} className="strip-thumb-slot" style={{ left: s.left, width: s.w }}>{url && <img src={url} alt="" draggable={false} decoding="async" />}</div>;
      })}
    </div>
  );
}

function SplitButton() {
  const targets = useTargets();
  const canSplit = useEditor((s) => {
    const here = locate(s.clips, s.time, targets);
    return Boolean(here && targets.get(here.clip.target_id)?.kind !== "image" && here.frame > here.clip.start);
  });
  return <IconButton emoji="✂️" text="Split" label="Split at the playhead (S)" disabled={!canSplit} onClick={() => useEditor.getState().split()} />;
}

/** Subscribes to `time` alone so playback never re-renders parts or thumbnails. */
function Playhead({ layout, scrollerRef, seekHandlers }: {
  layout: TrackLayout; scrollerRef: RefObject<HTMLDivElement | null>;
  seekHandlers: {
    onPointerDown(e: PointerEvent<HTMLElement>): void; onPointerMove(e: PointerEvent<HTMLElement>): void;
    onPointerUp(e: PointerEvent<HTMLElement>): void; onPointerCancel(e: PointerEvent<HTMLElement>): void;
    onLostPointerCapture(e: PointerEvent<HTMLElement>): void;
  };
}) {
  const time = useEditor((s) => s.time), playing = useEditor((s) => s.playing);
  const x = timeToX(layout, time);
  useEffect(() => {
    const el = scrollerRef.current;
    if (!playing || !el || layout.totalWidth <= el.clientWidth + 1) return;
    if (x < el.scrollLeft + 12) el.scrollLeft = Math.max(0, x - 32);
    else if (x > el.scrollLeft + el.clientWidth - 16) el.scrollLeft = Math.max(0, x - el.clientWidth * 0.2);
  }, [playing, x, layout.totalWidth, scrollerRef]);
  if (!layout.parts.length || layout.photoOnly) return null;
  return (
    <div className="strip-playhead" style={{ transform: `translate3d(${x.toFixed(2)}px, 0, 0)` }} aria-hidden="true">
      <div className="strip-playhead-grip" title={`Playhead at ${formatClock(time, true)}`} {...seekHandlers} />
      <div className="strip-playhead-line" />
    </div>
  );
}

function TrimHandles({ part, trimDrag, onStart, onMove, onEnd, onKey }: {
  part: PartLayout; trimDrag: TrimDrag | null;
  onStart(e: PointerEvent<HTMLDivElement>, part: PartLayout, edge: "start" | "end"): void;
  onMove(e: PointerEvent<HTMLDivElement>): void; onEnd(e: PointerEvent<HTMLDivElement>, cancel: boolean): void;
  onKey(e: KeyboardEvent<HTMLDivElement>, part: PartLayout, edge: "start" | "end"): void;
}) {
  const { clip, target, width } = part, fps = target.fps || 30, pxPerFrame = width / Math.max(1, clip.end - clip.start);
  const active = (edge: "start" | "end") => trimDrag?.key === clip.key && trimDrag.edge === edge;
  const sOn = active("start"), eOn = active("end");
  const startF = sOn ? trimDrag!.frame : clip.start, endF = eOn ? trimDrag!.frame : clip.end;
  const sOff = sOn ? (startF - trimDrag!.start) * trimDrag!.pxPerFrame : 0;
  const eOff = eOn ? (endF - trimDrag!.end) * trimDrag!.pxPerFrame : 0;
  const fmt = (f: number) => `${formatClock(f / fps, true)} (frame ${f})`;

  const handle = (edge: "start" | "end", on: boolean, val: number, min: number, max: number, off: number) => (
    <div role="slider" tabIndex={0} className={`strip-trim strip-trim-${edge}${on ? " is-active" : ""}`}
      style={{ transform: `translate3d(${clamp(off, edge === "start" ? -pxPerFrame * clip.start : -width, edge === "start" ? width : pxPerFrame * (target.frames - clip.end)).toFixed(2)}px, 0, 0)` }}
      aria-label={`Trim ${edge} of ${target.name}`} aria-valuemin={min} aria-valuemax={max} aria-valuenow={val} aria-valuetext={fmt(val)}
      title={`Drag to trim ${edge} (${fmt(val)})`}
      onPointerDown={(e) => onStart(e, part, edge)} onPointerMove={onMove}
      onPointerUp={(e) => onEnd(e, false)} onPointerCancel={(e) => onEnd(e, true)} onLostPointerCapture={(e) => onEnd(e, true)} onKeyDown={(e) => onKey(e, part, edge)}>
      <i aria-hidden="true" />
      {on && <span className="strip-trim-tip mono" aria-hidden="true">f{val} · {formatClock(val / fps, true)}</span>}
    </div>
  );

  return (
    <>
      {sOn && sOff > 0 && <div className="strip-trim-shade is-start" style={{ width: Math.min(width, sOff) }} aria-hidden="true" />}
      {eOn && eOff < 0 && <div className="strip-trim-shade is-end" style={{ width: Math.min(width, -eOff) }} aria-hidden="true" />}
      {sOn && sOff < 0 && <div className="strip-trim-ghost" style={{ left: sOff, width: -sOff }} aria-hidden="true" />}
      {eOn && eOff > 0 && <div className="strip-trim-ghost" style={{ left: width, width: eOff }} aria-hidden="true" />}
      {handle("start", sOn, startF, 0, clip.end - 1, sOff)}
      {handle("end", eOn, endF, clip.start + 1, target.frames, eOff)}
    </>
  );
}

export function Strip() {
  const targets = useTargets();
  const { clips, selected, canUndo, canRedo } = useEditor(useShallow((s) => ({
    clips: s.clips, selected: s.selected, canUndo: s.past.length > 0, canRedo: s.future.length > 0,
  })));
  const { duplicate, remove, move, undo, redo, seek, trim, hold } = useEditor.getState();

  const scrollerRef = useRef<HTMLDivElement>(null), contentRef = useRef<HTMLDivElement>(null);
  const partBtnsRef = useRef(new Map<string, HTMLButtonElement>());
  const reorderRef = useRef<ReorderDrag | null>(null), seekingRef = useRef(false);
  const trimElRef = useRef<{ el: HTMLDivElement; pointerId: number } | null>(null);
  const trimActiveRef = useRef(false);
  const scrollRafRef = useRef(0), edgeRafRef = useRef(0);
  const pendingZoomRef = useRef<{ time: number; viewX: number } | null>(null);

  const [viewportWidth, setViewportWidth] = useState(800), [scrollLeft, setScrollLeft] = useState(0);
  const [zoom, setZoom] = useState<number | null>(null), [trimDrag, setTrimDrag] = useState<TrimDrag | null>(null);
  const [reorderUI, setReorderUI] = useState<{ key: string; insertAt: number } | null>(null);

  const displayClips = trimDrag ? trimDrag.frozen : clips;
  const layout = useMemo(() => buildLayout(displayClips, targets, zoom, viewportWidth), [displayClips, targets, zoom, viewportWidth]);
  const layoutRef = useRef(layout); layoutRef.current = layout;
  const zoomRef = useRef(zoom); zoomRef.current = zoom; // the wheel listener outlives a render
  const hasClips = clips.length > 0;
  useEffect(() => { if (!hasClips && zoom !== null) setZoom(null); }, [hasClips, zoom]);

  const contentX = (clientX: number) => {
    const el = contentRef.current, r = el?.getBoundingClientRect();
    return el && r && r.width > 0 ? ((clientX - r.left) / r.width) * el.offsetWidth : 0;
  };
  const seekPointerRef = useRef<number | null>(null);
  const zoomAround = (viewX: number, factor: number) => {
    const el = scrollerRef.current, cur = layoutRef.current;
    if (!el || !cur.parts.length || cur.photoOnly) return;
    const raw = clamp(cur.scale * factor, cur.minScale, cur.maxScale);
    const next = raw <= cur.fitScale * 1.005 ? null : raw;
    if (next === zoomRef.current) return;
    pendingZoomRef.current = { time: xToTime(cur, el.scrollLeft + viewX), viewX };
    setZoom(next);
  };

  useEffect(() => {
    const el = scrollerRef.current;
    if (!el) return;
    const sync = () => setViewportWidth(Math.max(1, el.clientWidth));
    sync();
    const ro = new ResizeObserver(sync);
    ro.observe(el);
    return () => ro.disconnect();
  }, [hasClips]);

  useLayoutEffect(() => {
    const pending = pendingZoomRef.current, el = scrollerRef.current;
    if (!pending || !el) return;
    pendingZoomRef.current = null;
    el.scrollLeft = Math.max(0, timeToX(layout, pending.time) - pending.viewX);
    setScrollLeft(el.scrollLeft);
  }, [layout]);

  useEffect(() => {
    const el = scrollerRef.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      const cur = layoutRef.current;
      if (!cur.parts.length) return;
      if (e.ctrlKey || e.metaKey) {
        if (cur.photoOnly) return;
        e.preventDefault();
        const r = el.getBoundingClientRect();
        zoomAround(clamp((e.clientX - r.left) / Math.max(1, r.width), 0, 1) * el.clientWidth, clamp(Math.exp(-wheelPx(e) * 0.0028), 0.5, 2));
      } else if (Math.abs(e.deltaY) > Math.abs(e.deltaX) && el.scrollWidth > el.clientWidth + 1) {
        e.preventDefault();
        el.scrollLeft += wheelPx(e);
      }
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, [hasClips]);

  useEffect(() => () => {
    cancelAnimationFrame(scrollRafRef.current);
    cancelAnimationFrame(edgeRafRef.current);
    if (trimActiveRef.current) hold(false);
  }, [hold]);

  const onScroll = () => {
    if (scrollRafRef.current) return;
    scrollRafRef.current = requestAnimationFrame(() => { scrollRafRef.current = 0; if (scrollerRef.current) setScrollLeft(scrollerRef.current.scrollLeft); });
  };

  const seekAt = (clientX: number) => seek(xToTime(layoutRef.current, clamp(contentX(clientX), 0, layoutRef.current.totalWidth)));
  const seekHandlers = {
    onPointerDown(e: PointerEvent<HTMLElement>) {
      if (e.button !== 0 || !layoutRef.current.parts.length) return;
      e.preventDefault(); e.stopPropagation(); seekingRef.current = true; seekPointerRef.current = e.pointerId;
      e.currentTarget.setPointerCapture(e.pointerId); seekAt(e.clientX);
    },
    onPointerMove(e: PointerEvent<HTMLElement>) { if (seekingRef.current && seekPointerRef.current === e.pointerId) seekAt(e.clientX); },
    onPointerUp(e: PointerEvent<HTMLElement>) {
      if (seekPointerRef.current !== e.pointerId) return;
      seekingRef.current = false; seekPointerRef.current = null;
      if (e.currentTarget.hasPointerCapture(e.pointerId)) e.currentTarget.releasePointerCapture(e.pointerId);
    },
    onPointerCancel(e: PointerEvent<HTMLElement>) {
      if (seekPointerRef.current !== e.pointerId) return;
      seekingRef.current = false; seekPointerRef.current = null;
      if (e.currentTarget.hasPointerCapture(e.pointerId)) e.currentTarget.releasePointerCapture(e.pointerId);
    },
    onLostPointerCapture(e: PointerEvent<HTMLElement>) {
      if (seekPointerRef.current !== e.pointerId) return;
      seekingRef.current = false; seekPointerRef.current = null;
    },
  };

  // --- Trim (live `trim()` inside `hold(true/false)` with frozen layout so nothing jumps) ---
  const onTrimStart = (e: PointerEvent<HTMLDivElement>, part: PartLayout, edge: "start" | "end") => {
    if (e.button !== 0 || part.isPhoto) return;
    e.preventDefault(); e.stopPropagation();
    const content = contentRef.current, r = content?.getBoundingClientRect();
    const cssScale = content && r && r.width > 0 ? r.width / Math.max(1, content.offsetWidth) : 1;
    const frame = edge === "start" ? part.clip.start : part.clip.end;
    hold(true);
    trimActiveRef.current = true;
    trimElRef.current = { el: e.currentTarget, pointerId: e.pointerId };
    setTrimDrag({
      key: part.key, edge, frozen: useEditor.getState().clips, pastTop: useEditor.getState().past.at(-1), pointerId: e.pointerId, startX: e.clientX, cssScale,
      start: part.clip.start, end: part.clip.end, frame, pxPerFrame: part.width / Math.max(1, part.clip.end - part.clip.start),
    });
    e.currentTarget.focus({ preventScroll: true });
    e.currentTarget.setPointerCapture(e.pointerId);
  };
  const onTrimMove = (e: PointerEvent<HTMLDivElement>) => {
    if (!trimDrag || trimDrag.pointerId !== e.pointerId) return;
    const part = layout.parts.find((p) => p.key === trimDrag.key);
    if (!part) return;
    const raw = (trimDrag.edge === "start" ? trimDrag.start : trimDrag.end) + Math.round((e.clientX - trimDrag.startX) / Math.max(0.1, trimDrag.cssScale) / Math.max(1e-4, trimDrag.pxPerFrame));
    const next = trimDrag.edge === "start" ? clamp(raw, 0, trimDrag.end - 1) : clamp(raw, trimDrag.start + 1, part.target.frames);
    if (next === trimDrag.frame) return;
    setTrimDrag({ ...trimDrag, frame: next });
    trim(trimDrag.key, trimDrag.edge, next);
  };
  const finishTrim = (e: PointerEvent<HTMLDivElement> | null, cancel: boolean) => {
    if (!trimDrag || !trimActiveRef.current) return; // a release also ends in a lost capture: keep the trim
    if (e && trimDrag.pointerId !== e.pointerId) return;
    const cap = e ? { el: e.currentTarget, pointerId: e.pointerId } : trimElRef.current;
    if (cap && cap.el.hasPointerCapture(cap.pointerId)) cap.el.releasePointerCapture(cap.pointerId);
    trimElRef.current = null;
    trimActiveRef.current = false;
    hold(false);
    if (cancel && useEditor.getState().past.at(-1) !== trimDrag.pastTop) undo();
    setTrimDrag(null);
  };
  const onTrimKey = (e: KeyboardEvent<HTMLDivElement>, part: PartLayout, edge: "start" | "end") => {
    if (e.key === "Escape" && trimDrag) { e.preventDefault(); e.stopPropagation(); finishTrim(null, true); return; }
    const live = useEditor.getState().clips.find((c) => c.key === part.key);
    if (!live) return;
    const cur = edge === "start" ? live.start : live.end, step = e.shiftKey ? Math.round(part.target.fps) || 1 : 1;
    const next = e.key === "ArrowLeft" ? cur - step : e.key === "ArrowRight" ? cur + step
      : e.key === "Home" ? (edge === "start" ? 0 : live.start + 1) : e.key === "End" ? (edge === "start" ? live.end - 1 : part.target.frames) : null;
    if (next === null) return;
    e.preventDefault(); e.stopPropagation();
    trim(part.key, edge, next);
  };

  // --- Reorder (6px drag threshold + edge auto-scroll) ---
  const insertIndex = (clientX: number) => {
    const x = contentX(clientX);
    for (const p of layoutRef.current.parts) if (x < p.x + p.width * 0.5) return p.index;
    return layoutRef.current.parts.length;
  };
  const tickEdge = () => {
    const d = reorderRef.current, el = scrollerRef.current;
    if (!d?.active || !el) { edgeRafRef.current = 0; return; }
    const r = el.getBoundingClientRect();
    const delta = d.x < r.left + EDGE_PX ? -Math.ceil(((r.left + EDGE_PX - d.x) / EDGE_PX) * 14)
      : d.x > r.right - EDGE_PX ? Math.ceil(((d.x - (r.right - EDGE_PX)) / EDGE_PX) * 14) : 0;
    if (delta) {
      const prev = el.scrollLeft;
      el.scrollLeft += delta;
      if (el.scrollLeft !== prev) { d.insertAt = insertIndex(d.x); setReorderUI({ key: d.key, insertAt: d.insertAt }); }
    }
    edgeRafRef.current = requestAnimationFrame(tickEdge);
  };
  const onPartDown = (e: PointerEvent<HTMLButtonElement>, part: PartLayout) => {
    if (e.button !== 0) return;
    e.preventDefault(); e.currentTarget.setPointerCapture(e.pointerId);
    reorderRef.current = { key: part.key, from: part.index, pointerId: e.pointerId, sx: e.clientX, sy: e.clientY, x: e.clientX, active: false, insertAt: part.index };
  };
  const onPartMove = (e: PointerEvent<HTMLButtonElement>) => {
    const d = reorderRef.current;
    if (!d || d.pointerId !== e.pointerId) return;
    d.x = e.clientX;
    if (!d.active) {
      if (Math.hypot(e.clientX - d.sx, e.clientY - d.sy) < DRAG_PX || layoutRef.current.parts.length < 2) return;
      d.active = true; edgeRafRef.current = requestAnimationFrame(tickEdge);
    }
    const next = insertIndex(e.clientX);
    if (next !== d.insertAt || !reorderUI) { d.insertAt = next; setReorderUI({ key: d.key, insertAt: next }); }
  };
  const finishPart = (e: PointerEvent<HTMLButtonElement>, commit: boolean) => {
    const d = reorderRef.current;
    if (!d || d.pointerId !== e.pointerId) return;
    reorderRef.current = null; cancelAnimationFrame(edgeRafRef.current); edgeRafRef.current = 0; setReorderUI(null);
    if (e.currentTarget.hasPointerCapture(e.pointerId)) e.currentTarget.releasePointerCapture(e.pointerId);
    if (!commit) return;
    if (d.active) { const to = d.insertAt > d.from ? d.insertAt - 1 : d.insertAt; if (to !== d.from) move(d.key, to); }
    else { seekAt(e.clientX); e.currentTarget.focus({ preventScroll: true }); }
  };
  const onPartKey = (e: KeyboardEvent<HTMLButtonElement>, part: PartLayout) => {
    if (e.altKey && (e.key === "ArrowLeft" || e.key === "ArrowRight")) {
      e.preventDefault(); e.stopPropagation();
      const to = part.index + (e.key === "ArrowLeft" ? -1 : 1);
      if (to >= 0 && to < layoutRef.current.parts.length) { move(part.key, to); requestAnimationFrame(() => partBtnsRef.current.get(part.key)?.focus({ preventScroll: true })); }
    } else if (e.key === "Enter" || e.key === " ") {
      e.preventDefault(); e.stopPropagation(); useEditor.getState().select(part.key);
    }
  };

  const selectedIndex = selected ? displayClips.findIndex((c) => c.key === selected) : -1;
  const selectedPart = selected ? layout.parts.find((p) => p.key === selected) ?? null : null;
  const visStart = scrollLeft - BUFFER_PX, visEnd = scrollLeft + viewportWidth + BUFFER_PX;
  const ticks = useMemo(() => buildTicks(layout, visStart, visEnd), [layout, visStart, visEnd]);
  const insertX = reorderUI ? (() => {
    const from = layout.parts.findIndex((p) => p.key === reorderUI.key), to = reorderUI.insertAt > from ? reorderUI.insertAt - 1 : reorderUI.insertAt;
    if (from < 0 || to === from) return null;
    return reorderUI.insertAt >= layout.parts.length ? layout.totalWidth : layout.parts[reorderUI.insertAt].x;
  })() : null;

  return (
    <section className="panel edit-strip" aria-label="Parts strip">
      <div className="strip-bar">
        <div className="strip-tools">
          <SplitButton />
          <IconButton emoji="📄" text="Copy" label="Duplicate selected part" disabled={!selectedPart || selectedPart.isPhoto} onClick={() => selected && duplicate(selected)} />
          <IconButton emoji="🗑️" text="Delete" label="Delete selected part (Delete)" disabled={!selected} onClick={() => selected && remove(selected)} />
          <span className="strip-sep" aria-hidden="true" />
          <IconButton emoji="⬅️" text="Earlier" label="Move selected part earlier (Alt+Left)" disabled={selectedIndex <= 0} onClick={() => selected && move(selected, selectedIndex - 1)} />
          <IconButton emoji="➡️" text="Later" label="Move selected part later (Alt+Right)" disabled={selectedIndex < 0 || selectedIndex >= displayClips.length - 1} onClick={() => selected && move(selected, selectedIndex + 1)} />
          <span className="strip-sep" aria-hidden="true" />
          <IconButton emoji="↩️" text="Undo" label="Undo (Ctrl+Z)" disabled={!canUndo} onClick={undo} />
          <IconButton emoji="↪️" text="Redo" label="Redo (Ctrl+Y)" disabled={!canRedo} onClick={redo} />
          <span className="strip-sep" aria-hidden="true" />
          <IconButton emoji="➖" text="Out" label="Zoom out" disabled={!hasClips || layout.photoOnly || zoom === null || layout.scale <= layout.fitScale + 1e-3} onClick={() => zoomAround((scrollerRef.current?.clientWidth ?? 0) * 0.5, 1 / 1.5)} />
          <IconButton emoji="➕" text="In" label="Zoom in" disabled={!hasClips || layout.photoOnly || layout.scale >= layout.maxScale - 1e-3} onClick={() => zoomAround((scrollerRef.current?.clientWidth ?? 0) * 0.5, 1.5)} />
          <IconButton emoji="↔️" text="Fit" label="Fit all parts in view" disabled={!hasClips || layout.photoOnly || zoom === null} onClick={() => { setZoom(null); if (scrollerRef.current) scrollerRef.current.scrollLeft = 0; }} />
        </div>
        {hasClips && (
          <div className="strip-summary mono" aria-label="Total length">
            {displayClips.length === 1 ? "1 part" : `${displayClips.length} parts`}{!layout.photoOnly && ` · ${formatClock(layout.totalSec, layout.totalSec < 60)}`}
          </div>
        )}
      </div>

      {!hasClips ? <p className="strip-empty">Add a photo or video to start cutting 🎞️</p> : (
        <div className="strip-scroll" ref={scrollerRef} onScroll={onScroll}>
          <div className="strip-content" ref={contentRef} style={{ width: Math.max(viewportWidth, layout.totalWidth) }}>
            <div className="strip-ruler" aria-hidden="true" {...seekHandlers}>
              {ticks.map((t) => (
                <div key={t.key} className={`strip-tick${t.major ? " is-major" : ""}${t.x < 8 ? " is-edge" : ""}${layout.totalWidth > 96 && t.x > layout.totalWidth - 52 ? " is-end" : ""}`} style={{ transform: `translate3d(${t.x.toFixed(1)}px, 0, 0)` }}>
                  <i />{t.label && <span>{t.label}</span>}
                </div>
              ))}
            </div>
            <div className="strip-lane" style={{ width: layout.totalWidth, height: TRACK_H }}>
              {layout.parts.map((part) => {
                const { key, clip, target, isPhoto, x, width, dur, index } = part, isSelected = key === selected;
                const marks = [
                  clip.speed !== 1 && { k: "s", t: `${clip.speed}×`, l: `Speed ${clip.speed}×` },
                  clip.volume === 0 && { k: "m", t: "🔇", l: "Muted" },
                  (clip.turn !== 0 || clip.mirror || clip.flip) && { k: "t", t: "🔄", l: "Turned or mirrored" },
                  clip.crop && { k: "c", t: "✂️", l: "Cropped" },
                ].filter((m): m is { k: string; t: string; l: string } => Boolean(m));
                return (
                  <div key={key} data-part-key={key} style={{ left: x, width }}
                    className={`strip-part${isSelected ? " is-selected" : ""}${width < 44 ? " is-narrow" : ""}${reorderUI?.key === key ? " is-dragging" : ""}${isPhoto ? " is-photo" : ""}`}>
                    {x + width >= visStart && x <= visEnd && <PartThumbs part={part} visStart={visStart} visEnd={visEnd} />}
                    <button ref={(el) => { if (el) partBtnsRef.current.set(key, el); else partBtnsRef.current.delete(key); }}
                      type="button" className="strip-part-btn" aria-pressed={isSelected}
                      aria-label={isPhoto ? `${target.name}, photo` : `${target.name}, ${shortDur(dur)}, part ${index + 1} of ${displayClips.length}${isSelected ? ", selected" : ""}`}
                      title={`${target.name}${isPhoto ? "" : ` (${shortDur(dur)})`} · Drag to reorder, Alt+arrows to move`}
                      onPointerDown={(e) => onPartDown(e, part)} onPointerMove={onPartMove}
                      onPointerUp={(e) => finishPart(e, true)} onPointerCancel={(e) => finishPart(e, false)} onLostPointerCapture={(e) => finishPart(e, false)} onKeyDown={(e) => onPartKey(e, part)} />
                    {width >= 44 && (
                      <div className="strip-part-meta" aria-hidden="true">
                        {width >= 104 && <span className="strip-part-name">{target.name}</span>}
                        <span className="strip-part-dur mono">{isPhoto ? "Photo" : shortDur(dur)}</span>
                      </div>
                    )}
                    {width >= 44 && marks.length > 0 && (
                      <div className="strip-part-marks" aria-hidden="true">
                        {marks.map((m) => <span key={m.k} className="strip-mark" title={m.l}>{m.t}</span>)}
                      </div>
                    )}
                    {isSelected && !isPhoto && (
                      <TrimHandles part={part} trimDrag={trimDrag} onStart={onTrimStart} onMove={onTrimMove} onEnd={finishTrim} onKey={onTrimKey} />
                    )}
                  </div>
                );
              })}
              {insertX !== null && <div className="strip-insert" style={{ transform: `translate3d(${insertX.toFixed(1)}px, 0, 0)` }} aria-hidden="true" />}
            </div>
            <Playhead layout={layout} scrollerRef={scrollerRef} seekHandlers={seekHandlers} />
          </div>
        </div>
      )}
    </section>
  );
}
