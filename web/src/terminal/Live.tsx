import { Component, lazy, Suspense, useEffect, useMemo, type ReactNode } from "react";
import type { TerminalKey } from "../api/types";
import { useStore } from "../store";
import { Button } from "../ui/ui";
import { LogLines, type ShownLine } from "./LogLines";
import { useTerminal } from "./store";
import { levels } from "./text";

const Screen = lazy(() => import("./Screen")); // xterm.js is large

/** The keys of the real terminal, as buttons. */
export function TerminalKeys() {
  const press = useTerminal((s) => s.press), armed = useTerminal((s) => s.stopArmed), note = useTerminal((s) => s.note);
  const ready = useTerminal((s) => s.local && s.status === "live"), paused = useStore((s) => s.queue.paused);
  const running = useStore((s) => s.jobs.some((job) => job.state === "running"));
  const busy = useStore((s) => s.queue.order.length > 0 || s.jobs.some((job) => job.state === "running"));
  const keys: { key: TerminalKey; label: string; hint: string; off?: boolean }[] = [
    { key: "o", label: "Open Recast", hint: "Open Recast in the browser of this computer" },
    { key: "p", label: paused ? "Go on" : "Pause", hint: paused ? "Go on with the queue" : "Pause now; the video goes on where it was", off: !busy && !paused },
    { key: "s", label: armed ? "Press again to stop" : "Stop this one", hint: "Stop the swap that runs now. Asks once more", off: !running },
    { key: "r", label: "Results", hint: "Open the folder with your results" },
    { key: "t", label: "Colours", hint: "Change the colours of the terminal" },
    { key: "d", label: "Details", hint: "Show more or fewer details" },
  ];
  return (
    <div className="term-keys" role="group" aria-label="Terminal keys">
      {keys.map(({ key, label, hint, off }) => (
        <button key={key} type="button" className="term-key" aria-label={`${label} (${key.toUpperCase()})`} title={hint} disabled={!ready || off}
          data-armed={(key === "s" && armed) || undefined} onClick={() => void press(key)}>
          <kbd aria-hidden="true">{key.toUpperCase()}</kbd><span>{label}</span>
        </button>
      ))}
      <p className="term-note" role="status">{note}</p>
    </div>
  );
}

/** The picture of the dashboard, and what to know when there is none. */
export function LiveScreen() {
  const status = useTerminal((s) => s.status), tries = useTerminal((s) => s.tries), hasFrame = useTerminal((s) => !!s.frame);
  const retry = useTerminal((s) => s.retry), watch = useTerminal((s) => s.watch), restarting = useTerminal((s) => !!s.outage && !s.outage.late);
  const connected = useStore((s) => s.connected);
  useEffect(() => watch(), [watch]);
  // The other connection to the server is back first, as it is always open.
  useEffect(() => { if (connected) retry(); }, [connected, retry]);
  const cover = status === "missing" ? { title: "No terminal here yet", text: "The Recast server that is running does not have a live terminal. Update Recast to get it." }
    : status === "refused" ? { title: "Only on the computer itself", text: "The terminal can only be seen on the computer that runs Recast." }
    : restarting && status !== "live" ? { title: "Restarting Recast…", text: "The terminal comes back by itself." }
    : status === "reconnecting" ? { title: "Reconnecting…", text: tries > 4 ? "Recast is still not answering. If it was closed, start it again." : "Recast is not answering. Trying again." }
    : !hasFrame ? { title: "Connecting…", text: "Waiting for the first picture." } : null;
  return (
    <div className="term-live" role="group" aria-label="Live terminal" data-away={(!!cover && hasFrame) || undefined}>
      <ScreenGuard><Suspense><Screen /></Suspense></ScreenGuard>
      {cover && (
        <div className="term-cover" role="status">
          <div>
            <strong>{cover.title}</strong>
            <span>{cover.text}</span>
            {status === "reconnecting" && !restarting && <Button onClick={retry}>Try now</Button>}
          </div>
        </div>
      )}
    </div>
  );
}

/** When the terminal part cannot be loaded, for example after an update, the rest of the app goes on. */
class ScreenGuard extends Component<{ children: ReactNode }, { broken: boolean }> {
  state = { broken: false };
  static getDerivedStateFromError() { return { broken: true }; }
  render() {
    return this.state.broken
      ? <p className="term-empty">The terminal could not be shown. Load the page again.</p>
      : this.props.children;
  }
}

/** What the server printed since it started, newest at the end. */
export function useLiveLines(): ShownLine[] {
  const lines = useTerminal((s) => s.lines);
  return useMemo(() => {
    const level = levels(lines.map((line) => line.text));
    return lines.map((line, index) => ({
      id: line.id, text: line.text, level: level[index],
      at: line.t > 0 ? new Date(line.t * 1000).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : undefined,
    }));
  }, [lines]);
}

export function Output() {
  return <LogLines lines={useLiveLines()} label="Output" empty="Nothing printed yet." />;
}
