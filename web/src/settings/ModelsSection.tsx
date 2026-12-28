import { useMemo } from "react";
import { badgeText, modelCards } from "../controls/modelInfo";
import { useStore } from "../store";

const GROUPS = [
  { kind: "swappers", title: "Face swappers", emoji: "🪪", hint: "Puts the new face onto the person." },
  { kind: "enhancers", title: "Enhancers", emoji: "✨", hint: "Sharpens and repairs the swapped face." },
  { kind: "masks", title: "Masks", emoji: "🎭", hint: "Decides what is kept untouched: hair, hands, glasses." },
] as const;

export function ModelsSection() {
  const catalogue = useStore((s) => s.catalogue);
  const groups = useMemo(() => catalogue ? GROUPS.map((group) => ({ ...group, cards: modelCards(group.kind, catalogue[group.kind]) })) : null, [catalogue]);
  const total = groups ? groups.reduce((sum, group) => sum + group.cards.length, 0) : 0;
  const ready = groups ? groups.reduce((sum, group) => sum + group.cards.filter((card) => card.installed).length, 0) : 0;
  return (
    <section className="set-section" aria-labelledby="set-h-models">
      <header className="set-section-head">
        <h2 id="set-h-models"><span aria-hidden>🧠</span> Models</h2>
        <p>The models Recast can use. A model is fetched once, the first time you use it, and then kept on this computer.</p>
      </header>
      {groups ? (
        <>
          <p className="set-note" role="status"><span aria-hidden>💾</span> {ready} of {total} models are already on this computer. Downloads need the internet once; after that they work without it.</p>
          {groups.map((group) => (
            <div key={group.kind} className="set-block">
              <h3 className="set-h3"><span aria-hidden>{group.emoji}</span> {group.title} <span className="set-count">{group.cards.length}</span></h3>
              <p className="set-hint">{group.hint}</p>
              <ul className="set-models">
                {group.cards.map((card) => (
                  <li key={card.id} className="set-model">
                    <span className="set-model-emoji" aria-hidden>{card.emoji}</span>
                    <div className="set-model-text">
                      <strong>{card.name}</strong>
                      <small>{card.line}</small>
                    </div>
                    <span className={card.installed ? "set-badge set-badge-ready" : "set-badge set-badge-dl"}>
                      <span aria-hidden>{card.installed ? "✅" : "⬇️"}</span> {badgeText(card)}
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </>
      ) : (
        <div className="set-card set-empty" role="status">
          <p>Waiting for the engine to send the list of models. This page fills in as soon as the engine answers.</p>
        </div>
      )}
    </section>
  );
}
