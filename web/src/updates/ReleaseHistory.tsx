import type { ReleaseEntry } from "../api/types";
import "./history.css";

const day = (date: string) => new Date(`${date}T00:00:00`).toLocaleDateString(undefined, { year: "numeric", month: "long", day: "numeric" });

/** One foldable block a version, newest first and open: what it added and fixed, point by point. */
export function ReleaseHistory({ versions, label }: { versions: ReleaseEntry[]; label: string }) {
  return (
    <div className="rel-list" aria-label={label}>
      {versions.map((entry, index) => (
        <details key={entry.version} className="rel" open={index === 0}>
          <summary>
            <strong>Version {entry.version}</strong>
            {entry.date && <span className="rel-date">{day(entry.date)}</span>}
            {entry.installed && <span className="rel-tag">Installed</span>}
            {entry.newer && <span className="rel-tag rel-new">New</span>}
          </summary>
          {entry.sections.length ? entry.sections.map((section, at) => (
            <section key={at}>
              {section.title && <h5>{section.title}</h5>}
              <ul>{section.items.map((item, i) => <li key={i}>{item}</li>)}</ul>
            </section>
          )) : <p className="rel-none">No notes were published for this version.</p>}
        </details>
      ))}
    </div>
  );
}
