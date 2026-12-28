import { useEffect, useId, useRef, useState, type PointerEvent } from "react";
import type { Paint, Stroke, Target, TargetFace } from "../api/types";
import { useRunningJob, useStore } from "../store";
import { editStrokes, faceAt, faceScale, faceSquare, fromFace, keyAt, keysOf, MAX_STROKES, strokePath, thin, toFace, type Point } from "./strokes";
import { activePerson, NO_FACES, NO_PAINT, paintableFaces } from "./people";

const KINDS = ["original", "swapped"] as const;
type Draft = { face: TargetFace; frame: number; stroke: Stroke };

/** Lies over the picture on the stage: shows the paint and takes the brush. */
export function PaintSurface({ target }: { target: Target }) {
  const id = useId();
  const [draft, setDraft] = useState<Draft | null>(null);
  const drag = useRef<Draft | null>(null), pointer = useRef<Point | null>(null), cursor = useRef<SVGGElement>(null);
  const frame = useStore((s) => s.frame), playing = useStore((s) => s.playing), brush = useStore((s) => s.brush);
  const faces = useStore((s) => paintableFaces(s) ?? NO_FACES), active = useStore(activePerson);
  const people = useStore((s) => s.paintPeople[target.id] ?? NO_FACES);
  const paint = useStore((s) => s.paint[target.id] ?? NO_PAINT);

  const swapping = Boolean(useRunningJob()); // the engine does one thing at a time
  useEffect(() => {
    if (playing || swapping) return;
    const timer = setTimeout(() => {
      const { paintFaces, findPaintFaces } = useStore.getState();
      if (paintFaces?.key !== `${target.id}:${frame}` || paintFaces.state === "failed") void findPaintFaces();
    }, 150); // not for every frame that scrubbing passes
    return () => clearTimeout(timer);
  }, [target.id, frame, playing, swapping]);

  const spot = (event: { clientX: number; clientY: number }, box: DOMRect): Point =>
    [((event.clientX - box.left) / box.width) * target.width, ((event.clientY - box.top) / box.height) * target.height];
  /** The ring around the pointer moves without React. */
  const showCursor = () => {
    const face = drag.current?.face ?? (pointer.current && faceAt(faces, pointer.current, active)), ring = cursor.current;
    if (!ring) return;
    ring.style.display = face && pointer.current ? "" : "none";
    if (!face || !pointer.current) return;
    ring.setAttribute("transform", `translate(${pointer.current.join(" ")})`);
    for (const circle of ring.children) circle.setAttribute("r", String((useStore.getState().brush.size / 2) * faceScale(face.to_face)));
  };
  useEffect(showCursor); // the brush or the faces may have changed

  const down = (event: PointerEvent<SVGSVGElement>) => {
    if (playing || drag.current || event.button !== 0 || event.shiftKey || !event.isPrimary) return; // the others move the picture
    const at = spot(event, event.currentTarget.getBoundingClientRect()), face = faceAt(faces, at, active);
    if (!face) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    useStore.setState({ paintPerson: face.person });
    if ((keyAt(keysOf(paint, face.person), frame)?.strokes.length ?? 0) >= MAX_STROKES)
      return useStore.getState().toast("This mask is full. Clear it, or undo a few strokes 🖌️");
    pointer.current = at;
    setDraft(drag.current = { face, frame, stroke: { kind: brush.kind, size: brush.size, points: thin([toFace(face.to_face, at)]) } });
  };
  const move = (event: PointerEvent<SVGSVGElement>) => {
    const box = event.currentTarget.getBoundingClientRect(), now = drag.current;
    pointer.current = spot(event, box);
    if (now) {
      const samples = event.nativeEvent.getCoalescedEvents?.() ?? [];
      const fresh = (samples.length ? samples : [event]).map((sample) => toFace(now.face.to_face, spot(sample, box)));
      setDraft(drag.current = { ...now, stroke: { ...now.stroke, points: thin([...now.stroke.points, ...fresh]) } });
    }
    showCursor();
  };
  const drop = () => { drag.current = null; setDraft(null); };
  const up = () => {
    const done = drag.current;
    if (!done) return;
    useStore.getState().changePaint((old) => editStrokes(old, done.face.person, done.frame, (strokes) => [...strokes, done.stroke]));
    drop();
  };

  const shown: Paint[] = draft ? editStrokes(paint, draft.face.person, draft.frame, (strokes) => [...strokes, draft.stroke]) : paint;
  const layers = brush.visible || draft ? faces.flatMap((face, index) => {
    const strokes = keyAt(keysOf(shown, face.person), frame)?.strokes ?? [];
    return KINDS.filter((kind) => strokes.some((stroke) => stroke.kind === kind)).map((kind) => ({ key: `${id}${index}${kind}`, face, kind, strokes }));
  }) : [];
  const all = { x: 0, y: 0, width: target.width, height: target.height }, hatch = Math.max(target.width, target.height) / 110;
  return (
    <svg className="paint-surface" viewBox={`0 0 ${target.width} ${target.height}`} aria-label="Painting area"
      onPointerDown={down} onPointerMove={move} onPointerUp={up} onPointerCancel={drop}
      onPointerLeave={() => { if (!drag.current) { pointer.current = null; showCursor(); } }}>
      <defs>
        <pattern id={`${id}hatch`} width={hatch} height={hatch} patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
          <rect className="paint-fill-swapped" width={hatch} height={hatch} opacity="0.55" /><rect className="paint-fill-swapped" width={hatch / 2} height={hatch} />
        </pattern>
        {layers.map(({ key, face, kind, strokes }) => (
          <mask key={key} id={key} maskUnits="userSpaceOnUse" {...all}>
            <g transform={`matrix(${fromFace(face.to_face).join(" ")})`} fill="none" strokeLinecap="round" strokeLinejoin="round">
              {strokes.map((stroke, index) => <path key={index} d={strokePath(stroke.points)} strokeWidth={stroke.size} stroke={stroke.kind === kind ? "white" : "black"} />)}
            </g>
          </mask>
        ))}
      </defs>
      {layers.map(({ key, face, kind }) => ( // outside the square paint has no effect, so it does not show either
        <polygon key={key} className={`paint-layer paint-fill-${kind}`} points={faceSquare(face).join(" ")} mask={`url(#${key})`}
          style={kind === "swapped" ? { fill: `url(#${id}hatch)` } : undefined} />
      ))}
      {faces.map((face) => {
        const corners = faceSquare(face), number = people.findIndex((other) => other.person === face.person) + 1;
        const [x, y] = corners.reduce((top, corner) => (corner[1] < top[1] ? corner : top));
        return (
          <g key={face.id} className={`paint-face${face.person === active ? " is-active" : ""}`}>
            <polygon className="paint-face-back" points={corners.join(" ")} /><polygon points={corners.join(" ")} />
            {faces.length > 1 && <text x={x} y={y} dy="-0.5em">Face {number}</text>}
          </g>
        );
      })}
      <g ref={cursor} className="paint-cursor" style={{ display: "none" }}><circle className="paint-cursor-back" /><circle /></g>
    </svg>
  );
}
