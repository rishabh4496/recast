import { forwardRef, useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState, type CSSProperties, type KeyboardEvent as ReactKeyboardEvent, type PointerEvent as ReactPointerEvent } from "react";
import type { Target } from "../api/types";
import { useStore, useTarget, type Trim } from "../store";
import { Filmstrip } from "./Filmstrip";
import { OverviewBar } from "./OverviewBar";
import { useThumb } from "./thumbs";
import {
  buildTicks,
  clamp,
  ensureFrameVisible,
  formatDuration,
  formatTime,
  frameToX,
  makeFullView,
  maxZoomFor,
  panBy,
  playheadToX,
  resizeView,
  safeFps,
  xToFrameIndex,
  zoomAt,
  zoomRatio,
  zoomToRatio,
  type TimelineView,
} from "./view";
import "./timeline.css";

const SNAP_PX = 8;
const TRIM_DRAG_THRESHOLD_PX = 3;

type TimelinePoint = { x: number; y: number };

/** Map a viewport point through the inverse homography of a projected rectangle. */
function projectedLocalX(quad: readonly TimelinePoint[], x: number, y: number, width: number, height: number): number | null {
  if (quad.length !== 4 || width <= 0 || height <= 0) return null;
  const local = [
    { x: 0, y: 0 },
    { x: width, y: 0 },
    { x: width, y: height },
    { x: 0, y: height },
  ];
  const rows: number[][] = [];
  for (let i = 0; i < 4; i += 1) {
    const from = quad[i];
    const to = local[i];
    rows.push([from.x, from.y, 1, 0, 0, 0, -to.x * from.x, -to.x * from.y, to.x]);
    rows.push([0, 0, 0, from.x, from.y, 1, -to.y * from.x, -to.y * from.y, to.y]);
  }

  // Solve the eight homography coefficients with partial-pivot Gaussian elimination.
  for (let column = 0; column < 8; column += 1) {
    let pivot = column;
    for (let row = column + 1; row < 8; row += 1) {
      if (Math.abs(rows[row][column]) > Math.abs(rows[pivot][column])) pivot = row;
    }
    if (Math.abs(rows[pivot][column]) < 1e-9) return null;
    [rows[column], rows[pivot]] = [rows[pivot], rows[column]];
    const divisor = rows[column][column];
    for (let cell = column; cell < 9; cell += 1) rows[column][cell] /= divisor;
    for (let row = 0; row < 8; row += 1) {
      if (row === column) continue;
      const factor = rows[row][column];
      for (let cell = column; cell < 9; cell += 1) rows[row][cell] -= factor * rows[column][cell];
    }
  }

  const a = rows[0][8];
  const b = rows[1][8];
  const c = rows[2][8];
  const g = rows[6][8];
  const h = rows[7][8];
  const denominator = g * x + h * y + 1;
  if (!Number.isFinite(denominator) || Math.abs(denominator) < 1e-9) return null;
  const mapped = (a * x + b * y + c) / denominator;
  return Number.isFinite(mapped) ? mapped : null;
}

const SHORTCUTS: { keys: string; desc: string }[] = [
  { keys: "Space", desc: "Play or pause" },
  { keys: "← / →", desc: "Step one frame" },
  { keys: "Shift + ← / →", desc: "Step one second" },
  { keys: "[ / ]", desc: "Set start or end here" },
  { keys: "Home / End", desc: "Jump to start or end" },
  { keys: "Ctrl + scroll", desc: "Zoom around pointer" },
  { keys: "Scroll", desc: "Pan sideways" },
  { keys: "O", desc: "Show original (on stage)" },
];

export function Timeline() {
  const targets = useStore((s) => s.targets);
  const target = useTarget();
  const selectTarget = useStore((s) => s.selectTarget);

  if (!targets.length || !target) {
    return (
      <section className="panel tl-panel tl-slim" aria-label="Timeline">
        <div className="tl-empty">
          <span className="tl-empty-icon" aria-hidden>🎞️</span>
          <span>Add a video or photo on the left to scrub, pick a frame, and trim your clip.</span>
        </div>
      </section>
    );
  }

  if (target.kind !== "video") {
    return (
      <section className="panel tl-panel tl-slim" aria-label="Timeline">
        <div className="tl-slim-row">
          <TargetChips targets={targets} activeId={target.id} onSelect={selectTarget} />
          <p className="tl-photo-note">
            <span aria-hidden>🖼️</span>
            <span>Photos need no timeline. Pick a video to move through it and trim it.</span>
          </p>
        </div>
      </section>
    );
  }

  return <VideoTimeline key={target.id} target={target} targets={targets} onSelectTarget={selectTarget} />;
}

function TargetChips({ targets, activeId, onSelect }: {
  targets: Target[];
  activeId: string;
  onSelect: (id: string) => void;
}) {
  return (
    <div className="tl-chips" role="group" aria-label="Loaded media">
      {targets.map((item) => {
        const active = item.id === activeId;
        const label = item.kind === "video"
          ? `${item.name} (${formatDuration(item.frames, item.fps)})`
          : `${item.name} (photo)`;
        return (
          <button
            key={item.id}
            type="button"
            className={`tl-chip${active ? " is-active" : ""}`}
            aria-pressed={active}
            title={label}
            onClick={() => onSelect(item.id)}
          >
            <span aria-hidden>{item.kind === "video" ? "🎬" : "🖼️"}</span>
            <span className="tl-chip-name">{item.name}</span>
          </button>
        );
      })}
    </div>
  );
}

function VideoTimeline({ target, targets, onSelectTarget }: {
  target: Target;
  targets: Target[];
  onSelectTarget: (id: string) => void;
}) {
  const playing = useStore((s) => s.playing);
  const paints = useStore((s) => s.paint[target.id]);
  const trim = useStore((s) => s.trims[target.id]) ?? ([0, target.frames] as Trim);
  const faceFrame = useStore((s) => s.peopleFrame[target.id]);
  const setPlaying = useStore((s) => s.setPlaying);
  const setFrame = useStore((s) => s.setFrame);
  const setTrim = useStore((s) => s.setTrim);
  const setScrubbing = useStore((s) => s.setScrubbing);

  const stageRef = useRef<HTMLDivElement>(null);
  const trackAreaRef = useRef<HTMLDivElement>(null);
  const playheadRef = useRef<HTMLDivElement>(null);
  const bubbleRef = useRef<ScrubBubbleHandle>(null);
  const geometryRef = useRef<{ corners: TimelinePoint[] | null; left: number; width: number; height: number }>({ corners: null, left: 0, width: 0, height: 0 });

  const [viewportWidth, setViewportWidth] = useState(1200);
  const [view, setView] = useState<TimelineView>(() => makeFullView(target.frames, target.fps, 1200));
  const viewRef = useRef(view);
  viewRef.current = view;

  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const [snappedEdge, setSnappedEdge] = useState<"start" | "end" | null>(null);
  const draggingRef = useRef<"none" | "scrub" | "start" | "end">("none");
  const activePointerIdRef = useRef<number | null>(null);
  const trimPointerRef = useRef<{ edge: "start" | "end"; pointerId: number; startX: number; moved: boolean } | null>(null);
  const fps = safeFps(target.fps);
  const trimStart = clamp(trim[0], 0, Math.max(0, target.frames - 1));
  const trimEnd = clamp(trim[1], trimStart + 1, target.frames);
  const isTrimmed = trimStart > 0 || trimEnd < target.frames;
  const aspect = target.height > 0 ? target.width / target.height : 16 / 9;
  const paintFrames = useMemo(() => [...new Set((paints ?? []).flatMap((item) => item.keys.map((key) => key.frame)))], [paints]);

  // Keep viewport width synchronized with the lane container.
  useEffect(() => {
    const node = stageRef.current;
    if (!node) return;
    const apply = (width: number) => {
      const nextW = Math.max(1, Math.round(width));
      setViewportWidth(nextW);
      setView((prev) => resizeView(prev, target.frames, fps, nextW));
    };
    // clientWidth is in layout pixels. getBoundingClientRect() includes the
    // perspective tilt applied to the timeline's parent.
    apply(node.clientWidth);
    const ro = new ResizeObserver((entries) => {
      for (const entry of entries) apply(entry.contentRect.width);
    });
    ro.observe(node);
    return () => ro.disconnect();
  }, [target.frames, fps]);

  // Cache projected timeline geometry outside pointer handlers, which run after layout.
  const measureGeometry = useCallback(() => {
    const stage = stageRef.current;
    if (!stage) return;
    const corners = (["tl", "tr", "br", "bl"] as const).map((corner) => {
      const marker = stage.querySelector<HTMLElement>(`[data-tl-corner="${corner}"]`);
      if (!marker) return null;
      const rect = marker.getBoundingClientRect();
      return { x: rect.left, y: rect.top };
    });
    const rect = stage.getBoundingClientRect();
    geometryRef.current = {
      corners: corners.every((point): point is TimelinePoint => point !== null) ? corners : null,
      left: rect.left, width: rect.width, height: stage.clientHeight,
    };
  }, []);
  useEffect(() => {
    const stage = stageRef.current;
    if (!stage) return;
    measureGeometry();
    const observer = new ResizeObserver(measureGeometry);
    observer.observe(stage);
    window.addEventListener("resize", measureGeometry);
    window.addEventListener("scroll", measureGeometry, true);
    return () => {
      observer.disconnect();
      window.removeEventListener("resize", measureGeometry);
      window.removeEventListener("scroll", measureGeometry, true);
    };
  }, [measureGeometry]);
  useEffect(() => () => setScrubbing(false), [setScrubbing]);

  // Reset view if target frame count changes externally.
  useEffect(() => {
    setView((prev) => resizeView(prev, target.frames, fps, viewportWidth));
  }, [target.id, target.frames, fps, viewportWidth]);

  // Imperatively move the playhead on every frame change (zero React re-renders).
  const positionPlayhead = useCallback((frame: number, activeView: TimelineView) => {
    const el = playheadRef.current;
    if (!el) return;
    const x = playheadToX(activeView, frame);
    const visible = x >= -2 && x <= activeView.width + 2;
    el.style.transform = `translate3d(${x.toFixed(2)}px, 0, 0)`;
    el.style.opacity = visible ? "1" : "0";
  }, []);

  useEffect(() => {
    positionPlayhead(useStore.getState().frame, view);
  }, [view, positionPlayhead]);

  useEffect(() => {
    positionPlayhead(useStore.getState().frame, viewRef.current);
    return useStore.subscribe((state, prev) => {
      if (state.frame === prev.frame) return;
      const curView = viewRef.current;
      positionPlayhead(state.frame, curView);
      if (state.playing && draggingRef.current === "none") {
        const nextView = ensureFrameVisible(curView, state.frame);
        if (nextView !== curView) setView(nextView);
      }
    });
  }, [positionPlayhead]);

  // Non-passive wheel handler for Ctrl+wheel zoom & plain wheel horizontal scroll.
  useEffect(() => {
    const node = trackAreaRef.current;
    if (!node) return;
    const onWheel = (event: WheelEvent) => {
      if (draggingRef.current !== "none") {
        event.preventDefault();
        return;
      }
      const rect = node.getBoundingClientRect();
      if (event.ctrlKey || event.metaKey) {
        event.preventDefault();
        const anchorX = clamp(event.clientX - rect.left, 0, rect.width);
        const factor = Math.exp(-event.deltaY * 0.0045);
        setView((prev) => zoomAt(prev, factor, anchorX));
        return;
      }
      const delta = Math.abs(event.deltaX) > Math.abs(event.deltaY) ? event.deltaX : event.deltaY;
      if (delta === 0) return;
      const cur = viewRef.current;
      if (cur.span >= cur.frames - 1e-3) return;
      event.preventDefault();
      const deltaFrames = (delta / Math.max(1, cur.width)) * cur.span * 0.85;
      setView((prev) => panBy(prev, deltaFrames));
    };
    node.addEventListener("wheel", onWheel, { passive: false });
    return () => node.removeEventListener("wheel", onWheel);
  }, []);

  // Trim actions shared by buttons and keyboard shortcuts.
  const setStartHere = useCallback(() => {
    const f = clamp(useStore.getState().frame, 0, Math.max(0, target.frames - 1));
    const [, end] = useStore.getState().trims[target.id] ?? [0, target.frames];
    const nextEnd = Math.max(end, f + 1);
    setTrim(target.id, [f, nextEnd]);
  }, [target.id, target.frames, setTrim]);

  const setEndHere = useCallback(() => {
    const f = clamp(useStore.getState().frame, 0, Math.max(0, target.frames - 1));
    const [start] = useStore.getState().trims[target.id] ?? [0, target.frames];
    const nextStart = Math.min(start, f);
    setTrim(target.id, [nextStart, f + 1]);
  }, [target.id, target.frames, setTrim]);

  const resetTrim = useCallback(() => {
    setTrim(target.id, [0, target.frames]);
  }, [target.id, target.frames, setTrim]);

  const jumpTo = useCallback((frame: number) => {
    const clamped = clamp(Math.round(frame), 0, target.frames - 1);
    setFrame(clamped, true);
    setView((prev) => ensureFrameVisible(prev, clamped));
  }, [target.frames, setFrame]);

  // Global keyboard shortcuts (never hijack inputs, dialogs, O, or focused buttons on Space).
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey) return;
      if (document.querySelector('[role="dialog"], dialog[open], [aria-modal="true"]')) return;
      const el = event.target instanceof HTMLElement ? event.target : null;
      if (el && (el.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName))) return;

      const key = event.key;
      const role = el?.getAttribute("role");
      const state = useStore.getState();
      const curTrim = state.trims[target.id] ?? [0, target.frames];

      if (key === " ") {
        if (el && (/^(BUTTON|A|SUMMARY)$/.test(el.tagName) || role === "button" || role === "radio" || role === "switch" || role === "slider")) {
          return;
        }
        event.preventDefault();
        state.setPlaying(!state.playing);
      } else if (key === "ArrowLeft" || key === "ArrowRight") {
        if (role === "slider") return; // trim handles own their arrow keys
        event.preventDefault();
        const step = event.shiftKey ? Math.max(1, Math.round(fps)) : 1;
        const next = state.frame + (key === "ArrowRight" ? step : -step);
        state.setFrame(next, !event.repeat);
        setView((prev) => ensureFrameVisible(prev, clamp(next, 0, target.frames - 1)));
      } else if ((key === "[" || key === "]") && state.paintMode) {
        return; // the size of the brush, see Stage
      } else if (key === "[") {
        event.preventDefault();
        setStartHere();
      } else if (key === "]") {
        event.preventDefault();
        setEndHere();
      } else if (key === "Home") {
        event.preventDefault();
        jumpTo(curTrim[0]);
      } else if (key === "End") {
        event.preventDefault();
        jumpTo(curTrim[1] - 1);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [target.id, target.frames, fps, setStartHere, setEndHere, jumpTo]);

  // Move floating bubble directly via ref to stay butter-smooth.
  const placeBubble = useCallback((x: number, frame: number, visible: boolean, scrubbing: boolean) => {
    bubbleRef.current?.place(x, frame, visible, scrubbing, viewRef.current.width);
  }, []);

  const localX = (clientX: number, clientY: number) => {
    const { corners, left, width, height } = geometryRef.current;
    const layoutWidth = viewRef.current.width;
    if (corners) {
      const x = projectedLocalX(corners, clientX, clientY, layoutWidth, height);
      if (x !== null) return clamp(x, 0, layoutWidth);
    }
    if (width <= 0) return 0;
    return clamp((clientX - left) * (layoutWidth / width), 0, layoutWidth);
  };

  // Pointer scrubbing on ruler / strip overlay.
  const startScrub = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return;
    if (draggingRef.current !== "none") return;
    if ((event.target as HTMLElement).closest(".tl-trim-handle, .tl-face-pin")) return;
    event.preventDefault();
    measureGeometry();
    event.currentTarget.setPointerCapture(event.pointerId);
    activePointerIdRef.current = event.pointerId;
    draggingRef.current = "scrub";
    setScrubbing(true);
    if (useStore.getState().playing) setPlaying(false);
    const x = localX(event.clientX, event.clientY);
    const f = xToFrameIndex(viewRef.current, x);
    setFrame(f, true);
    placeBubble(x, f, true, true);
  };

  const moveTrack = (event: ReactPointerEvent<HTMLDivElement>) => {
    const gesture = draggingRef.current;
    if (gesture === "start" || gesture === "end") return;
    if (gesture === "scrub" && activePointerIdRef.current !== event.pointerId) return;
    const x = localX(event.clientX, event.clientY);
    const f = xToFrameIndex(viewRef.current, x);
    if (draggingRef.current === "scrub") {
      setFrame(f);
      placeBubble(x, f, true, true);
    } else if (draggingRef.current === "none") {
      placeBubble(x, f, true, false);
    }
  };

  const endScrub = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (draggingRef.current !== "scrub" || activePointerIdRef.current !== event.pointerId) return;
    draggingRef.current = "none";
    activePointerIdRef.current = null;
    setScrubbing(false);
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId);
    }
    const x = localX(event.clientX, event.clientY);
    const f = xToFrameIndex(viewRef.current, x);
    placeBubble(x, f, event.currentTarget.matches(":hover"), false);
  };

  const leaveTrack = () => {
    if (draggingRef.current === "none") bubbleRef.current?.setVisible(false);
  };

  // Trim handle pointer drag with magnetic snap to playhead.
  const startTrimDrag = (edge: "start" | "end") => (event: ReactPointerEvent<HTMLDivElement>) => {
    if (event.button !== 0 || draggingRef.current !== "none") return;
    event.preventDefault();
    event.stopPropagation();
    measureGeometry();
    event.currentTarget.setPointerCapture(event.pointerId);
    activePointerIdRef.current = event.pointerId;
    draggingRef.current = edge;
    trimPointerRef.current = { edge, pointerId: event.pointerId, startX: event.clientX, moved: false };
    setSnappedEdge(null);
  };

  const updateTrimFromPointer = (edge: "start" | "end", clientX: number, clientY: number) => {
    const curView = viewRef.current;
    const x = localX(clientX, clientY);
    const curFrame = useStore.getState().frame;
    const [curStart, curEnd] = useStore.getState().trims[target.id] ?? [0, target.frames];
    const isInView = (frame: number) => frame >= curView.start - 0.5 && frame <= curView.start + curView.span + 0.5;

    if (edge === "start") {
      const snapX = frameToX(curView, curFrame);
      const snapped = Math.abs(x - snapX) <= SNAP_PX && curFrame < curEnd && isInView(curFrame);
      const next = snapped ? curFrame : clamp(Math.round(curView.start + (x / curView.width) * curView.span), 0, curEnd - 1);
      setSnappedEdge(snapped ? "start" : null);
      setTrim(target.id, [next, curEnd]);
      placeBubble(frameToX(curView, next), next, true, true);
    } else {
      const snapEnd = curFrame + 1;
      const snapX = frameToX(curView, snapEnd);
      const snapped = Math.abs(x - snapX) <= SNAP_PX && snapEnd > curStart && isInView(snapEnd);
      const next = snapped ? snapEnd : clamp(Math.round(curView.start + (x / curView.width) * curView.span), curStart + 1, target.frames);
      setSnappedEdge(snapped ? "end" : null);
      setTrim(target.id, [curStart, next]);
      placeBubble(frameToX(curView, next), Math.max(0, next - 1), true, true);
    }
  };

  const moveTrimDrag = (edge: "start" | "end") => (event: ReactPointerEvent<HTMLDivElement>) => {
    if (draggingRef.current !== edge || activePointerIdRef.current !== event.pointerId) return;
    event.stopPropagation();
    const gesture = trimPointerRef.current;
    if (!gesture || gesture.edge !== edge || gesture.pointerId !== event.pointerId) return;
    if (!gesture.moved && Math.abs(event.clientX - gesture.startX) < TRIM_DRAG_THRESHOLD_PX) return;
    gesture.moved = true;
    updateTrimFromPointer(edge, event.clientX, event.clientY);
  };

  const endTrimDrag = (edge: "start" | "end") => (event: ReactPointerEvent<HTMLDivElement>) => {
    if (draggingRef.current !== edge || activePointerIdRef.current !== event.pointerId) return;
    event.stopPropagation();
    const gesture = trimPointerRef.current;
    const moved = gesture?.edge === edge && gesture.pointerId === event.pointerId && gesture.moved;
    if (event.type === "pointerup" && gesture?.edge === edge && gesture.pointerId === event.pointerId) {
      const distance = Math.abs(event.clientX - gesture.startX);
      if (moved || distance >= TRIM_DRAG_THRESHOLD_PX) {
        updateTrimFromPointer(edge, event.clientX, event.clientY);
      } else {
        // A click on a trim grip should still seek to the frame underneath it.
        const x = localX(event.clientX, event.clientY);
        const frame = xToFrameIndex(viewRef.current, x);
        setPlaying(false);
        setFrame(frame, true);
      }
    }
    draggingRef.current = "none";
    activePointerIdRef.current = null;
    trimPointerRef.current = null;
    setSnappedEdge(null);
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId);
    }
    bubbleRef.current?.hide();
  };

  const handleLostPointerCapture = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (activePointerIdRef.current !== event.pointerId) return;
    activePointerIdRef.current = null;
    draggingRef.current = "none";
    setScrubbing(false);
    trimPointerRef.current = null;
    setSnappedEdge(null);
    bubbleRef.current?.hide();
  };

  const onTrimKeyDown = (edge: "start" | "end") => (event: ReactKeyboardEvent<HTMLDivElement>) => {
    const step = event.shiftKey ? Math.max(1, Math.round(fps)) : 1;
    let delta = 0;
    if (event.key === "ArrowLeft") delta = -step;
    else if (event.key === "ArrowRight") delta = step;
    else if (event.key === "Home") delta = -target.frames;
    else if (event.key === "End") delta = target.frames;
    else return;
    event.preventDefault();
    event.stopPropagation();
    if (edge === "start") {
      const next = clamp(trimStart + delta, 0, trimEnd - 1);
      setTrim(target.id, [next, trimEnd]);
      setView((prev) => ensureFrameVisible(prev, next));
    } else {
      const next = clamp(trimEnd + delta, trimStart + 1, target.frames);
      setTrim(target.id, [trimStart, next]);
      setView((prev) => ensureFrameVisible(prev, next - 1));
    }
  };

  // Zoom helpers anchored on playhead if visible, else viewport center.
  const zoomAnchorX = () => {
    const cur = viewRef.current;
    const px = playheadToX(cur, useStore.getState().frame);
    return px >= 0 && px <= cur.width ? px : cur.width / 2;
  };
  const maxZoom = Math.max(1, maxZoomFor(target.frames, viewportWidth));
  const curZoom = zoomRatio(view);
  const zoomSliderVal = maxZoom > 1.001 ? clamp(Math.log(curZoom) / Math.log(maxZoom), 0, 1) : 0;

  const setZoomSlider = (value: number) => {
    const ratio = maxZoom > 1.001 ? Math.pow(maxZoom, clamp(value, 0, 1)) : 1;
    setView((prev) => zoomToRatio(prev, ratio, zoomAnchorX()));
  };

  const ticks = useMemo(() => buildTicks(view, 86), [view]);
  const trimPair = useMemo<Trim>(() => [trimStart, trimEnd], [trimStart, trimEnd]);

  // Flat pixel geometry for trim scrims & handles (exact linear mapping).
  const trimStartX = clamp(frameToX(view, trimStart), -20, view.width + 20);
  const trimEndX = clamp(frameToX(view, trimEnd), -20, view.width + 20);
  const startVisible = trimStart >= view.start - 0.5 && trimStart <= view.start + view.span + 0.5;
  const endVisible = trimEnd >= view.start - 0.5 && trimEnd <= view.start + view.span + 0.5;

  useEffect(() => {
    const gesture = draggingRef.current;
    if ((gesture === "start" && !startVisible) || (gesture === "end" && !endVisible)) {
      activePointerIdRef.current = null;
      trimPointerRef.current = null;
      draggingRef.current = "none";
      setSnappedEdge(null);
      bubbleRef.current?.hide();
    }
  }, [startVisible, endVisible]);

  const faceX = faceFrame !== undefined ? playheadToX(view, faceFrame) : null;
  const faceVisible = faceX !== null && faceX >= -10 && faceX <= view.width + 10;
  const facePinX = faceX !== null ? clamp(faceX, 11, Math.max(11, view.width - 11)) : 0;

  return (
    <section className="panel tl-panel" aria-label="Timeline">
      <div className="tl-top">
        <TargetChips targets={targets} activeId={target.id} onSelect={onSelectTarget} />

        <div className="tl-transport" role="group" aria-label="Playback">
          <button type="button" className="tl-btn" title="Jump to start point (Home)" aria-label="Jump to start point"
            onClick={() => jumpTo(trimStart)}>
            <span aria-hidden>⏮️</span><small className="word" aria-hidden>Start</small>
          </button>
          <button type="button" className="tl-btn" title="One frame back (←)" aria-label="One frame back"
            onClick={() => jumpTo(useStore.getState().frame - 1)}>
            <span aria-hidden>⏪</span><small className="word" aria-hidden>Back</small>
          </button>
          <button type="button" className="tl-play" title={playing ? "Pause (Space)" : "Play (Space)"}
            aria-label={playing ? "Pause" : "Play"} aria-pressed={playing}
            onClick={() => setPlaying(!playing)}>
            <span aria-hidden>{playing ? "⏸️" : "▶️"}</span><small className="word" aria-hidden>{playing ? "Pause" : "Play"}</small>
          </button>
          <button type="button" className="tl-btn" title="One frame forward (→)" aria-label="One frame forward"
            onClick={() => jumpTo(useStore.getState().frame + 1)}>
            <span aria-hidden>⏩</span><small className="word" aria-hidden>Next</small>
          </button>
          <button type="button" className="tl-btn" title="Jump to end point (End)" aria-label="Jump to end point"
            onClick={() => jumpTo(trimEnd - 1)}>
            <span aria-hidden>⏭️</span><small className="word" aria-hidden>End</small>
          </button>
        </div>

        <TimeReadout fps={fps} totalFrames={target.frames} selectedFrames={trimEnd - trimStart} />

        <div className="tl-trim-actions" role="group" aria-label="Trim range">
          <button type="button" className="tl-pill" title="Set start here ([)" onClick={setStartHere}>
            <span aria-hidden>✂️</span> Start
          </button>
          <button type="button" className="tl-pill" title="Set end here (])" onClick={setEndHere}>
            End <span aria-hidden>✂️</span>
          </button>
          <button type="button" className="tl-pill tl-pill-ghost" title="Reset trim to full clip" disabled={!isTrimmed} onClick={resetTrim}>
            Reset
          </button>
        </div>

        <div className="tl-zoom" role="group" aria-label="Timeline zoom">
          <button type="button" className="tl-btn tl-btn-sm" title="Zoom out" aria-label="Zoom out"
            disabled={curZoom <= 1.01} onClick={() => setView((prev) => zoomAt(prev, 0.65, zoomAnchorX()))}>
            <span aria-hidden>−</span>
          </button>
          <input
            type="range"
            className="tl-zoom-slider"
            min={0}
            max={1}
            step={0.005}
            value={zoomSliderVal}
            disabled={maxZoom <= 1.001}
            aria-label="Zoom timeline"
            aria-valuetext={`${curZoom.toFixed(curZoom < 10 ? 1 : 0)}x`}
            style={{ "--fill": `${zoomSliderVal * 100}%` } as CSSProperties}
            onChange={(event) => setZoomSlider(Number(event.target.value))}
          />
          <button type="button" className="tl-btn tl-btn-sm" title="Zoom in" aria-label="Zoom in"
            disabled={curZoom >= maxZoom - 0.01} onClick={() => setView((prev) => zoomAt(prev, 1.55, zoomAnchorX()))}>
            <span aria-hidden>+</span>
          </button>
          <button type="button" className="tl-zoom-badge mono" title="Fit whole clip"
            disabled={curZoom <= 1.01} onClick={() => setView(makeFullView(target.frames, fps, viewportWidth))}>
            {curZoom <= 1.01 ? "Fit" : `${curZoom < 10 ? curZoom.toFixed(1) : Math.round(curZoom)}×`}
          </button>
        </div>

        <ShortcutsPopover open={shortcutsOpen} setOpen={setShortcutsOpen} />
      </div>

      <div className="tl-lanes" ref={trackAreaRef}>
        <div
          className="tl-stage"
          ref={stageRef}
          onPointerDown={startScrub}
          onPointerMove={moveTrack}
          onPointerUp={endScrub}
          onPointerCancel={endScrub}
          onLostPointerCapture={handleLostPointerCapture}
          onPointerLeave={leaveTrack}
        >
          <i className="tl-coordinate-anchor" data-tl-corner="tl" aria-hidden="true" />
          <i className="tl-coordinate-anchor" data-tl-corner="tr" aria-hidden="true" />
          <i className="tl-coordinate-anchor" data-tl-corner="br" aria-hidden="true" />
          <i className="tl-coordinate-anchor" data-tl-corner="bl" aria-hidden="true" />
          <div className="tl-ruler" aria-hidden="true">
            {paintFrames.map((frame) => <i key={frame} className="tl-paint-pin" style={{ transform: `translate3d(${frameToX(view, frame).toFixed(1)}px, 0, 0) translateX(-50%)` }} />)}
            {ticks.map((tick, index) => (
              <div
                key={`${tick.major ? "M" : "m"}-${tick.frame}-${index}`}
                className={`tl-tick${tick.major ? " is-major" : ""}`}
                style={{ transform: `translate3d(${tick.x.toFixed(1)}px, 0, 0)` }}
              >
                <i />
                {tick.label && <span>{tick.label}</span>}
              </div>
            ))}
          </div>

          {faceVisible && faceX !== null && faceFrame !== undefined && (
            <button
              type="button"
              className="tl-face-pin"
              style={{ transform: `translate3d(${facePinX.toFixed(1)}px, 0, 0) translateX(-50%)` }}
              title={`Detected faces at frame ${faceFrame} (${formatTime(faceFrame, fps)}) — click to jump`}
              aria-label={`Jump to detected faces at frame ${faceFrame}`}
              onPointerDown={(event) => event.stopPropagation()}
              onClick={(event) => {
                event.stopPropagation();
                jumpTo(faceFrame);
              }}
            >
              <span aria-hidden>👤</span>
            </button>
          )}

          <div className="tl-track">
            <Filmstrip targetId={target.id} aspect={aspect} view={view} />

            {/* Flat exact trim overlays outside the curved strip */}
            {trimStartX > 0 && (
              <div className="tl-trim-shade tl-trim-shade-left" style={{ width: `${Math.min(view.width, trimStartX)}px` }} aria-hidden="true" />
            )}
            {trimEndX < view.width && (
              <div className="tl-trim-shade tl-trim-shade-right"
                style={{ left: `${Math.max(0, trimEndX)}px`, width: `${Math.max(0, view.width - Math.max(0, trimEndX))}px` }}
                aria-hidden="true" />
            )}
            <div
              className="tl-trim-border"
              style={{
                left: `${Math.max(0, trimStartX)}px`,
                width: `${Math.max(0, Math.min(view.width, trimEndX) - Math.max(0, trimStartX))}px`,
              }}
              aria-hidden="true"
            />
          </div>

          {startVisible && (
            <div
              role="slider"
              tabIndex={0}
              className={`tl-trim-handle tl-trim-handle-start${snappedEdge === "start" ? " is-snapped" : ""}`}
              style={{ transform: `translate3d(${trimStartX.toFixed(1)}px, 0, 0)` }}
              aria-label="Trim start frame"
              aria-valuemin={0}
              aria-valuemax={Math.max(0, trimEnd - 1)}
              aria-valuenow={trimStart}
              aria-valuetext={`${formatTime(trimStart, fps)}, frame ${trimStart}`}
              title={`Start: ${formatTime(trimStart, fps)} (frame ${trimStart}) · drag or press [`}
              onPointerDown={startTrimDrag("start")}
              onPointerMove={moveTrimDrag("start")}
              onPointerUp={endTrimDrag("start")}
              onPointerCancel={endTrimDrag("start")}
              onKeyDown={onTrimKeyDown("start")}
            >
              <i aria-hidden />
            </div>
          )}

          {endVisible && (
            <div
              role="slider"
              tabIndex={0}
              className={`tl-trim-handle tl-trim-handle-end${snappedEdge === "end" ? " is-snapped" : ""}`}
              style={{ transform: `translate3d(${trimEndX.toFixed(1)}px, 0, 0)` }}
              aria-label="Trim end frame (exclusive)"
              aria-valuemin={Math.min(target.frames, trimStart + 1)}
              aria-valuemax={target.frames}
              aria-valuenow={trimEnd}
              aria-valuetext={`${formatTime(trimEnd, fps)}, frame ${trimEnd}`}
              title={`End: ${formatTime(trimEnd, fps)} (frame ${trimEnd}) · drag or press ]`}
              onPointerDown={startTrimDrag("end")}
              onPointerMove={moveTrimDrag("end")}
              onPointerUp={endTrimDrag("end")}
              onPointerCancel={endTrimDrag("end")}
              onKeyDown={onTrimKeyDown("end")}
            >
              <i aria-hidden />
            </div>
          )}

          <div className="tl-playhead" ref={playheadRef} aria-hidden="true">
            <span className="tl-playhead-cap" />
            <span className="tl-playhead-line" />
          </div>

          <ScrubBubble
            ref={bubbleRef}
            targetId={target.id}
            fps={fps}
          />
        </div>

        <OverviewBar targetId={target.id} view={view} trim={trimPair} peopleFrame={faceFrame} onViewChange={setView} />
      </div>
    </section>
  );
}

/** Tiny leaf component so 60fps playback only re-renders this clock readout. */
function TimeReadout({ fps, totalFrames, selectedFrames }: { fps: number; totalFrames: number; selectedFrames: number }) {
  const frame = useStore((s) => s.frame);
  const full = selectedFrames >= totalFrames;
  return (
    <div className="tl-readout" aria-live="off">
      <div className="tl-readout-now mono">
        <strong>{formatTime(frame, fps, "tenths")}</strong>
        <span className="tl-readout-frame">f{frame}</span>
      </div>
      <div className="tl-readout-meta mono" title="Total clip length and selected trim length">
        <span>{formatDuration(totalFrames, fps)} total</span>
        <span aria-hidden>·</span>
        <span className={full ? "" : "tl-readout-sel"}>{full ? "Full clip" : `${formatDuration(selectedFrames, fps)} selected`}</span>
      </div>
    </div>
  );
}

function useRested<T>(value: T, ms: number): T {
  const [rested, setRested] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setRested(value), ms);
    return () => clearTimeout(timer);
  }, [value, ms]);
  return rested;
}

type BubbleState = { visible: boolean; frame: number; scrubbing: boolean };
type ScrubBubbleHandle = {
  place(x: number, frame: number, visible: boolean, scrubbing: boolean, width: number): void;
  setVisible(visible: boolean): void;
  hide(): void;
};

const ScrubBubble = forwardRef<ScrubBubbleHandle, { targetId: string; fps: number }>(function ScrubBubble({ targetId, fps }, ref) {
  const element = useRef<HTMLDivElement>(null);
  const [bubble, setBubble] = useState<BubbleState>({ visible: false, frame: 0, scrubbing: false });
  useImperativeHandle(ref, () => ({
    place(x, frame, visible, scrubbing, width) {
      const half = 72;
      const clampedX = clamp(x, half, Math.max(half, width - half));
      if (element.current) element.current.style.transform = `translate3d(${clampedX.toFixed(1)}px, 0, 0) translateX(-50%)`;
      setBubble((prev) => prev.visible === visible && prev.frame === frame && prev.scrubbing === scrubbing
        ? prev : { visible, frame, scrubbing });
    },
    setVisible(visible) { setBubble((prev) => prev.visible === visible ? prev : { ...prev, visible }); },
    hide() { setBubble((prev) => prev.visible || prev.scrubbing ? { ...prev, visible: false, scrubbing: false } : prev); },
  }), []);
  // The time follows the pointer at once; the picture is asked for when the pointer rests, not for every frame passed.
  const rested = useRested(bubble.frame, 80);
  const { url, loading } = useThumb(bubble.visible ? targetId : null, bubble.visible ? rested : null, { width: 160, priority: bubble.scrubbing ? -100 : -10 });
  return (
    <div ref={element} className={`tl-bubble${bubble.visible ? " is-open" : ""}${bubble.scrubbing ? " is-scrub" : ""}`} aria-hidden="true">
      <div className="tl-bubble-frame">
        {url ? (
          <img src={url} alt="" draggable={false} />
        ) : (
          <div className={`tl-bubble-ph${loading ? " is-loading" : ""}`} />
        )}
      </div>
      <div className="tl-bubble-meta mono">
        <strong>{formatTime(bubble.frame, fps, "tenths")}</strong>
        <span>f{bubble.frame}</span>
      </div>
    </div>
  );
});

function ShortcutsPopover({ open, setOpen }: { open: boolean; setOpen: (open: boolean) => void }) {
  const rootRef = useRef<HTMLDivElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!open) return;
    const onDown = (event: PointerEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.stopPropagation();
      setOpen(false);
      buttonRef.current?.focus();
    };
    window.addEventListener("pointerdown", onDown);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("pointerdown", onDown);
      window.removeEventListener("keydown", onKey);
    };
  }, [open, setOpen]);

  return (
    <div className="tl-keys-wrap" ref={rootRef}>
      <button
        ref={buttonRef}
        type="button"
        className="tl-btn"
        aria-expanded={open}
        aria-haspopup="true"
        aria-label="Keyboard shortcuts"
        title="Keyboard shortcuts"
        onClick={() => setOpen(!open)}
      >
        <span aria-hidden>⌨️</span><small className="word" aria-hidden>Keys</small>
      </button>
      {open && (
        <div className="tl-keys-pop" role="region" aria-label="Timeline keyboard shortcuts">
          <div className="tl-keys-head">
            <span aria-hidden>⌨️</span> Keyboard shortcuts
          </div>
          <dl className="tl-keys-list">
            {SHORTCUTS.map((item) => (
              <div key={item.keys} className="tl-keys-row">
                <dt className="mono">{item.keys}</dt>
                <dd>{item.desc}</dd>
              </div>
            ))}
          </dl>
        </div>
      )}
    </div>
  );
}
