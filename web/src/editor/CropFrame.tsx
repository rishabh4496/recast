import { useEffect, useRef, type CSSProperties, type KeyboardEvent, type PointerEvent } from "react";
import type { Target } from "../api/types";
import { clamp } from "../timeline/view";
import { cropToShape, turnedSize, type Clip, type Crop } from "./model";
import { useEditor } from "./store";

/** Which sides a knob moves: -1 is left or top, 1 is right or bottom, 0 leaves that direction alone. */
type Knob = { x: -1 | 0 | 1; y: -1 | 0 | 1; name: string; cursor: string };
const KNOBS: Knob[] = [
  { x: -1, y: -1, name: "top left", cursor: "nwse-resize" }, { x: 0, y: -1, name: "top", cursor: "ns-resize" }, { x: 1, y: -1, name: "top right", cursor: "nesw-resize" },
  { x: 1, y: 0, name: "right", cursor: "ew-resize" }, { x: 1, y: 1, name: "bottom right", cursor: "nwse-resize" }, { x: 0, y: 1, name: "bottom", cursor: "ns-resize" },
  { x: -1, y: 1, name: "bottom left", cursor: "nesw-resize" }, { x: -1, y: 0, name: "left", cursor: "ew-resize" },
];

const move = ([x, y, w, h]: Crop, dx: number, dy: number): Crop => [clamp(x + dx, 0, 1 - w), clamp(y + dy, 0, 1 - h), w, h];
const sameCrop = (a: Crop | null, b: Crop | null) =>
  a === b || (a !== null && b !== null && a.every((v, i) => Math.abs(v - b[i]) < 1e-7));

/** `shape` is width / height counted in shares of the picture, null is free. `least` is the smallest width and height. */
function resize([x, y, w, h]: Crop, knob: Knob, dx: number, dy: number, shape: number | null, least: [number, number]): Crop {
  // The side across from the knob stays; in a direction the knob does not move, a kept shape grows from the middle.
  const roomX = knob.x < 0 ? x + w : knob.x > 0 ? 1 - x : 2 * Math.min(x + w / 2, 1 - x - w / 2);
  const roomY = knob.y < 0 ? y + h : knob.y > 0 ? 1 - y : 2 * Math.min(y + h / 2, 1 - y - h / 2);
  let width = clamp(w + knob.x * dx, least[0], Math.max(least[0], roomX)), height = clamp(h + knob.y * dy, least[1], Math.max(least[1], roomY));
  if (shape) {
    const byWidth = knob.y === 0 || (knob.x !== 0 && Math.abs(dx) >= Math.abs(dy) * shape);
    width = clamp(byWidth ? w + knob.x * dx : (h + knob.y * dy) * shape, Math.max(least[0], least[1] * shape), Math.min(roomX, roomY * shape));
    height = width / shape;
  }
  const middle = (at: number, old: number, now: number, side: number) => (side < 0 ? at + old - now : side > 0 ? at : at + (old - now) / 2);
  return [clamp(middle(x, w, width, knob.x), 0, 1 - width), clamp(middle(y, h, height, knob.y), 0, 1 - height), width, height];
}

export function CropFrame({ clip, target }: { clip: Clip; target: Target }) {
  const shape = useEditor((s) => s.shape), { hold, changeClip } = useEditor.getState();
  const drag = useRef<{ knob: Knob | null; crop: Crop; x: number; y: number; pointerId: number } | null>(null), room = useRef<HTMLDivElement>(null);
  const size = turnedSize(clip, target), crop = clip.crop ?? ([0, 0, 1, 1] as Crop);
  const least: [number, number] = [Math.min(1, Math.max(0.01, 16 / size.width)), Math.min(1, Math.max(0.01, 16 / size.height))], kept = shape && (shape * size.height) / size.width;
  useEffect(() => () => { if (drag.current) { drag.current = null; hold(false); } }, [hold]);

  const apply = (from: Crop, knob: Knob | null, dx: number, dy: number) => {
    // A frame of another shape first takes the chosen one.
    const base = kept && knob && Math.abs(from[2] / from[3] / kept - 1) > 0.02 ? (cropToShape({ ...clip, crop: from }, target, shape!) ?? from) : from;
    const next = knob ? resize(base, knob, dx, dy, kept, least) : move(base, dx, dy);
    const normalized = next[2] > 0.9995 && next[3] > 0.9995 ? null : next;
    if (sameCrop(clip.crop, normalized)) return;
    changeClip(clip.key, { crop: normalized }, "crop");
  };
  const grab = (event: PointerEvent, knob: Knob | null) => {
    if (event.button !== 0) return;
    event.stopPropagation();
    event.currentTarget.setPointerCapture(event.pointerId);
    drag.current = { knob, crop, x: event.clientX, y: event.clientY, pointerId: event.pointerId };
    hold(true);
  };
  const pull = (event: PointerEvent) => {
    if (!drag.current || drag.current.pointerId !== event.pointerId || !room.current) return;
    const box = room.current.getBoundingClientRect();
    if (box.width <= 0 || box.height <= 0) return;
    const { knob, crop: from, x, y } = drag.current;
    apply(from, knob, (event.clientX - x) / box.width, (event.clientY - y) / box.height);
  };
  const drop = (event?: PointerEvent) => {
    if (event && drag.current && drag.current.pointerId !== event.pointerId) return;
    if (drag.current) hold(false);
    drag.current = null;
  };
  const key = (event: KeyboardEvent, knob: Knob | null) => {
    const step = event.shiftKey ? 0.05 : 0.01, way = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }[event.key];
    if (!way) return;
    if (knob !== null && ((knob.x === 0 && way[0] !== 0) || (knob.y === 0 && way[1] !== 0))) return;
    event.preventDefault();
    event.stopPropagation();
    apply(crop, knob, way[0], way[1]);
  };
  const handlers = (knob: Knob | null) => ({
    onPointerDown: (event: PointerEvent) => grab(event, knob), onPointerMove: pull, onPointerUp: drop, onPointerCancel: drop, onLostPointerCapture: drop, onKeyDown: (event: KeyboardEvent) => key(event, knob),
  });
  const [x, y, w, h] = crop.map((value) => `${value * 100}%`), place = { left: x, top: y, width: w, height: h };
  return (
    <>
      <div className="crop-shade" ref={room}><i style={place} /></div>
      <div className="crop-frame" data-keys tabIndex={0} role="group" aria-label="Crop frame. The arrow keys move it, with Shift farther." style={place} {...handlers(null)}>
        {KNOBS.map((knob) => (
          <button key={knob.name} type="button" className="crop-knob" aria-label={`Crop, ${knob.name}`} {...handlers(knob)}
            style={{ "--x": `${50 + knob.x * 50}%`, "--y": `${50 + knob.y * 50}%`, cursor: knob.cursor } as CSSProperties}><i aria-hidden /></button>
        ))}
      </div>
    </>
  );
}
