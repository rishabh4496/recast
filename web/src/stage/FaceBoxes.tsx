import { useEffect, useRef, useState } from "react";
import type { TargetFace } from "../api/types";
import { useStore } from "../store";

const NONE: TargetFace[] = [];

/** Brackets around the people found in this frame; click one to give them a face. */
export function FaceBoxes({ targetId }: { targetId: string }) {
  const visible = useStore((s) => s.options?.mode === "selected" && !s.paintMode && !s.playing && s.peopleFrame[targetId] === s.frame);
  const faces = useStore((s) => s.people[targetId] ?? NONE);
  const sources = useStore((s) => s.sources), assignments = useStore((s) => s.assignments), assign = useStore((s) => s.assign);
  const [open, setOpen] = useState<string | null>(null);
  const triggers = useRef<Record<string, HTMLButtonElement | null>>({});
  useEffect(() => {
    if (!open) return;
    const close = (event: Event) => {
      if (event instanceof KeyboardEvent) {
        if (event.key !== "Escape") return;
        event.stopPropagation();
        const id = open;
        setOpen(null);
        triggers.current[id]?.focus();
      } else if (!(event.target instanceof Element) || !event.target.closest(".stage-face")) {
        setOpen(null);
      }
    };
    addEventListener("pointerdown", close);
    addEventListener("keydown", close);
    return () => { removeEventListener("pointerdown", close); removeEventListener("keydown", close); };
  }, [open]);
  if (!visible) return null;
  const choose = (face: string, source: string | null) => { assign(face, source); setOpen(null); triggers.current[face]?.focus(); };
  return faces.map((face, index) => {
    const [x1, y1, x2, y2] = face.box, width = x2 - x1, height = y2 - y1, corner = Math.min(width, height) * 0.2;
    const source = sources.find((item) => item.id === assignments[face.id]);
    return (
      <div key={face.id} className={`stage-face${source ? " is-assigned" : ""}`} style={{ left: x1, top: y1, width, height, zIndex: open === face.id ? 2 : 1 }}>
        <svg viewBox={`0 0 ${width} ${height}`} aria-hidden>
          <path d={`M0 ${corner}V0H${corner}M${width - corner} 0H${width}V${corner}M${width} ${height - corner}V${height}H${width - corner}M${corner} ${height}H0V${height - corner}`} />
        </svg>
        <div className="stage-face-menu stage-ui">
          <button ref={(node) => { triggers.current[face.id] = node; }} type="button" className="stage-face-name" aria-expanded={open === face.id} onClick={() => setOpen(open === face.id ? null : face.id)}>
            {source ? <img src={source.thumb} alt="" /> : <span aria-hidden>👤</span>}
            <span>{source ? source.name : `Person ${index + 1}: choose a face`}</span>
          </button>
          {open === face.id && (
            <div className="stage-face-options" role="group" aria-label={`New face for person ${index + 1}`}>
              {sources.map((item) => (
                <button key={item.id} type="button" aria-pressed={item === source} title={item.name} onClick={() => choose(face.id, item.id)}>
                  <img src={item.thumb} alt={item.name} />
                </button>
              ))}
              <button type="button" aria-pressed={!source} title="Nobody" onClick={() => choose(face.id, null)}><span role="img" aria-label="Nobody">🚫</span></button>
            </div>
          )}
        </div>
      </div>
    );
  });
}
