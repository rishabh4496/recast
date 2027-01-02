import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { useStore } from "../store";
import { Panel } from "../ui/ui";
import { AboutSection } from "./AboutSection";
import { BackupSection } from "./BackupSection";
import { ConverterSection } from "./ConverterSection";
import { EngineSection } from "./EngineSection";
import { FilesSection } from "./FilesSection";
import { KeysSection } from "./KeysSection";
import { LayoutSection } from "./LayoutSection";
import { LookSection } from "./LookSection";
import { ModelsSection } from "./ModelsSection";
import { NotifySection } from "./NotifySection";
import { PhoneSection } from "./PhoneSection";
import { PresetsSection } from "./PresetsSection";
import "./settings.css";

const SECTIONS = [
  { id: "look", emoji: "🎨", label: "Look", Section: LookSection },
  { id: "layout", emoji: "📐", label: "Layout", Section: LayoutSection },
  { id: "notify", emoji: "🔔", label: "When a swap is done", Section: NotifySection },
  { id: "engine", emoji: "⚡", label: "Engine", Section: EngineSection },
  { id: "converter", emoji: "🗜️", label: "Converter", Section: ConverterSection },
  { id: "files", emoji: "📁", label: "Files", Section: FilesSection },
  { id: "backup", emoji: "💾", label: "Backup", Section: BackupSection },
  { id: "phone", emoji: "📱", label: "Phone", Section: PhoneSection },
  { id: "presets", emoji: "🎛️", label: "Presets", Section: PresetsSection },
  { id: "models", emoji: "🧠", label: "Models", Section: ModelsSection },
  { id: "keys", emoji: "⌨️", label: "Keyboard", Section: KeysSection },
  { id: "about", emoji: "ℹ️", label: "About", Section: AboutSection },
] as const;

export function Settings() {
  const active = useStore((s) => s.settingsSection);
  const setActive = useStore((s) => s.setSettingsSection);
  const tabs = useRef<(HTMLButtonElement | null)[]>([]);
  const navRef = useRef<HTMLElement>(null);
  const [horizontal, setHorizontal] = useState(false);
  useEffect(() => {
    const nav = navRef.current;
    if (!nav) return;
    const update = () => setHorizontal(getComputedStyle(nav).flexDirection === "row");
    update();
    const observer = typeof ResizeObserver === "function" ? new ResizeObserver(update) : null;
    observer?.observe(nav);
    window.addEventListener("resize", update);
    return () => { observer?.disconnect(); window.removeEventListener("resize", update); };
  }, []);
  const index = Math.max(0, SECTIONS.findIndex((item) => item.id === active));
  const { Section } = SECTIONS[index];

  const onNavKey = (event: KeyboardEvent<HTMLButtonElement>, at: number) => {
    const step = event.key === "ArrowDown" || event.key === "ArrowRight" ? 1 : event.key === "ArrowUp" || event.key === "ArrowLeft" ? -1 : 0;
    const jump = event.key === "Home" ? 0 : event.key === "End" ? SECTIONS.length - 1 : -1;
    if (!step && jump < 0) return;
    event.preventDefault();
    const next = jump >= 0 ? jump : (at + step + SECTIONS.length) % SECTIONS.length;
    setActive(SECTIONS[next].id);
    tabs.current[next]?.focus();
  };

  return (
    <Panel className="set-shell">
      <header className="set-head">
        <h1 className="set-title"><span aria-hidden>⚙️</span> Settings</h1>
        <p className="set-sub">Choose how Recast looks, sounds and works. Everything here is kept on this computer.</p>
      </header>
      <div className="set-body">
        <nav ref={navRef} className="set-nav" role="tablist" aria-label="Settings sections" aria-orientation={horizontal ? "horizontal" : "vertical"}>
          {SECTIONS.map((item, at) => {
            const selected = item.id === active;
            return (
              <button key={item.id} ref={(node) => { tabs.current[at] = node; }} type="button" role="tab" id={`set-tab-${item.id}`}
                className="set-tab" aria-selected={selected} aria-controls={selected ? `set-panel-${item.id}` : undefined}
                tabIndex={selected ? 0 : -1} onClick={() => setActive(item.id)} onKeyDown={(event) => onNavKey(event, at)}>
                <span className="set-tab-emoji" aria-hidden>{item.emoji}</span>
                <span className="set-tab-label">{item.label}</span>
              </button>
            );
          })}
        </nav>
        <div key={active} className="set-main" role="tabpanel" id={`set-panel-${active}`} aria-labelledby={`set-tab-${active}`} tabIndex={-1}>
          <Section />
        </div>
      </div>
    </Panel>
  );
}
