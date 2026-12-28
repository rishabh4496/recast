import type { CSSProperties } from "react";
import { LAYOUT, LAYOUT_PRESETS, type LayoutSizes } from "../layout/sizes";
import { useStore } from "../store";
import { Button, Toggle } from "../ui/ui";

const same = (a: LayoutSizes, b: LayoutSizes) =>
  a.left === b.left && a.right === b.right && a.film === b.film && a.jobs === b.jobs &&
  a.leftOpen === b.leftOpen && a.rightOpen === b.rightOpen && a.timelineOpen === b.timelineOpen;

export function LayoutSection() {
  const layout = useStore((s) => s.layout), setLayout = useStore((s) => s.setLayout);
  const normal = same(layout, LAYOUT);
  return (
    <section className="set-section" aria-labelledby="set-h-layout">
      <header className="set-section-head">
        <h2 id="set-h-layout"><span aria-hidden>📐</span> Layout</h2>
        <p>Arrange the panels around the preview on the studio page.</p>
      </header>
      <div className="set-block">
        <h3 className="set-h3">Arrangements</h3>
        <p className="set-hint">Pick a starting point. The small pictures show where each panel sits.</p>
        <div className="set-layouts">
          {LAYOUT_PRESETS.map((preset) => {
            const active = same(layout, preset.sizes);
            return (
              <button key={preset.id} type="button" className="set-layout" aria-pressed={active} onClick={() => setLayout(preset.sizes)}>
                <Mini sizes={preset.sizes} />
                <span className="set-layout-text">
                  <strong><span aria-hidden>{preset.emoji}</span> {preset.name}</strong>
                  <small>{preset.hint}</small>
                  {active && <span className="set-tag"><span aria-hidden>✓</span> In use</span>}
                </span>
              </button>
            );
          })}
        </div>
      </div>
      <div className="set-block">
        <h3 className="set-h3">Panels</h3>
        <div className="set-card set-toggles">
          <Toggle emoji="🎭" label="Cast panel" checked={layout.leftOpen} onChange={(leftOpen) => setLayout({ leftOpen })}
            hint="The faces and media on the left of the studio." />
          <Toggle emoji="🎛️" label="Settings panel" checked={layout.rightOpen} onChange={(rightOpen) => setLayout({ rightOpen })}
            hint="The swap settings on the right of the studio." />
          <Toggle emoji="🎞️" label="Timeline" checked={layout.timelineOpen} onChange={(timelineOpen) => setLayout({ timelineOpen })}
            hint="The filmstrip and trim tools under the preview." />
        </div>
        <p className="set-hint">Drag the bars between panels to resize them. Double-click a bar, or press Enter on it, to go back to its normal size.</p>
      </div>
      <div className="set-actions">
        <Button emoji="↩️" disabled={normal} onClick={() => setLayout(LAYOUT)}>Back to normal</Button>
        {normal && <span className="set-hint">The studio is set up the normal way.</span>}
      </div>
    </section>
  );
}

/** A tiny picture of the studio: cast panel, preview, settings panel and timeline. */
function Mini({ sizes }: { sizes: LayoutSizes }) {
  const { left, right, film, leftOpen, rightOpen, timelineOpen } = sizes;
  const stageColumn = leftOpen ? 2 : 1;
  const columns = [leftOpen ? `${left}fr` : null, "460fr", rightOpen ? `${right}fr` : null].filter(Boolean).join(" ");
  const rows = ["250fr", timelineOpen ? `${Math.max(16, film * 1.6)}fr` : null].filter(Boolean).join(" ");
  return (
    <span className="set-mini" aria-hidden style={{ gridTemplateColumns: columns, gridTemplateRows: rows } as CSSProperties}>
      {leftOpen && <i className="set-mini-pane" style={{ gridColumn: 1, gridRow: 1 }} />}
      <i className="set-mini-stage" style={{ gridColumn: stageColumn, gridRow: 1 }}><b /></i>
      {rightOpen && <i className="set-mini-pane set-mini-right" style={{ gridColumn: stageColumn + 1, gridRow: 1 }} />}
      {timelineOpen && <i className="set-mini-time" style={{ gridColumn: "1 / -1", gridRow: 2 }} />}
    </span>
  );
}
