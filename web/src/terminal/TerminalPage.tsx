import { useEffect, useState } from "react";
import { useStore } from "../store";
import { Button, Panel } from "../ui/ui";
import { launcherMenu, type MenuAction } from "./actions";
import { ConfirmDialog } from "./ConfirmDialog";
import { LiveScreen, Output, TerminalKeys } from "./Live";
import { Logs } from "./Logs";
import { StatusBar } from "./StatusBar";
import { useTerminal, type TerminalTab } from "./store";
import "./terminal.css";
import { useStatusLine } from "./useStatusLine";

const TABS: { id: TerminalTab; label: string }[] = [{ id: "live", label: "Terminal" }, { id: "logs", label: "Logs" }];

/** The launcher, as it was in Pinokio: the menu at the side and the terminal next to it. */
export function TerminalPage({ updates = true }: { updates?: boolean }) {
  const tab = useTerminal((s) => s.tab), setTab = useTerminal((s) => s.setTab);
  const [output, setOutput] = useState(true);
  return (
    <Panel className="term-page">
      <div className="term-layout">
        <LauncherMenu updates={updates} />
        <div className="term-main">
          <div className="term-head">
            <div className="term-tabs" role="tablist" aria-label="Terminal views">
              {TABS.map((item, index) => (
                <button key={item.id} type="button" role="tab" id={`term-tab-${item.id}`} aria-selected={tab === item.id} aria-controls="term-panel"
                  tabIndex={tab === item.id ? 0 : -1} onClick={() => setTab(item.id)}
                  onKeyDown={(event) => {
                    if (event.key !== "ArrowRight" && event.key !== "ArrowLeft") return;
                    event.preventDefault();
                    const next = TABS[(index + 1) % TABS.length].id;
                    setTab(next);
                    document.getElementById(`term-tab-${next}`)?.focus();
                  }}>{item.label}</button>
              ))}
            </div>
            {tab === "live" && <TerminalKeys />}
          </div>
          <div className="term-panel" role="tabpanel" id="term-panel" aria-labelledby={`term-tab-${tab}`}>
            {tab === "logs" ? <Logs /> : (
              <>
                <LiveScreen />
                <div className="term-output" data-open={output || undefined}>
                  <button type="button" className="term-output-head" aria-expanded={output} onClick={() => setOutput(!output)}>
                    <span>Output</span><i aria-hidden>{output ? "▾" : "▴"}</i>
                  </button>
                  {output && <Output />}
                </div>
              </>
            )}
          </div>
        </div>
      </div>
    </Panel>
  );
}

function LauncherMenu({ updates }: { updates: boolean }) {
  const launcher = useTerminal((s) => s.launcher), problem = useTerminal((s) => s.launcherError), local = useTerminal((s) => s.local);
  const load = useTerminal((s) => s.loadLauncher), launch = useTerminal((s) => s.launch);
  const blocked = useTerminal((s) => !!s.working || !!s.outage), tab = useTerminal((s) => s.tab), setTab = useTerminal((s) => s.setTab);
  const connected = useStore((s) => s.connected), openSettings = useStore((s) => s.openSettings);
  const offer = useStore((s) => s.updateStatus?.update?.version ?? null);
  const busy = useStore((s) => [s.jobs, s.edits, s.converts].some((list) => list.some((job) => job.state === "running" || job.state === "queued")));
  const line = useStatusLine();
  const [asking, setAsking] = useState<MenuAction | null>(null);
  useEffect(() => { if (connected) void load(); }, [connected, load]);

  const menu = launcherMenu(launcher, local, busy);
  const run = (action: MenuAction) => (action.confirm ? setAsking(action) : void launch(action.id));
  const item = (id: string) => {
    const action = menu.find((entry) => entry.id === id)!;
    return (
      <button key={id} type="button" className="term-item" disabled={!action.enabled || !connected || blocked} title={action.hint} onClick={() => run(action)}>
        <span aria-hidden>{action.emoji}</span><span>{action.label}</span>
      </button>
    );
  };
  return (
    <nav className="term-menu" aria-label="Launcher">
      <div className="term-card"><strong>Recast</strong><StatusBar line={line} /></div>
      <div className="term-items">
        <button type="button" className="term-item" aria-current={tab === "live" ? "true" : undefined} onClick={() => setTab("live")}>
          <span aria-hidden>🖥️</span><span>Terminal</span>
        </button>
        {item("open_browser")}
        {updates && (
          <button type="button" className="term-item" title="Opens Settings, About" onClick={() => openSettings("about")}>
            <span aria-hidden>🔄</span><span>Update</span>{offer && <b>{offer}</b>}
          </button>
        )}
        {["repair", "reset", "restart"].map(item)}
        <hr />
        {["open_results", "open_data"].map(item)}
      </div>
      {problem && connected ? (
        <div className="term-hint" role="status">{problem}{local && <Button look="ghost" onClick={() => void load()}>Try again</Button>}</div>
      ) : !local ? <p className="term-hint">You can look, but only the computer that runs Recast can use this menu.</p>
        : launcher && !launcher.standalone ? <p className="term-hint">Recast was not started by its desktop app. Restart and Reset are where you started it, for example in Pinokio.</p>
        : busy && local ? <p className="term-hint">Install again, Reset and Restart wait until the queue is empty. Stop or finish what is in it first.</p>
        : null}
      {asking?.confirm && <ConfirmDialog ask={asking.confirm} onYes={() => void launch(asking.id)} onClose={() => setAsking(null)} />}
    </nav>
  );
}
