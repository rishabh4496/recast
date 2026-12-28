import { useEffect, useId, useRef, useState, type PointerEvent, type ReactNode } from "react";
import { useBackClose } from "./history";

type SheetProps = {
  open: boolean;
  onClose: () => void;
  title?: string;
  emoji?: string;
  full?: boolean;
  children: ReactNode;
};

/** Bottom sheet with drag-to-dismiss handle and system back button support. */
export function Sheet({ open, onClose, title, emoji, full = false, children }: SheetProps) {
  const titleId = useId();
  const panelRef = useRef<HTMLDivElement>(null);
  const dragStart = useRef<number | null>(null);
  const [dragY, setDragY] = useState(0);

  useBackClose(open, onClose);

  useEffect(() => {
    if (!open) {
      setDragY(0);
      return;
    }
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    const prevFocus = document.activeElement as HTMLElement | null;
    panelRef.current?.focus();
    return () => {
      window.removeEventListener("keydown", onKey);
      prevFocus?.focus?.();
    };
  }, [open, onClose]);

  if (!open) return null;

  const onPointerDown = (event: PointerEvent<HTMLDivElement>) => {
    if (full) return;
    dragStart.current = event.clientY;
    event.currentTarget.setPointerCapture(event.pointerId);
  };
  const onPointerMove = (event: PointerEvent<HTMLDivElement>) => {
    if (dragStart.current === null) return;
    const delta = Math.max(0, event.clientY - dragStart.current);
    setDragY(delta);
  };
  const onPointerUp = () => {
    if (dragStart.current === null) return;
    const shouldClose = dragY > 90;
    dragStart.current = null;
    setDragY(0);
    if (shouldClose) onClose();
  };

  return (
    <div className="ph-sheet-backdrop" role="presentation" onClick={onClose}>
      <div
        ref={panelRef}
        tabIndex={-1}
        role="dialog"
        aria-modal="true"
        aria-labelledby={title ? titleId : undefined}
        className={`ph-sheet${full ? " ph-sheet-full" : ""}`}
        style={dragY ? { transform: `translateY(${dragY}px)`, transition: "none" } : undefined}
        onClick={(event) => event.stopPropagation()}
      >
        {!full && (
          <div className="ph-sheet-grip" onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerUp} onPointerCancel={onPointerUp}>
            <span aria-hidden />
          </div>
        )}
        {title && (
          <header className="ph-sheet-head">
            <h2 id={titleId}>{emoji && <span aria-hidden>{emoji} </span>}{title}</h2>
            <button type="button" className="ph-close" aria-label="Close" onClick={onClose}>✕</button>
          </header>
        )}
        <div className="ph-sheet-body">{children}</div>
      </div>
    </div>
  );
}
