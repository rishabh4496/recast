import { useEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { useStore } from "./store";
import { themes, type ThemeId } from "./theme/themes";
import { IconButton } from "./ui/ui";

export function TopBar() {
  const calm = useStore((s) => s.calm), setCalm = useStore((s) => s.setCalm);
  return (
    <header className="topbar">
      <h1 className="brand"><span aria-hidden>🎭</span> Recast</h1>
      <EngineStatus />
      <GpuMeter />
      <ThemePicker />
      <IconButton emoji={calm ? "🧘" : "🌀"} label={calm ? "Motion is off. Turn it on" : "Motion is on. Turn it off"} onClick={() => setCalm(!calm)} />
    </header>
  );
}

function EngineStatus() {
  const engine = useStore((s) => s.engine), connected = useStore((s) => s.connected);
  const running = useStore((s) => s.jobs.some((job) => job.state === "running"));
  const [state, text] = !connected ? ["error", "Server not connected"]
    : engine.state !== "ready" ? [engine.state, engine.message]
    : running ? ["busy", "Swapping"] : ["ready", "Engine ready"];
  return (
    <p className={`engine engine-${state}`} role="status" title={engine.provider ? `Runs on ${engine.provider}` : engine.message}>
      <i aria-hidden />{text}
    </p>
  );
}

function GpuMeter() {
  const gpu = useStore((s) => s.gpu);
  if (!gpu) return null;
  const share = gpu.memory_used / gpu.memory_total;
  const gb = (bytes: number) => (bytes / 2 ** 30).toFixed(1);
  return (
    <div className="gpu" title={`${gpu.name}: graphics memory in use`}>
      <span aria-hidden>⚡</span>
      <span>{gpu.name.replace(/NVIDIA |GeForce /g, "")}</span>
      <meter min={0} max={1} high={0.9} value={share} aria-label="Graphics memory" />
      <span className="mono">{gb(gpu.memory_used)} / {gb(gpu.memory_total)} GB</span>
    </div>
  );
}

function ThemePicker() {
  const themeId = useStore((s) => s.themeId), calm = useStore((s) => s.calm);
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const current = themes.find((theme) => theme.id === themeId)!;
  useEffect(() => {
    if (!open) return;
    const close = (event: Event) => {
      if (event instanceof KeyboardEvent ? event.key === "Escape" : !root.current?.contains(event.target as Node)) setOpen(false);
    };
    addEventListener("pointerdown", close);
    addEventListener("keydown", close);
    return () => { removeEventListener("pointerdown", close); removeEventListener("keydown", close); };
  }, [open]);

  /** The new theme spreads out from where you clicked. */
  const choose = (id: ThemeId, x: number, y: number) => {
    const apply = () => flushSync(() => useStore.getState().setTheme(id));
    if (calm || !document.startViewTransition) return apply();
    const radius = Math.hypot(Math.max(x, innerWidth - x), Math.max(y, innerHeight - y));
    document.startViewTransition(apply).ready.then(() => {
      document.documentElement.animate(
        { clipPath: [`circle(0 at ${x}px ${y}px)`, `circle(${radius}px at ${x}px ${y}px)`] },
        { duration: 650, easing: "cubic-bezier(0.3, 0, 0.2, 1)", pseudoElement: "::view-transition-new(root)" },
      );
    }).catch(() => {});
  };

  return (
    <div className="themes" ref={root}>
      <button type="button" className="btn btn-soft" aria-expanded={open} aria-haspopup="true" onClick={() => setOpen(!open)}>
        <span className="btn-emoji" aria-hidden>{current.emoji}</span><span>{current.name}</span>
      </button>
      {open && (
        <div className="themes-menu" role="radiogroup" aria-label="Theme">
          {themes.map((theme) => (
            <button key={theme.id} type="button" role="radio" aria-checked={theme.id === themeId} className="theme-card" data-theme={theme.id}
              onClick={(event) => {
                const box = event.currentTarget.getBoundingClientRect();
                choose(theme.id, box.left + box.width / 2, box.top + box.height / 2);
              }}>
              <span className="theme-emoji" aria-hidden>{theme.emoji}</span>
              <strong>{theme.name}</strong>
              <small>{theme.mood}</small>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
