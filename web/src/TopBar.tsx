import { useEffect, useState } from "react";
import { api } from "./api/client";
import type { Commit } from "./api/types";
import { effects } from "./effects/effects";
import { LAYOUT_PRESETS } from "./layout/sizes";
import { useStore, type Page } from "./store";
import { themes } from "./theme/themes";
import { EffectCards, ThemeCards } from "./ui/Cards";
import { Icon, type IconName } from "./ui/Icons";
import { Menu } from "./ui/Menu";
import { Toggle } from "./ui/ui";
import { ProjectMenu } from "./projects/ProjectMenu";
import { commitTime } from "./settings/format";
import { effectiveInstallMode } from "./updates/helpers";

const PAGES: { id: Page; icon: IconName; label: string }[] = [
  { id: "studio", icon: "studio", label: "Studio" },
  { id: "editor", icon: "editor", label: "Editor" },
  { id: "batch", icon: "batch", label: "Batch" },
  { id: "convert", icon: "convert", label: "Convert" },
  { id: "facesets", icon: "facesets", label: "Face sets" },
  { id: "terminal", icon: "terminal", label: "Terminal" },
  { id: "audit", icon: "audit", label: "Audit" },
  { id: "settings", icon: "settings", label: "Settings" },
];

export function TopBar() {
  const themeId = useStore((s) => s.themeId), effectId = useStore((s) => s.prefs.effect);
  const theme = themes.find((item) => item.id === themeId)!, effect = effects.find((item) => item.id === effectId)!;
  return (
    <header className="topbar">
      <h1 className="brand"><span aria-hidden>🎭</span> <span className="brand-name">Recast</span></h1>
      <Build />
      <Pages />
      <ProjectMenu />
      <EngineStatus />
      <GpuMeter />
      <LayoutMenu />
      <LiteToggle />
      <Menu icon="effect" group="Animation" label={effect.name} hint="Choose the animation" wide>{() => <EffectCards />}</Menu>
      <Menu icon="theme" group="Theme" label={theme.name} hint="Choose the theme" wide>{() => <ThemeCards />}</Menu>
    </header>
  );
}

function LiteToggle() {
  const calm = useStore((s) => s.calm), setCalm = useStore((s) => s.setCalm);
  return (
    <button
      type="button"
      className={`btn ${calm ? "btn-solid" : "btn-soft"} lite-toggle`}
      aria-pressed={calm}
      title={calm ? "Lite mode is on: animations and the 3D background are off. Click to turn them back on." : "Lite mode: turn animations and the 3D background off"}
      onClick={() => setCalm(!calm)}
    >
      <Icon name="lite" />
      <span>Lite mode</span>
    </button>
  );
}

/** Which commit the running server is on, so it is clear whether an update has arrived. */
function Build() {
  const connected = useStore((s) => s.connected);
  const loadUpdates = useStore((s) => s.loadUpdates);
  const [commit, setCommit] = useState<Commit | null>(null);
  useEffect(() => {
    if (!connected) return;   // asked again after a restart, which is when the commit changes
    api.about().then((about) => setCommit(about.commit), () => setCommit(null));
  }, [connected]);
  useEffect(() => {
    if (!connected) return;
    let active = true, timer: number | null = null, checked = 0;
    // GitHub cannot tell the app about a release, so the app asks: every five minutes, and on coming back to
    // the window. Its limit without an account is 60 questions an hour, hence never twice within a minute.
    const recheck = async () => {
      const current = useStore.getState().updateStatus;
      if (!active || document.hidden || !current || effectiveInstallMode(current) === "pinokio" || Date.now() - checked < 60_000) return;
      checked = Date.now();
      await loadUpdates(true, true);
    };
    const back = () => { void recheck(); };
    const start = async () => {
      const status = await loadUpdates(false, true);
      if (!active || !status) return;
      if (effectiveInstallMode(status) === "pinokio") return;
      checked = Date.now();
      await loadUpdates(true, true);
      if (!active) return;
      timer = window.setInterval(back, 5 * 60 * 1000);
      window.addEventListener("focus", back);
      document.addEventListener("visibilitychange", back);
    };
    void start();
    return () => {
      active = false;
      if (timer !== null) window.clearInterval(timer);
      window.removeEventListener?.("focus", back);
      document.removeEventListener?.("visibilitychange", back);
    };
  }, [connected, loadUpdates]);
  if (!commit) return null;
  return (
    <p className="build" title={`${commit.title}\n${commit.hash} · ${commitTime(commit.date)}`}>
      <span>{commit.title}</span>
      <small className="mono">{commit.hash} · {commitTime(commit.date)}</small>
    </p>
  );
}

function Pages() {
  const page = useStore((s) => s.page), setPage = useStore((s) => s.setPage);
  const busy = useStore((s) => s.queue.order.length + (s.jobs.some((job) => job.state === "running") ? 1 : 0));
  const editing = useStore((s) => s.edits.filter((edit) => edit.state === "running" || edit.state === "queued").length);
  const converting = useStore((s) => s.converts.filter((job) => job.state === "running" || job.state === "queued").length);
  return (
    <nav className="pages" aria-label="Pages">
      {PAGES.map((item) => (
        <button key={item.id} type="button" aria-current={item.id === page ? "page" : undefined} onClick={() => setPage(item.id)}>
          <Icon name={item.icon} size={18} /><span>{item.label}</span>
          {item.id === "batch" && busy > 0 && <b aria-label={`${busy} in the queue`}>{busy}</b>}
          {item.id === "editor" && editing > 0 && <b aria-label={`${editing} being made`}>{editing}</b>}
          {item.id === "convert" && converting > 0 && <b aria-label={`${converting} conversions active`}>{converting}</b>}
        </button>
      ))}
    </nav>
  );
}

function LayoutMenu() {
  const layout = useStore((s) => s.layout), setLayout = useStore((s) => s.setLayout);
  return (
    <Menu icon="layout" group="Layout" label="Layout" hint="Arrange the panels">
      {(close) => (
        <>
          <div className="cards cards-2" role="group" aria-label="Arrangements">
            {LAYOUT_PRESETS.map((preset) => (
              <button key={preset.id} type="button" className="card" onClick={() => { setLayout(preset.sizes); close(); }}>
                <span className="card-emoji" aria-hidden>{preset.emoji}</span><strong>{preset.name}</strong><small>{preset.hint}</small>
              </button>
            ))}
          </div>
          <div className="cards-more">
            <Toggle emoji="🎭" label="Cast panel" checked={layout.leftOpen} onChange={(leftOpen) => setLayout({ leftOpen })} />
            <Toggle emoji="🎛️" label="Settings panel" checked={layout.rightOpen} onChange={(rightOpen) => setLayout({ rightOpen })} />
            <Toggle emoji="🎞️" label="Timeline" checked={layout.timelineOpen} onChange={(timelineOpen) => setLayout({ timelineOpen })} />
            <p className="menu-note">Drag the bars between the panels to resize them. Double-click a bar for its normal size.</p>
          </div>
        </>
      )}
    </Menu>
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
      <i aria-hidden /><span>{text}</span>
    </p>
  );
}

function GpuMeter() {
  const gpu = useStore((s) => s.gpu);
  if (!gpu) return null;
  const share = gpu.memory_total > 0 ? Math.min(1, Math.max(0, gpu.memory_used / gpu.memory_total)) : 0;
  const gb = (bytes: number) => (bytes / 2 ** 30).toFixed(1);
  return (
    <div className="gpu" title={`${gpu.name}: graphics memory in use`}>
      <span aria-hidden>⚡</span>
      <span className="gpu-name">{gpu.name.replace(/NVIDIA |GeForce /g, "")}</span>
      <meter min={0} max={1} high={0.9} value={share} aria-label="Graphics memory" />
      <span className="mono">{gb(gpu.memory_used)} / {gb(gpu.memory_total)} GB</span>
    </div>
  );
}
