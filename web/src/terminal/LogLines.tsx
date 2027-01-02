import { useLayoutEffect, useRef } from "react";
import { pieces, type Level } from "./text";

export type ShownLine = { id: number | string; text: string; level: Level; at?: string };

/** Lines of a log. Stays at the end while new ones come, unless somebody has scrolled up to read. */
export function LogLines({ lines, query = "", empty, label }: { lines: ShownLine[]; query?: string; empty: string; label: string }) {
  const box = useRef<HTMLDivElement>(null), atEnd = useRef(true);
  const lastLine = lines[lines.length - 1];
  const lastId = lastLine?.id;
  const lastText = lastLine?.text;
  useLayoutEffect(() => {
    if (box.current && atEnd.current) box.current.scrollTop = box.current.scrollHeight;
  }, [lastId, lastText, lines.length]);
  return (
    <div className="term-lines" ref={box} tabIndex={0} role="region" aria-label={label}
      onScroll={({ currentTarget: at }) => { atEnd.current = at.scrollHeight - at.scrollTop - at.clientHeight < 24; }}>
      {lines.length ? (
        <ol>
          {lines.map((line) => (
            <li key={line.id} data-level={line.level === "plain" ? undefined : line.level}>
              {line.at && <time>{line.at}</time>}
              {line.level !== "plain" && <span className="term-sr">{line.level === "error" ? "Problem: " : "Warning: "}</span>}
              <span>{pieces(line.text, query).map(([part, hit], index) => (hit ? <mark key={index}>{part}</mark> : part))}</span>
            </li>
          ))}
        </ol>
      ) : <p className="term-empty">{empty}</p>}
    </div>
  );
}
