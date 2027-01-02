// Shared controls. Use these everywhere so all panels feel like one product.
import { useId, useRef, type ButtonHTMLAttributes, type CSSProperties, type KeyboardEvent, type ReactNode } from "react";
import "./ui.css";

export function Panel({ title, emoji, actions, children, className = "" }: {
  title?: string; emoji?: string; actions?: ReactNode; children: ReactNode; className?: string;
}) {
  return (
    <section className={`panel ${className}`}>
      {title && (
        <header className="panel-head">
          <h2>{emoji && <span aria-hidden>{emoji}</span>} {title}</h2>
          {actions}
        </header>
      )}
      {children}
    </section>
  );
}

export function Button({ look = "soft", emoji, children, className = "", ...rest }: ButtonHTMLAttributes<HTMLButtonElement> & {
  look?: "soft" | "solid" | "ghost"; emoji?: string;
}) {
  return (
    <button type="button" className={`btn btn-${look} ${className}`} {...rest}>
      {emoji && <span className="btn-emoji" aria-hidden>{emoji}</span>}
      {children && <span>{children}</span>}
    </button>
  );
}

/** A small button: an emoji with a word under it. `label` is the full description for tooltip and screen reader. */
export function IconButton({ emoji, text, label, pressed, className = "", ...rest }: ButtonHTMLAttributes<HTMLButtonElement> & {
  emoji: string; text: string; label: string; pressed?: boolean;
}) {
  return (
    <button type="button" className={`icon-btn ${className}`} title={label} aria-label={label} aria-pressed={pressed} {...rest}>
      <span aria-hidden>{emoji}</span><small className="word" aria-hidden>{text}</small>
    </button>
  );
}

export function Slider({ label, emoji, value, min = 0, max = 1, step = 0.01, format, onChange, hint, disabled }: {
  label: string; emoji?: string; value: number; min?: number; max?: number; step?: number;
  format?: (value: number) => string; onChange: (value: number) => void; hint?: string; disabled?: boolean;
}) {
  const id = useId();
  const text = format ? format(value) : String(Math.round(value * 100) / 100);
  const ratio = max > min ? Math.min(1, Math.max(0, (value - min) / (max - min))) : 0;
  return (
    <div className="field" title={hint}>
      <label htmlFor={id}>{emoji && <span aria-hidden>{emoji} </span>}{label}</label>
      <output htmlFor={id}>{text}</output>
      <input id={id} type="range" min={min} max={max} step={step} value={value} disabled={disabled} aria-valuetext={text}
        style={{ "--fill": `${ratio * 100}%` } as CSSProperties}
        onChange={(event) => onChange(Number(event.target.value))} />
    </div>
  );
}

export function Toggle({ label, emoji, checked, onChange, hint, disabled }: {
  label: string; emoji?: string; checked: boolean; onChange: (checked: boolean) => void; hint?: string; disabled?: boolean;
}) {
  return (
    <label className="toggle" title={hint}>
      <span>{emoji && <span aria-hidden>{emoji} </span>}{label}{hint && <small className="toggle-hint">{hint}</small>}</span>
      <input type="checkbox" aria-label={label} role="switch" checked={checked} disabled={disabled} onChange={(event) => onChange(event.target.checked)} />
    </label>
  );
}

export function Segmented<T extends string | number>({ label, value, options, onChange }: {
  label: string; value: T; options: { value: T; label: string; emoji?: string; hint?: string }[]; onChange: (value: T) => void;
}) {
  const buttons = useRef<(HTMLButtonElement | null)[]>([]);
  const selected = options.findIndex((option) => option.value === value);
  const pick = (index: number) => {
    if (!options.length) return;
    const next = (index + options.length) % options.length;
    onChange(options[next].value);
    buttons.current[next]?.focus();
  };
  const onKeyDown = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    if (event.key === "ArrowRight" || event.key === "ArrowDown") pick(index + 1);
    else if (event.key === "ArrowLeft" || event.key === "ArrowUp") pick(index - 1);
    else if (event.key === "Home") pick(0);
    else if (event.key === "End") pick(options.length - 1);
    else return;
    event.preventDefault();
  };
  return (
    <div className="segmented" role="radiogroup" aria-label={label}>
      {options.map((option, index) => {
        const checked = option.value === value;
        return (
          <button
            key={option.value}
            ref={(node) => { buttons.current[index] = node; }}
            type="button"
            role="radio"
            aria-checked={checked}
            tabIndex={checked || (selected < 0 && index === 0) ? 0 : -1}
            title={option.hint}
            onClick={() => onChange(option.value)}
            onKeyDown={(event) => onKeyDown(event, index)}
          >
            {option.emoji && <span aria-hidden>{option.emoji}</span>}
            <span>{option.label}</span>
          </button>
        );
      })}
    </div>
  );
}
