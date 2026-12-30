import { AnimatePresence, motion } from "motion/react";
import { useMemo, useRef, useState, type CSSProperties, type KeyboardEvent } from "react";
import type { Catalogue, SwapOptions } from "../api/types";
import { useStore } from "../store";
import { Panel, Segmented } from "../ui/ui";
import { QUICK_LOOKS } from "./modelInfo";
import { EnhanceSection, ExpressionSection, FaceSection, MaskSection, OutputSection } from "./sections";
import "./controls.css";

const TABS = [
  { id: "face", emoji: "🧠", label: "Face" },
  { id: "enhance", emoji: "✨", label: "Enhance" },
  { id: "mask", emoji: "🎭", label: "Mask" },
  { id: "expression", emoji: "😊", label: "Mood" },
  { id: "output", emoji: "📦", label: "Output" },
] as const;

type TabId = (typeof TABS)[number]["id"];

export function Controls() {
  const options = useStore((s) => s.options);
  const catalogue = useStore((s) => s.catalogue);
  if (!options || !catalogue) return <Skeleton />;
  return <Settings options={options} catalogue={catalogue} />;
}

function Settings({ options, catalogue }: { options: SwapOptions; catalogue: Catalogue }) {
  const [tab, setTab] = useState<TabId>("face");
  const [direction, setDirection] = useState<1 | -1>(1);
  const tabButtons = useRef<(HTMLButtonElement | null)[]>([]);
  const setOptions = useStore((s) => s.setOptions);
  const resetOptions = useStore((s) => s.resetOptions);
  const presets = useStore((s) => s.presets);
  const index = TABS.findIndex((item) => item.id === tab);
  const quick = QUICK_LOOKS.find((preset) => preset.matches(options));
  const isDefault = useMemo(
    () => (Object.keys(catalogue.defaults) as (keyof SwapOptions)[]).every((key) => options[key] === catalogue.defaults[key]),
    [options, catalogue.defaults],
  );

  const select = (next: TabId) => {
    const nextIndex = TABS.findIndex((item) => item.id === next);
    if (nextIndex === index) return;
    setDirection(nextIndex > index ? 1 : -1);
    setTab(next);
  };
  const onTabKey = (event: KeyboardEvent<HTMLButtonElement>, current: number) => {
    let next = -1;
    if (event.key === "ArrowRight") next = (current + 1) % TABS.length;
    else if (event.key === "ArrowLeft") next = (current - 1 + TABS.length) % TABS.length;
    else if (event.key === "Home") next = 0;
    else if (event.key === "End") next = TABS.length - 1;
    if (next < 0) return;
    event.preventDefault();
    select(TABS[next].id);
    tabButtons.current[next]?.focus();
  };

  return (
    <Panel className="ctl-panel">
      <header className="ctl-head">
        <div className="ctl-head-top">
          <h2 className="ctl-title">Models &amp; settings</h2>
          <button type="button" className="ctl-reset" disabled={isDefault} title="Reset all settings to their defaults"
            onClick={() => resetOptions()}>
            <span aria-hidden>↺</span> Reset
          </button>
        </div>

        <Scope />

        <div className="ctl-quick" role="group" aria-label="Quick look">
          <span className="ctl-quick-label" aria-hidden>Quick look</span>
          {QUICK_LOOKS.map((preset) => (
            <button key={preset.id} type="button" className="ctl-quick-btn" aria-pressed={quick?.id === preset.id}
              onClick={() => setOptions(preset.patch)}>
              <span aria-hidden>{preset.emoji}</span> {preset.label}
            </button>
          ))}
          {presets.length > 0 && (
            <select className="ctl-presets" aria-label="Use one of your presets" value=""
              onChange={(event) => setOptions(presets.find((preset) => preset.id === event.target.value)?.options ?? {})}>
              <option value="" disabled>📚 My presets</option>
              {presets.map((preset) => <option key={preset.id} value={preset.id}>{preset.emoji} {preset.name}</option>)}
            </select>
          )}
        </div>
        {quick && <p className="ctl-quick-description">{quick.description}</p>}

        <div className="ctl-tabs" role="tablist" aria-label="Settings sections" style={{ "--ctl-tab": index } as CSSProperties}>
          <span className="ctl-tab-ind" aria-hidden />
          {TABS.map((item, i) => (
            <button
              key={item.id}
              ref={(node) => { tabButtons.current[i] = node; }}
              id={`ctl-tab-${item.id}`}
              type="button"
              role="tab"
              aria-selected={item.id === tab}
              aria-controls={`ctl-panel-${item.id}`}
              tabIndex={item.id === tab ? 0 : -1}
              className="ctl-tab"
              onClick={() => select(item.id)}
              onKeyDown={(event) => onTabKey(event, i)}
            >
              <span className="ctl-tab-emoji" aria-hidden>{item.emoji}</span>
              <span className="ctl-tab-label">{item.label}</span>
            </button>
          ))}
        </div>
      </header>

      <div className="ctl-stage">
        <AnimatePresence initial={false} mode="wait" custom={direction}>
          <motion.div
            key={tab}
            id={`ctl-panel-${tab}`}
            role="tabpanel"
            aria-labelledby={`ctl-tab-${tab}`}
            className="ctl-body"
            custom={direction}
            initial={{ opacity: 0, rotateY: direction * 42, x: direction * 16 }}
            animate={{ opacity: 1, rotateY: 0, x: 0 }}
            exit={{ opacity: 0, rotateY: direction * -38, x: direction * -12 }}
            transition={{ duration: 0.19, ease: [0.2, 0.9, 0.25, 1] }}
            style={{ transformPerspective: 900 }}
          >
            {tab === "face" && <FaceSection options={options} catalogue={catalogue} />}
            {tab === "enhance" && <EnhanceSection options={options} catalogue={catalogue} />}
            {tab === "mask" && <MaskSection options={options} catalogue={catalogue} />}
            {tab === "expression" && <ExpressionSection options={options} catalogue={catalogue} />}
            {tab === "output" && <OutputSection options={options} catalogue={catalogue} />}
          </motion.div>
        </AnimatePresence>
      </div>
    </Panel>
  );
}

/** Whether these settings are for all clips or only for the one on the stage. */
function Scope() {
  const targetId = useStore((s) => s.targetId), several = useStore((s) => s.targets.length > 1);
  const own = useStore((s) => s.targetId !== null && s.targetId in s.setups), setOwnSetup = useStore((s) => s.setOwnSetup);
  if (!targetId || (!several && !own)) return null;
  return (
    <Segmented label="These settings are for" value={own ? "own" : "shared"} onChange={(value) => setOwnSetup(targetId, value === "own")} options={[
      { value: "shared", emoji: "🔗", label: "All clips", hint: "Every clip without settings of its own" },
      { value: "own", emoji: "🎬", label: "Only this clip", hint: "Give the clip on the stage its own settings" },
    ]} />
  );
}

function Skeleton() {
  return (
    <Panel className="ctl-panel ctl-loading">
      <div className="ctl-head" aria-hidden="true">
        <div className="ctl-head-top">
          <span className="ctl-skel ctl-skel-title" />
          <span className="ctl-skel ctl-skel-reset" />
        </div>
        <div className="ctl-skel-chips">
          <span className="ctl-skel ctl-skel-chip" />
          <span className="ctl-skel ctl-skel-chip" />
          <span className="ctl-skel ctl-skel-chip" />
        </div>
        <div className="ctl-skel-tabs">
          {TABS.map((item) => <span key={item.id} className="ctl-skel ctl-skel-tab" />)}
        </div>
      </div>
      <div className="ctl-skel-body" aria-hidden="true">
        <span className="ctl-skel ctl-skel-line ctl-skel-w40" />
        <span className="ctl-skel ctl-skel-card" />
        <span className="ctl-skel ctl-skel-line ctl-skel-w70" />
        <span className="ctl-skel ctl-skel-row" />
        <span className="ctl-skel ctl-skel-line ctl-skel-w55" />
        <span className="ctl-skel ctl-skel-row" />
      </div>
      <p className="ctl-sr" role="status">Loading settings…</p>
    </Panel>
  );
}
