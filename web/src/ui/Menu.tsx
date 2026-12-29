import { useEffect, useRef, useState, type ReactNode } from "react";

/** A top bar button that opens a panel. Closes on Escape, on a click elsewhere, or when `children` calls `close`. */
export function Menu({ emoji, label, hint, wide, children }: {
  emoji: string; label: string; hint: string; wide?: boolean; children: (close: () => void) => ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null), button = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (event: Event) => {
      if (event instanceof KeyboardEvent) {
        if (event.key !== "Escape") return;
        button.current?.focus();
      } else if (root.current?.contains(event.target as Node)) return;
      setOpen(false);
    };
    addEventListener("pointerdown", close);
    addEventListener("keydown", close);
    return () => { removeEventListener("pointerdown", close); removeEventListener("keydown", close); };
  }, [open]);
  return (
    <div className="menu" ref={root}>
      <button ref={button} type="button" className="btn btn-soft menu-button" aria-expanded={open} aria-haspopup="true" title={hint} onClick={() => setOpen(!open)}>
        <span className="btn-emoji" aria-hidden>{emoji}</span><span className="menu-label">{label}</span>
      </button>
      {open && <div className={`menu-panel${wide ? " menu-wide" : ""}`}>{children(() => { setOpen(false); button.current?.focus(); })}</div>}
    </div>
  );
}
