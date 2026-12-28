import { useEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type PointerEvent } from "react";
import { fileUrl, frameUrl } from "../api/client";
import { frameAt, timeOf } from "../api/timing";
import type { Target } from "../api/types";
import { PaintSurface } from "../paint/PaintSurface";
import { useStore } from "../store";
import { FaceBoxes } from "./FaceBoxes";
import { useView, type Viewport } from "./viewport";

export type Mode = "swapped" | "split" | "side" | "original";
export type Still = { url: string; key: string };
const keyOf = (id: string, frame: number) => `${id}:${frame}`;
const isCrisp = (viewport: Viewport) => viewport.view.zoom >= 3;
/** Width of the picture area: two pictures and a gap when they are side by side. */
export const planeWidth = (target: Target, mode: Mode) => (mode === "side" ? target.width * 2.03 : target.width);

/** The original frame, once decoded. Loads one at a time and always continues with the newest wish, so scrubbing stays live. */
export function useStill(target: Target | null): Still | null {
  const frame = useStore((s) => (s.playing ? -1 : s.frame));
  const [still, setStill] = useState<Still | null>(null);
  const wish = useRef<Still | null>(null), busy = useRef(false);
  useEffect(() => {
    if (!target || frame < 0) return;
    wish.current = { url: frameUrl(target.id, frame), key: keyOf(target.id, frame) };
    const load = async () => {
      const wanted = wish.current;
      if (busy.current || !wanted) return;
      busy.current = true;
      const image = new Image();
      image.src = wanted.url;
      const loaded = await image.decode().then(() => true, () => false);
      busy.current = false;
      if (loaded) setStill(wanted);
      if (wish.current !== wanted) void load();
    };
    void load();
  }, [target, frame]);
  return still?.key.startsWith(`${target?.id}:`) ? still : null;
}

export function Picture({ target, still, mode, split, onSplit, peek, viewport }: {
  target: Target; still: Still | null; mode: Mode; split: number; onSplit(split: number): void; peek: boolean; viewport: Viewport;
}) {
  const crisp = useView(viewport, isCrisp);
  const paintMode = useStore((s) => s.paintMode);
  const size = { width: target.width, height: target.height };
  const side = mode === "side";
  return (
    <div className="stage-tilt">
      <div className={`stage-plane${crisp ? " is-crisp" : ""}`} style={{ width: planeWidth(target, mode), height: target.height }}>
        <div className="stage-pane" style={size}>
          {still && <img src={still.url} alt={`${target.name}, original`} draggable={false} />}
          {target.kind === "video" && <Player key={target.id} target={target} still={still} />}
          {!side && mode !== "original" && <Swap targetId={target.id} hidden={peek} clip={mode === "split" ? `inset(0 0 0 ${split}%)` : undefined} />}
          <FaceBoxes targetId={target.id} />
          {paintMode && <PaintSurface key={target.id} target={target} />}
          {mode === "split" && <SplitHandle split={split} onSplit={onSplit} />}
          {(side || mode === "split") && <Tag side="left">Original</Tag>}
          {mode === "split" && <Tag side="right">Swapped</Tag>}
        </div>
        {side && (
          <div className="stage-pane stage-pane-second" style={size}>
            <Swap targetId={target.id} hidden={false} />
            <Tag side="left">Swapped</Tag>
          </div>
        )}
      </div>
    </div>
  );
}

const Tag = ({ side, children }: { side: "left" | "right"; children: string }) => <span className={`stage-tag stage-tag-${side}`}>{children}</span>;

/** The swapped frame. A new one is wiped in by a beam of light, over the previous one if it is the same frame. */
function Swap({ targetId, hidden, clip }: { targetId: string; hidden: boolean; clip?: string }) {
  const preview = useStore((s) => s.preview);
  const current = useStore((s) => !s.playing && s.preview.key === keyOf(targetId, s.frame));
  const [shown, setShown] = useState<{ top: string | null; under: string | null; key: string | null }>({ top: null, under: null, key: null });
  if (preview.url !== shown.top) setShown({ top: preview.url, under: preview.key === shown.key ? shown.top : null, key: preview.key });
  if (!current || !shown.top) return null;
  return (
    <div className={`stage-swap${preview.loading ? " is-old" : ""}`} style={{ clipPath: clip, opacity: hidden ? 0 : undefined } as CSSProperties}>
      {shown.under && <img src={shown.under} alt="" draggable={false} />}
      <img key={shown.top} className="stage-reveal" src={shown.top} alt="Swapped picture" draggable={false} />
      <i key={`${shown.top} light`} className="stage-beam" aria-hidden />
    </div>
  );
}

/** Plays the original between the trim points and reports each frame. Stays visible after pausing until the still is there. */
function Player({ target, still }: { target: Target; still: Still | null }) {
  const playing = useStore((s) => s.playing);
  const [visible, setVisible] = useState(false);
  const video = useRef<HTMLVideoElement>(null);
  useEffect(() => {
    if (!playing) setVisible(false); // `still` changed after pausing, or there is nothing to wait for
  }, [still]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    const element = video.current;
    if (!element || !playing) return;
    const { setFrame, setPlaying, toast } = useStore.getState();
    const trim = () => useStore.getState().trims[target.id] ?? [0, target.frames];
    const seek = (frame: number) => { element.currentTime = timeOf(target, frame); };
    let active = true, request = 0, reported = useStore.getState().frame;
    const report = (frame: number) => { reported = frame; setFrame(frame); };
    const restart = () => { seek(trim()[0]); element.play().catch(() => {}); };
    const fail = () => {
      if (!active) return;
      setPlaying(false);
      toast("Your browser cannot play this video, but it can still be swapped. Use the arrow keys to move through it 🎞️");
    };
    const onFrame = (_: number, { mediaTime }: VideoFrameCallbackMetadata) => {
      if (!active) return;
      const frame = frameAt(target, mediaTime), [start, end] = trim();
      if (frame >= end) restart();
      else if (frame >= start) report(frame);
      setVisible(true);
      request = element.requestVideoFrameCallback(onFrame);
    };
    const stopWatching = useStore.subscribe((state) => { // somebody else moved the playhead
      if (state.playing && state.frame !== reported) { reported = state.frame; seek(state.frame); }
    });
    const [start, end] = trim();
    seek(reported >= start && reported < end - 1 ? reported : start);
    request = element.requestVideoFrameCallback(onFrame);
    element.addEventListener("ended", restart);
    element.addEventListener("error", fail);
    if (element.error) fail();
    else element.play().catch((error: DOMException) => { if (error.name !== "AbortError") fail(); });
    return () => {
      active = false;
      stopWatching();
      element.cancelVideoFrameCallback(request);
      element.removeEventListener("ended", restart);
      element.removeEventListener("error", fail);
      element.pause();
    };
  }, [playing, target]);
  return <video ref={video} src={fileUrl(target.id)} playsInline preload="metadata" style={{ opacity: visible ? 1 : 0 }} />;
}

function SplitHandle({ split, onSplit }: { split: number; onSplit(split: number): void }) {
  const drag = (event: PointerEvent<HTMLDivElement>) => {
    const box = event.currentTarget.parentElement!.getBoundingClientRect();
    onSplit(Math.min(100, Math.max(0, ((event.clientX - box.left) / box.width) * 100)));
  };
  const key = (event: KeyboardEvent) => {
    const step = { ArrowLeft: -2, ArrowRight: 2 }[event.key];
    if (!step) return;
    event.preventDefault();
    onSplit(Math.min(100, Math.max(0, split + step)));
  };
  return (
    <div className="stage-split stage-ui" role="slider" tabIndex={0} aria-label="Compare original and swapped" aria-valuemin={0} aria-valuemax={100}
      aria-valuenow={Math.round(split)} style={{ left: `${split}%` }} onKeyDown={key}
      onPointerDown={(event) => { event.currentTarget.setPointerCapture(event.pointerId); drag(event); }}
      onPointerMove={(event) => { if (event.currentTarget.hasPointerCapture(event.pointerId)) drag(event); }}>
      <span aria-hidden>↔️</span>
    </div>
  );
}
