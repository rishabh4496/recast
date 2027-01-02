import { useEffect, useRef, type JSX, type KeyboardEvent, type PointerEvent } from "react";
import { useStore, type Trim } from "../store";
import { clamp, clampView, formatTime, minSpanFor, setViewStart, type TimelineView } from "./view";

export type OverviewBarProps = {
  targetId: string;
  view: TimelineView;
  trim: Trim;
  peopleFrame: number | undefined;
  onViewChange: (next: TimelineView) => void;
};

type DragState = {
  pointerId: number;
  mode: "pan" | "start" | "end";
  startX: number;
  width: number;
  initialStart: number;
  initialSpan: number;
  baseView: TimelineView;
};

export function OverviewBar({
  targetId,
  view,
  trim,
  peopleFrame,
  onViewChange,
}: OverviewBarProps): JSX.Element {
  const trackRef = useRef<HTMLDivElement>(null);
  const playheadRef = useRef<HTMLDivElement>(null);
  const dragRef = useRef<DragState | null>(null);
  const viewRef = useRef(view);
  viewRef.current = view;

  useEffect(() => {
    const syncPlayhead = (frame: number) => {
      const el = playheadRef.current;
      const track = trackRef.current;
      if (!el || !track) return;
      const total = Math.max(1, viewRef.current.frames);
      const ratio = clamp((frame + 0.5) / total, 0, 1);
      const x = ratio * track.clientWidth;
      el.style.transform = `translate3d(${x.toFixed(1)}px, 0, 0)`;
    };

    syncPlayhead(useStore.getState().frame);

    const unsubscribe = useStore.subscribe((state, prev) => {
      if (state.frame !== prev.frame) syncPlayhead(state.frame);
    });

    const track = trackRef.current;
    const observer = track
      ? new ResizeObserver(() => syncPlayhead(useStore.getState().frame))
      : null;
    if (track && observer) observer.observe(track);

    return () => {
      unsubscribe();
      observer?.disconnect();
    };
  }, [targetId, view.frames]);

  useEffect(() => {
    dragRef.current = null;
  }, [targetId]);

  const handlePointerDown = (event: PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return;
    const track = trackRef.current;
    if (!track) return;

    const rect = track.getBoundingClientRect();
    if (rect.width <= 0) return;

    const target = event.target as HTMLElement;
    const edge = target.closest("[data-edge]")?.getAttribute("data-edge");
    const insideWindow = Boolean(target.closest(".tl-ov-window"));

    let mode: DragState["mode"] = "pan";
    let baseView = view;

    if (edge === "start") {
      mode = "start";
    } else if (edge === "end") {
      mode = "end";
    } else if (!insideWindow) {
      const clickFrame = ((event.clientX - rect.left) / rect.width) * view.frames;
      baseView = setViewStart(view, clickFrame - view.span * 0.5);
      onViewChange(baseView);
    }

    dragRef.current = {
      pointerId: event.pointerId,
      mode,
      startX: event.clientX,
      width: rect.width,
      initialStart: baseView.start,
      initialSpan: baseView.span,
      baseView,
    };
    track.setPointerCapture(event.pointerId);
    event.preventDefault();
  };

  const handlePointerMove = (event: PointerEvent<HTMLDivElement>) => {
    const drag = dragRef.current;
    if (!drag || drag.pointerId !== event.pointerId) return;

    const deltaFrames = ((event.clientX - drag.startX) / Math.max(1, drag.width)) * drag.baseView.frames;
    const minSpan = minSpanFor(drag.baseView.frames, drag.baseView.width);

    if (drag.mode === "pan") {
      onViewChange(setViewStart(drag.baseView, drag.initialStart + deltaFrames));
    } else if (drag.mode === "start") {
      const end = drag.initialStart + drag.initialSpan;
      const nextStart = clamp(drag.initialStart + deltaFrames, 0, Math.max(0, end - minSpan));
      const nextSpan = Math.max(minSpan, end - nextStart);
      onViewChange(clampView({ ...drag.baseView, start: nextStart, span: nextSpan }));
    } else {
      const nextSpan = clamp(
        drag.initialSpan + deltaFrames,
        minSpan,
        Math.max(minSpan, drag.baseView.frames - drag.initialStart),
      );
      onViewChange(clampView({ ...drag.baseView, start: drag.initialStart, span: nextSpan }));
    }
  };

  const handlePointerEnd = (event: PointerEvent<HTMLDivElement>) => {
    const drag = dragRef.current;
    if (!drag || drag.pointerId !== event.pointerId) return;
    dragRef.current = null;
    if (trackRef.current?.hasPointerCapture(event.pointerId)) {
      trackRef.current.releasePointerCapture(event.pointerId);
    }
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight" && event.key !== "Home" && event.key !== "End") {
      return;
    }
    event.preventDefault();
    event.stopPropagation();

    if (event.key === "Home") {
      onViewChange(setViewStart(view, 0));
      return;
    }
    if (event.key === "End") {
      onViewChange(setViewStart(view, view.frames - view.span));
      return;
    }

    const step = event.shiftKey
      ? Math.max(1, view.span * 0.25)
      : Math.max(1, view.span * 0.08);
    const delta = event.key === "ArrowLeft" ? -step : step;
    onViewChange(setViewStart(view, view.start + delta));
  };

  const frames = Math.max(1, view.frames);
  const isFull = view.span >= frames - 1e-3;
  const maxStart = Math.max(0, frames - view.span);

  const trimStart = clamp(trim[0], 0, frames);
  const trimEnd = clamp(trim[1], trimStart, frames);
  const trimLeftPct = (trimStart / frames) * 100;
  const trimWidthPct = ((trimEnd - trimStart) / frames) * 100;

  const winLeftPct = (view.start / frames) * 100;
  const winWidthPct = (view.span / frames) * 100;

  const faceLeftPct = peopleFrame !== undefined
    ? (clamp(peopleFrame + 0.5, 0, frames) / frames) * 100
    : null;

  const valueText = isFull
    ? "Full clip visible"
    : `${formatTime(view.start, view.fps)} to ${formatTime(view.start + view.span, view.fps)} of ${formatTime(frames, view.fps)}`;

  return (
    <div
      className="tl-ov"
      role="region"
      aria-label="Visible clip window"
      ref={trackRef}
      onPointerDown={handlePointerDown}
      onPointerMove={handlePointerMove}
      onPointerUp={handlePointerEnd}
      onPointerCancel={handlePointerEnd}
      onLostPointerCapture={handlePointerEnd}
    >
      <div className="tl-ov-track" aria-hidden="true" />
      <div
        className="tl-ov-trim"
        aria-hidden="true"
        style={{ left: `${trimLeftPct}%`, width: `${trimWidthPct}%` }}
      />
      {faceLeftPct !== null && peopleFrame !== undefined && (
        <span
          className="tl-ov-face"
          aria-hidden="true"
          title={`Faces found at ${formatTime(peopleFrame, view.fps)}`}
          style={{ left: `${faceLeftPct}%` }}
        />
      )}
      <div className="tl-ov-playhead" ref={playheadRef} aria-hidden="true" />
      <div
        className={isFull ? "tl-ov-window is-full" : "tl-ov-window"}
        tabIndex={0}
        role="slider"
        aria-label="Pan visible clip window"
        aria-valuemin={0}
        aria-valuemax={Math.round(maxStart)}
        aria-valuenow={Math.round(view.start)}
        aria-valuetext={valueText}
        style={{ left: `${winLeftPct}%`, width: `${winWidthPct}%` }}
        onKeyDown={handleKeyDown}
      >
        <span className="tl-ov-edge tl-ov-edge-start" data-edge="start" aria-hidden="true" />
        <span className="tl-ov-edge tl-ov-edge-end" data-edge="end" aria-hidden="true" />
      </div>
    </div>
  );
}
