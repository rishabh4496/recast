import { effects } from "../effects/effects";
import { useStore } from "../store";
import { pickTheme } from "../theme/pick";
import { themes } from "../theme/themes";
import { Slider, Toggle } from "./ui";

/** All themes as cards that wear their own colours. */
export function ThemeCards() {
  const themeId = useStore((s) => s.themeId);
  return (
    <div className="cards" role="radiogroup" aria-label="Theme">
      {themes.map((theme) => (
        <button key={theme.id} type="button" role="radio" aria-checked={theme.id === themeId} className="card theme-card" data-theme={theme.id}
          onClick={(event) => pickTheme(theme.id, event.currentTarget)}>
          <span className="card-emoji" aria-hidden>{theme.emoji}</span><strong>{theme.name}</strong><small>{theme.mood}</small>
        </button>
      ))}
    </div>
  );
}

/** All 3D scenes, with their speed and strength. */
export function EffectCards() {
  const prefs = useStore((s) => s.prefs), setPrefs = useStore((s) => s.setPrefs);
  const calm = useStore((s) => s.calm), setCalm = useStore((s) => s.setCalm);
  const times = (value: number) => `${value.toFixed(2).replace(/\.?0+$/, "")}×`;
  return (
    <>
      <div className="cards" role="radiogroup" aria-label="Animation">
        {effects.map((effect) => (
          <button key={effect.id} type="button" role="radio" aria-checked={effect.id === prefs.effect} className="card"
            onClick={() => setPrefs({ effect: effect.id })}>
            <span className="card-emoji" aria-hidden>{effect.emoji}</span><strong>{effect.name}</strong><small>{effect.mood}</small>
          </button>
        ))}
      </div>
      <div className="cards-more">
        <Slider emoji="🐇" label="Speed" value={prefs.effectSpeed} min={0.25} max={2} step={0.05} format={times} disabled={calm} onChange={(effectSpeed) => setPrefs({ effectSpeed })} />
        <Slider emoji="💡" label="Strength" value={prefs.effectStrength} min={0.25} max={2} step={0.05} format={times} disabled={calm} onChange={(effectStrength) => setPrefs({ effectStrength })} />
        <Toggle emoji="🧘" label="Lite mode: turn animations off" checked={calm} onChange={setCalm} />
      </div>
    </>
  );
}
