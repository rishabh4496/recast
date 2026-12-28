import { useEffect, useRef, type CSSProperties, type PointerEvent } from "react";
import { useStore } from "../store";
import { IconButton } from "../ui/ui";
import { useView, type Viewport } from "./viewport";

const percent = (viewport: Viewport) => Math.round(viewport.view.zoom * 100);
const level = (viewport: Viewport) => Math.round(viewport.level * 1000) / 1000;
const isFit = (viewport: Viewport) => viewport.atFit;

export function ZoomBar({ viewport }: { viewport: Viewport }) {
  const zoom = useView(viewport, percent), value = useView(viewport, level), fit = useView(viewport, isFit);
  return (
    <div className="stage-bar stage-ui" role="group" aria-label="Zoom">
      <IconButton emoji="➖" text="Out" label="Zoom out (−)" onClick={() => viewport.zoomBy(1 / 1.4)} />
      <input type="range" min={0} max={1} step={0.001} value={value} aria-label="Zoom" aria-valuetext={`${zoom}%`}
        style={{ "--fill": `${value * 100}%` } as CSSProperties} onChange={(event) => viewport.setLevel(Number(event.target.value))} />
      <IconButton emoji="➕" text="In" label="Zoom in (+)" onClick={() => viewport.zoomBy(1.4)} />
      <output className="mono">{zoom}%</output>
      <button type="button" className="stage-text" aria-pressed={fit} title="Fit the picture (0 or double click)" onClick={() => viewport.fit()}>Fit</button>
      <button type="button" className="stage-text" aria-pressed={zoom === 100 && !fit} title="Actual size (1)" onClick={() => viewport.zoomTo(1)}>1:1</button>
    </div>
  );
}

const WIDTH = 168;
/** Where you are in the picture; appears when zoomed in. Drag it to move. */
export function MiniMap({ viewport, src, aspect }: { viewport: Viewport; src: string | null; aspect: number }) {
  const fit = useView(viewport, isFit);
  const hole = useRef<HTMLSpanElement>(null);
  const height = Math.min(120, WIDTH / aspect), width = height * aspect;
  useEffect(() => {
    const place = () => {
      const { view, box, media } = viewport;
      const scale = width / (media.width * view.zoom);
      const left = ((media.width * view.zoom - box.width) / 2 - view.x) * scale, top = ((media.height * view.zoom - box.height) / 2 - view.y) * scale;
      const x1 = Math.max(0, left), y1 = Math.max(0, top);
      if (hole.current) {
        hole.current.style.cssText = `transform: translate(${x1}px, ${y1}px); width: ${Math.min(width, left + box.width * scale) - x1}px; height: ${Math.min(height, top + box.height * scale) - y1}px`;
      }
    };
    place();
    return viewport.subscribe(place);
  }, [viewport, width, height, fit]);
  if (fit) return null;
  const move = (event: PointerEvent<HTMLDivElement>) => {
    const box = event.currentTarget.getBoundingClientRect(), { view, media } = viewport;
    viewport.panTo((0.5 - (event.clientX - box.left) / box.width) * media.width * view.zoom, (0.5 - (event.clientY - box.top) / box.height) * media.height * view.zoom);
  };
  return (
    <div className="stage-map stage-ui" aria-hidden style={{ width, height, backgroundImage: src ? `url("${src}")` : undefined }}
      onPointerDown={(event) => { event.currentTarget.setPointerCapture(event.pointerId); move(event); }}
      onPointerMove={(event) => { if (event.currentTarget.hasPointerCapture(event.pointerId)) move(event); }}>
      <span ref={hole} />
    </div>
  );
}

/** A round magnifier at the pointer: original on the left, swapped on the right. */
export function Loupe({ viewport, original, width, height }: { viewport: Viewport; original: string; width: number; height: number }) {
  const swapped = useStore((s) => (!s.playing && s.preview.key === `${s.targetId}:${s.frame}` ? s.preview.url : null));
  const lens = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const element = lens.current, stage = element?.closest<HTMLElement>(".stage");
    if (!element || !stage) return;
    const stop = new AbortController();
    stage.addEventListener("pointermove", (event) => {
      const box = stage.getBoundingClientRect(), { view, media } = viewport, power = Math.max(1.5, view.zoom * 2.5);
      const x = event.clientX - box.left, y = event.clientY - box.top;
      let inX = (x - box.width / 2 - view.x) / view.zoom + media.width / 2;
      const inY = (y - box.height / 2 - view.y) / view.zoom + media.height / 2;
      if (inX > width) inX -= media.width - width; // the second picture when they are side by side
      const inside = inX >= 0 && inX <= width && inY >= 0 && inY <= height && !(event.target as Element).closest(".stage-ui");
      element.style.opacity = inside ? "1" : "0";
      element.style.transform = `translate(${x}px, ${y}px) translate(-50%, -50%)`;
      for (const image of element.querySelectorAll("img")) {
        image.style.width = `${width * power}px`;
        image.style.transform = `translate(${-inX * power}px, ${-inY * power}px)`;
      }
    }, { signal: stop.signal, passive: true });
    stage.addEventListener("pointerleave", () => { element.style.opacity = "0"; }, { signal: stop.signal });
    return () => stop.abort();
  }, [viewport, width, height]);
  return (
    <div className="stage-loupe" ref={lens} aria-hidden>
      <img src={original} alt="" />
      {swapped && <div><img src={swapped} alt="" /></div>}
    </div>
  );
}
