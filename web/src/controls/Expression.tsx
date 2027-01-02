import { useRef, type KeyboardEvent } from "react";
import type { SwapOptions } from "../api/types";
import { useStore } from "../store";
import { Slider } from "../ui/ui";

const COLUMNS = 5;

export function expressionArrowIndex(index: number, key: string, length: number, columns: number): number {
  if (length <= 0 || columns <= 0) return -1;
  const current = Math.min(length - 1, Math.max(0, index));
  const row = Math.floor(current / columns), column = current % columns;
  const rows = Math.ceil(length / columns);
  if (key === "ArrowLeft") {
    const start = row * columns;
    return current === start ? Math.min(start + columns, length) - 1 : current - 1;
  }
  if (key === "ArrowRight") {
    const end = Math.min((row + 1) * columns, length) - 1;
    return current === end ? row * columns : current + 1;
  }
  if (key === "ArrowUp" || key === "ArrowDown") {
    const nextRow = (row + (key === "ArrowDown" ? 1 : rows - 1)) % rows;
    return Math.min(nextRow * columns + column, Math.min((nextRow + 1) * columns, length) - 1);
  }
  return current;
}

type Choice = { id: SwapOptions["expression"]; emoji: string; label: string };

const CHOICES: Choice[] = [
  { id: "none", emoji: "😐", label: "None" },
  { id: "Happy", emoji: "😄", label: "Happy" },
  { id: "Sad", emoji: "😢", label: "Sad" },
  { id: "Angry", emoji: "😠", label: "Angry" },
  { id: "Surprised", emoji: "😲", label: "Surprised" },
  { id: "Fear", emoji: "😨", label: "Fear" },
  { id: "Disgusted", emoji: "🤢", label: "Disgusted" },
  { id: "Pain", emoji: "😣", label: "Pain" },
  { id: "Terror", emoji: "😱", label: "Terror" },
  { id: "Ecstasy", emoji: "🤩", label: "Ecstasy" },
];

export function Expression({ options }: { options: SwapOptions }) {
  const setOption = useStore((s) => s.setOption);
  const setOptions = useStore((s) => s.setOptions);
  const gridRef = useRef<HTMLDivElement>(null);
  const buttons = useRef<(HTMLButtonElement | null)[]>([]);

  const choose = (id: SwapOptions["expression"]) => {
    if (id === "none") {
      setOptions({ expression: "none", expression_strength: 0 });
    } else {
      setOptions({
        expression: id,
        expression_strength: options.expression_strength === 0 ? 0.6 : options.expression_strength,
      });
    }
  };

  const selectedIndex = Math.max(0, CHOICES.findIndex((choice) => choice.id === options.expression));
  const onKeyDown = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    let next: number;
    switch (event.key) {
      case "ArrowLeft":
      case "ArrowRight":
      case "ArrowUp":
      case "ArrowDown": {
        const template = gridRef.current && typeof getComputedStyle === "function"
          ? getComputedStyle(gridRef.current).gridTemplateColumns.trim()
          : "";
        const measured = template ? template.split(/\s+/).length : 0;
        next = expressionArrowIndex(index, event.key, CHOICES.length, measured > 0 ? measured : COLUMNS);
        break;
      }
      case "Home":
        next = 0;
        break;
      case "End":
        next = CHOICES.length - 1;
        break;
      default:
        return;
    }
    event.preventDefault();
    choose(CHOICES[next].id);
    buttons.current[next]?.focus();
  };

  return (
    <div className="ctl-expression">
      <div ref={gridRef} className="ctl-expr-grid" role="radiogroup" aria-label="Expression">
        {CHOICES.map((choice, index) => {
          const on = choice.id === options.expression;
          return (
            <button
              key={choice.id}
              ref={(element) => {
                buttons.current[index] = element;
              }}
              type="button"
              role="radio"
              aria-checked={on}
              tabIndex={index === selectedIndex ? 0 : -1}
              className={`ctl-expr${on ? " ctl-expr-on" : ""}`}
              onClick={() => choose(choice.id)}
              onKeyDown={(event) => onKeyDown(event, index)}
            >
              <span className="ctl-expr-emoji" aria-hidden>{choice.emoji}</span>
              <span className="ctl-expr-label">{choice.label}</span>
            </button>
          );
        })}
      </div>
      <div className="ctl-expr-strength">
        <Slider
          label="Strength"
          value={options.expression_strength}
          min={0}
          max={1}
          step={0.01}
          format={(value) => Math.round(value * 100) + "%"}
          onChange={(value) => setOption("expression_strength", value)}
          disabled={options.expression === "none"}
          hint="How strongly the expression is applied."
        />
        {options.expression === "none" && <p className="ctl-hint">Pick a face above to turn the strength up.</p>}
      </div>
    </div>
  );
}
