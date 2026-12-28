import { useEffect, useRef } from "react";
import type { Target } from "../api/types";
import type { Viewport } from "../stage/viewport";
import { useRunningJob, useStore } from "../store";
import { formatTime } from "../timeline/view";
import { Button, Slider, Toggle } from "../ui/ui";
import { activePerson, NO_FACES, NO_PAINT } from "./people";
import { editStrokes, keyAt, keysOf, MAX_KEYS, removeKey, splitKey } from "./strokes";
import "./paint.css";

const TOOLS = [
  { kind: "original", emoji: "🖌️", label: "Keep original", hint: "Paint what should stay as it was: glasses, hair, a hand" },
  { kind: "swapped", emoji: "🎭", label: "New face", hint: "Paint where the new face should show, even where a mask took it away" },
  { kind: "erase", emoji: "🧽", label: "Eraser", hint: "Take paint away" },
] as const;

/** The brushes, undo, and the masks of a video. */
export function PaintBar({ target, viewport }: { target: Target; viewport: Viewport }) {
  const root = useRef<HTMLDivElement>(null);
  const brush = useStore((s) => s.brush), setBrush = useStore((s) => s.setBrush), change = useStore((s) => s.changePaint);
  const frame = useStore((s) => s.frame), person = useStore(activePerson);
  const people = useStore((s) => s.paintPeople[target.id] ?? NO_FACES), paint = useStore((s) => s.paint[target.id] ?? NO_PAINT);
  const canUndo = useStore((s) => Boolean(s.paintPast[target.id]?.length)), canRedo = useStore((s) => Boolean(s.paintFuture[target.id]?.length));
  const { undoPaint, redoPaint, setPaintMode, setFrame } = useStore.getState();
  const keys = person ? keysOf(paint, person) : [], key = keyAt(keys, frame);
  useEffect(() => { // the picture makes room for the tools
    const observer = new ResizeObserver(() => viewport.setRoom((root.current?.offsetHeight ?? 0) + 6));
    observer.observe(root.current!);
    return () => { observer.disconnect(); viewport.setRoom(0); };
  }, [viewport]);
  return (
    <div ref={root} className="paint-bar stage-ui" role="toolbar" aria-label="Paint tools">
      <div className="paint-row">
        {TOOLS.map(({ kind, emoji, label, hint }) => (
          <button key={kind} type="button" className={`paint-tool is-${kind}`} title={hint} aria-pressed={brush.kind === kind} onClick={() => setBrush({ kind })}>
            <span aria-hidden>{emoji}</span><span>{label}</span></button>
        ))}
        <Slider label="Brush" emoji="⭕" value={brush.size} min={0.01} max={0.5} step={0.01} format={(value) => `${Math.round(value * 100)}%`}
          hint="Size of the brush ([ and ], or Alt + scroll)" onChange={(size) => setBrush({ size })} />
        <Button look="ghost" emoji="↩️" aria-label="Undo" title="Undo (Ctrl+Z)" disabled={!canUndo} onClick={undoPaint}>Undo</Button>
        <Button look="ghost" emoji="↪️" aria-label="Redo" title="Redo (Ctrl+Y)" disabled={!canRedo} onClick={redoPaint}>Redo</Button>
        <Button look="ghost" emoji="🧹" aria-label="Clear" title="Remove all paint from this mask" disabled={!key?.strokes.length}
          onClick={() => person && change((old) => editStrokes(old, person, frame, () => []))}>Clear</Button>
      </div>
      {(people.length > 1 || target.kind === "video") && (
        <div className="paint-row paint-masks">
          {people.length > 1 && people.map((face, index) => (
            <button key={face.person} type="button" className="paint-person" aria-pressed={face.person === person} onClick={() => useStore.setState({ paintPerson: face.person })}>
              <img src={face.thumb} alt="" draggable={false} /><span>Face {index + 1}</span></button>
          ))}
          {target.kind === "video" && keys.map((item) => {
            const time = formatTime(item.frame, target.fps, "tenths");
            return (
              <span key={item.frame} className="paint-key">
                <button type="button" aria-current={item === key} title={`Go to the start of this mask, frame ${item.frame}`} onClick={() => setFrame(item.frame)}>🎞️ From {time}</button>
                <button type="button" title="Remove this mask" aria-label={`Remove the mask from ${time}`} onClick={() => person && change((old) => removeKey(old, person, item.frame))}>✕</button>
              </span>
            );
          })}
          {target.kind === "video" && person && keys.length > 0 && (
            <Button look="ghost" emoji="✂️" title="From this frame on, paint changes only what follows" disabled={keys.length >= MAX_KEYS || keys.some((item) => item.frame === frame)}
              onClick={() => change((old) => splitKey(old, person, frame))}>New mask from here</Button>
          )}
        </div>
      )}
      <div className="paint-row paint-end">
        <Hint video={target.kind === "video"} masks={keys.length} />
        <Toggle label="Show paint" emoji="👁️" checked={brush.visible} onChange={(visible) => setBrush({ visible })} />
        <Button look="solid" emoji="✅" title="Leave paint mode (B or Escape)" onClick={() => setPaintMode(false)}>Done</Button>
      </div>
    </div>
  );
}

function Hint({ video, masks }: { video: boolean; masks: number }) {
  const swapping = Boolean(useRunningJob());
  const playing = useStore((s) => s.playing), search = useStore((s) => (s.paintFaces?.key === `${s.targetId}:${s.frame}` ? s.paintFaces : null));
  const text = playing ? "⏸️ Pause the video to paint."
    : swapping && search?.state !== "ready" ? "🚀 A swap is running. You can paint this frame when it is done."
    : !search || search.state === "finding" ? "🔎 Looking for faces in this frame"
    : search.state === "failed" ? `⚠️ ${search.error}`
    : !search.faces.length ? "🙈 No face in this frame, so there is nothing to paint."
    : !video ? "Paint inside the frame around a face. Hold Shift to move the picture."
    : masks > 1 ? "Paint changes the highlighted mask, which holds until the next one starts."
    : "Paint follows the face through the whole video. Use a new mask when something changes, like a hand moving in.";
  const tip = search?.state === "ready" && search.faces.length > 0 && !playing;
  return (
    <p className={`paint-hint${tip ? " is-tip" : ""}`} role="status">{text}
      {search?.state === "failed" && !playing && !swapping && <button type="button" onClick={() => void useStore.getState().findPaintFaces()}>Try again</button>}
    </p>
  );
}
