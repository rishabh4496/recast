import { useEffect, useId, useState, type CSSProperties } from "react";
import { useStore } from "../store";
import { EffectCards, ThemeCards } from "../ui/Cards";
import { Button, Toggle } from "../ui/ui";

const MIN = 0.85;
const MAX = 1.3;
const NORMAL = 1;
const percent = (value: number) => `${Math.round(value * 100)}%`;

export function LookSection() {
  const labels = useStore((s) => s.prefs.labels), setPrefs = useStore((s) => s.setPrefs);
  return (
    <section className="set-section" aria-labelledby="set-h-look">
      <header className="set-section-head">
        <h2 id="set-h-look"><span aria-hidden>🎨</span> Look</h2>
        <p>Pick a theme and the animation behind the studio, and set how big the words are.</p>
      </header>
      <div className="set-block">
        <h3 className="set-h3">Theme</h3>
        <p className="set-hint">Each theme has its own colours, corners, blur and heading font. The card you pick wears them at once.</p>
        <ThemeCards />
      </div>
      <div className="set-block">
        <h3 className="set-h3">Animation</h3>
        <p className="set-hint">The living scene behind the glass. Turned off while Lite mode is on.</p>
        <EffectCards />
      </div>
      <div className="set-block">
        <h3 className="set-h3">Words and size</h3>
        <div className="set-grid-2">
          <TextSize />
          <div className="set-card set-stack">
            <Toggle emoji="🏷️" label="Words under emojis" checked={labels} onChange={(on) => setPrefs({ labels: on })}
              hint="Small buttons, like play and zoom, show a word under the emoji. Turn it off to keep just the emojis." />
          </div>
        </div>
      </div>
    </section>
  );
}

/** The page is zoomed by this value, so the slider keeps its own value and applies it when released. */
function TextSize() {
  const id = useId();
  const size = useStore((s) => s.prefs.textSize), setPrefs = useStore((s) => s.setPrefs);
  const [draft, setDraft] = useState(size);
  useEffect(() => { setDraft(size); }, [size]);
  const apply = (value: number) => {
    if (value !== useStore.getState().prefs.textSize) setPrefs({ textSize: value });
  };
  const commit = () => apply(draft);
  const changed = draft !== size;
  return (
    <div className="set-card set-stack">
      <div className="field" onPointerUp={commit} onPointerCancel={commit} onKeyUp={commit} onBlur={commit}>
        <label htmlFor={id}><span aria-hidden>🔠</span> Text size</label>
        <output htmlFor={id}>{percent(draft)}</output>
        <input id={id} type="range" min={MIN} max={MAX} step={0.05} value={draft} aria-valuetext={percent(draft)}
          aria-describedby={`${id}-hint`} style={{ "--fill": `${((draft - MIN) / (MAX - MIN)) * 100}%` } as CSSProperties}
          onChange={(event) => setDraft(Number(event.target.value))} />
      </div>
      <p id={`${id}-hint`} className="set-hint" role="status">
        {changed ? `Let go to apply ${percent(draft)} to the whole page.` : "The whole page grows or shrinks as one piece. It changes when you let go, so the slider stays under your pointer."}
      </p>
      <Button look="ghost" emoji="↩️" disabled={draft === NORMAL && size === NORMAL}
        onClick={() => { setDraft(NORMAL); apply(NORMAL); }}>Back to 100%</Button>
    </div>
  );
}
