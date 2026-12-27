import { useRef, type KeyboardEvent } from "react";
import type { ModelInfo } from "../api/types";
import { badgeText, modelCards } from "./modelInfo";

type ModelDeckProps = {
  label: string;
  kind: "enhancers" | "masks" | "swappers";
  models: ModelInfo[];
  value: string;
  onChange?: (id: string) => void;
  /** "deck" fans the cards in a 3D grid; "rows" stacks full-width cards. */
  layout?: "deck" | "rows";
};

/** Model cards as a radio group: every model stays visible, with arrow-key support. */
export function ModelDeck({ label, kind, models, value, onChange, layout = "deck" }: ModelDeckProps) {
  const cards = modelCards(kind, models);
  const buttons = useRef<(HTMLButtonElement | null)[]>([]);

  if (!cards.length) return <p className="ctl-empty">No models were offered by Recast.</p>;

  // The swapper is the only model of its kind, so it is shown as a fixed, chosen card.
  if (!onChange) {
    return (
      <div className={`ctl-deck ctl-deck-${layout}`}>
        {cards.map((card) => (
          <div key={card.id} className="ctl-card ctl-card-on ctl-card-fixed">
            <CardFace card={card} />
          </div>
        ))}
      </div>
    );
  }

  const selectedIndex = cards.findIndex((card) => card.id === value);
  const pick = (index: number) => {
    const next = (index + cards.length) % cards.length;
    onChange(cards[next].id);
    buttons.current[next]?.focus();
  };
  const onKeyDown = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    if (event.key === "ArrowRight" || event.key === "ArrowDown") pick(index + 1);
    else if (event.key === "ArrowLeft" || event.key === "ArrowUp") pick(index - 1);
    else if (event.key === "Home") pick(0);
    else if (event.key === "End") pick(cards.length - 1);
    else return;
    event.preventDefault();
  };

  return (
    <div className={`ctl-deck ctl-deck-${layout}`} role="radiogroup" aria-label={label}>
      {cards.map((card, index) => {
        const checked = card.id === value;
        return (
          <button
            key={card.id}
            ref={(node) => { buttons.current[index] = node; }}
            type="button"
            role="radio"
            aria-checked={checked}
            tabIndex={checked || (selectedIndex < 0 && index === 0) ? 0 : -1}
            className="ctl-card"
            onClick={() => onChange(card.id)}
            onKeyDown={(event) => onKeyDown(event, index)}
          >
            <CardFace card={card} />
          </button>
        );
      })}
    </div>
  );
}

function CardFace({ card }: { card: ReturnType<typeof modelCards>[number] }) {
  return (
    <>
      <span className="ctl-card-top">
        <span className="ctl-card-emoji" aria-hidden>{card.emoji}</span>
        <span className="ctl-card-name">{card.name}</span>
      </span>
      <span className="ctl-card-line">{card.line}</span>
      <span className={`ctl-badge ${card.installed ? "ctl-badge-ready" : "ctl-badge-dl"}`}>
        {badgeText(card)}
      </span>
    </>
  );
}
