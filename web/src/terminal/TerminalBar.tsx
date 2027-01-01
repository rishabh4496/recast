import { useEffect, useState } from "react";
import { Splitter } from "../layout/Splitter";
import { useWindowSize } from "../layout/useWindowSize";
import { useStore } from "../store";
import { Icon } from "../ui/Icons";
import { Button } from "../ui/ui";
import { LiveScreen, Output, TerminalKeys } from "./Live";
import { StatusBar } from "./StatusBar";
import { DRAWER, useTerminal } from "./store";
import "./terminal.css";
import { useStatusLine, useTerminalUpkeep } from "./useStatusLine";

/** The bar at the bottom of every page: one line about what goes on, and the terminal itself when it is opened. */
export function TerminalBar() {
  useTerminalUpkeep();
  const page = useStore((s) => s.page), onPage = page === "terminal";
  const open = useTerminal((s) => s.open) && !onPage, setOpen = useTerminal((s) => s.setOpen);
  const line = useStatusLine();
  useEffect(() => {
    const toggle = (event: KeyboardEvent) => {
      if (event.code !== "Backquote" || !event.ctrlKey || event.altKey || event.metaKey || event.repeat) return;
      if (useStore.getState().page === "terminal" || document.querySelector("dialog[open]")) return;
      event.preventDefault();
      setOpen(!useTerminal.getState().open);
    };
    window.addEventListener("keydown", toggle);
    return () => window.removeEventListener("keydown", toggle);
  }, [setOpen]);
  return (
    <section className="term-dock" aria-label="Terminal bar">
      {open && <Drawer />}
      <div className="term-bar">
        {!onPage && (
          <button type="button" className="term-toggle" aria-expanded={open} title={`${open ? "Hide" : "Show"} the terminal (Ctrl + \`)`} onClick={() => setOpen(!open)}>
            <Icon name="terminal" size={16} /><span>Terminal</span><i aria-hidden>{open ? "▾" : "▴"}</i>
          </button>
        )}
        <StatusBar line={line} />
      </div>
    </section>
  );
}

function Drawer() {
  const wanted = useTerminal((s) => s.height), setHeight = useTerminal((s) => s.setHeight), setOpen = useTerminal((s) => s.setOpen);
  const setPage = useStore((s) => s.setPage), setTab = useTerminal((s) => s.setTab);
  const [view, setView] = useState<"live" | "output">("live");
  const loadLauncher = useTerminal((s) => s.loadLauncher), connected = useStore((s) => s.connected);
  const max = Math.max(DRAWER.min, useWindowSize().height * 0.62), height = Math.min(max, Math.max(DRAWER.min, wanted));
  // It also tells whether this is the computer itself, which the keys need to know.
  useEffect(() => { if (connected && !useTerminal.getState().launcher) void loadLauncher(); }, [connected, loadLauncher]);
  return (
    <>
      <Splitter label="Terminal" upright={false} flip value={height} min={DRAWER.min} max={max} onChange={setHeight}
        onReset={() => setHeight(DRAWER.normal)} />
      <div className="term-drawer" style={{ height }}>
        <div className="term-head">
          <div className="term-tabs" role="group" aria-label="What to show">
            <button type="button" aria-pressed={view === "live"} onClick={() => setView("live")}>Dashboard</button>
            <button type="button" aria-pressed={view === "output"} onClick={() => setView("output")}>Output</button>
          </div>
          <TerminalKeys />
          <Button look="ghost" title="Open the terminal page with the launcher menu and the logs" onClick={() => { setTab("live"); setPage("terminal"); }}>Full page</Button>
          <Button look="ghost" title="Hide the terminal" onClick={() => setOpen(false)}>Hide</Button>
        </div>
        {view === "live" ? <LiveScreen /> : <WatchedOutput />}
      </div>
    </>
  );
}

function WatchedOutput() {
  const watch = useTerminal((s) => s.watch);
  useEffect(() => watch(), [watch]);
  return <Output />;
}
