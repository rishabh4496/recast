import { useEffect, useRef, type KeyboardEvent, type PointerEvent } from "react";

/** A bar between two panels: drag it, use the arrow keys, or double-click for the normal size. */
export function Splitter({ label, upright, value, min, max, flip, onChange, onReset, open, onOpen, arrows, className = "" }: {
  label: string; upright: boolean; // upright bars change a width
  value: number; min: number; max: number;
  flip?: boolean; // the panel is after the bar, so moving right or down makes it smaller
  onChange(value: number): void; onReset(): void;
  open?: boolean; onOpen?(open: boolean): void; arrows?: [open: string, closed: string]; // fold button
  className?: string;
}) {
  const start = useRef<{ pointer: number; at: number; value: number } | null>(null);
  useEffect(() => () => {
    if (start.current) {
      start.current = null;
      delete document.documentElement.dataset.resizing;
    }
  }, []);
  const clamp = (next: number) => Math.min(Math.max(min, max), Math.max(min, next));
  const place = (event: PointerEvent) => (upright ? event.clientX : event.clientY);
  const folded = open === false;
  const onKeyDown = (event: KeyboardEvent) => {
    const step = event.shiftKey ? 50 : 12, sign = flip ? -1 : 1;
    if (event.key === (upright ? "ArrowRight" : "ArrowDown")) onChange(clamp(value + step * sign));
    else if (event.key === (upright ? "ArrowLeft" : "ArrowUp")) onChange(clamp(value - step * sign));
    else if (event.key === "Home") onChange(min);
    else if (event.key === "End") onChange(max);
    else if (event.key === "Enter") onReset();
    else return;
    event.preventDefault();
    event.stopPropagation();
  };
  return (
    <div className={`splitter ${upright ? "splitter-upright" : "splitter-flat"} ${className}`} data-folded={folded || undefined}>
      {!folded && (
        <div className="splitter-bar" role="separator" tabIndex={0} aria-label={label} aria-orientation={upright ? "vertical" : "horizontal"}
          aria-valuenow={Math.round(value)} aria-valuemin={min} aria-valuemax={Math.round(max)} title={`${label}: drag, or double-click for the normal size`}
          onPointerDown={(event) => {
            if (event.button || start.current) return;
            event.currentTarget.setPointerCapture(event.pointerId);
            start.current = { pointer: event.pointerId, at: place(event), value };
            document.documentElement.dataset.resizing = upright ? "x" : "y";
          }}
          onPointerMove={(event) => {
            if (start.current?.pointer === event.pointerId) onChange(clamp(start.current.value + (place(event) - start.current.at) * (flip ? -1 : 1)));
          }}
          onLostPointerCapture={(event) => {
            if (start.current?.pointer !== event.pointerId) return;
            start.current = null; delete document.documentElement.dataset.resizing;
          }}
          onDoubleClick={onReset} onKeyDown={onKeyDown}><i /></div>
      )}
      {onOpen && arrows && (
        <button type="button" className="splitter-fold" aria-expanded={!folded} aria-label={`${folded ? "Show" : "Hide"} the ${label.toLowerCase()}`}
          title={`${folded ? "Show" : "Hide"} the ${label.toLowerCase()}`} onClick={() => onOpen(folded)}>{arrows[folded ? 1 : 0]}</button>
      )}
    </div>
  );
}
