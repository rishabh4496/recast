import type { StatusLine } from "./status";

/** What Recast does now, how far it is and how fast. */
export function StatusBar({ line }: { line: StatusLine }) {
  const percent = typeof line.progress === "number" ? Math.floor(line.progress * 100) : null;
  return (
    <div className="term-status" data-tone={line.tone}>
      <i aria-hidden />
      <span className="term-status-text" title={line.text}>{line.text}</span>
      {line.progress !== null && (
        <progress max={100} value={percent ?? undefined} aria-label={line.text} />
      )}
      {percent !== null && <span className="mono">{percent}%</span>}
      {line.speed && <span className="mono">{line.speed}</span>}
    </div>
  );
}
