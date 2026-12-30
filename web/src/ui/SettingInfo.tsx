import type { ReactNode } from "react";
import "./setting-info.css";

export function SettingInfo({
  label,
  what,
  benefits = [],
  tradeoffs = [],
  note,
}: {
  label: string;
  what: string;
  benefits?: string[];
  tradeoffs?: string[];
  note?: ReactNode;
}) {
  return (
    <details className="setting-info">
      <summary aria-label={`More about ${label}`}><span aria-hidden>i</span></summary>
      <div className="setting-info-body">
        <strong>{label}</strong>
        <p>{what}</p>
        {benefits.length > 0 && (
          <div>
            <b>Can help</b>
            <ul>{benefits.map((item) => <li key={item}>{item}</li>)}</ul>
          </div>
        )}
        {tradeoffs.length > 0 && (
          <div>
            <b>Costs or limits</b>
            <ul>{tradeoffs.map((item) => <li key={item}>{item}</li>)}</ul>
          </div>
        )}
        {note && <div className="setting-info-note">{note}</div>}
      </div>
    </details>
  );
}
