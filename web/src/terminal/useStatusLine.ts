import { useEffect, useMemo, useRef } from "react";
import { modelsApi } from "../api/models";
import { useJobProgress, useRunningJob, useStore } from "../store";
import { describe } from "./status";
import { useTerminal } from "./store";

const REPAIR = "Checking the installation";
const DOING: Record<string, string> = { repair: REPAIR, restart: "Restarting Recast", reset: "Resetting Recast" };

/** The current state of Recast in one line, kept up to date by the events the app gets anyway. */
export function useStatusLine() {
  const connected = useStore((s) => s.connected), engine = useStore((s) => s.engine), queue = useStore((s) => s.queue);
  const models = useStore((s) => s.modelsState), update = useStore((s) => s.updateStatus);
  const edits = useStore((s) => s.edits), converts = useStore((s) => s.converts);
  const running = useRunningJob(), live = useJobProgress(running?.id ?? null);
  const outage = useTerminal((s) => s.outage), working = useTerminal((s) => (s.repairing ? "repair" : s.working));
  const ever = useRef(false);
  if (connected) ever.current = true;
  return useMemo(() => describe({
    connected, everConnected: ever.current, engine, outage, working: working && (DOING[working] ?? null),
    job: live?.state === "running" ? live : running, waiting: queue.order.length, paused: queue.paused, models, update, edits, converts,
  }), [connected, engine, outage, working, live, running, queue, models, update, edits, converts]);
}

/** Follows a restart to its end, and forgets downloads that died with the old server. Once per app. */
export function useTerminalUpkeep() {
  const connected = useStore((s) => s.connected), outage = useTerminal((s) => s.outage);
  useEffect(() => {
    if (!outage) return;
    const { tickOutage } = useTerminal.getState();
    tickOutage();
    const timer = window.setInterval(tickOutage, 1000);
    return () => window.clearInterval(timer);
  }, [outage, connected]);
  // Install again takes minutes: ask now and then whether it is done.
  const repairing = useTerminal((s) => s.repairing);
  useEffect(() => {
    if (!repairing || !connected) return;
    const timer = window.setInterval(() => void useTerminal.getState().loadLauncher(), 3000);
    return () => window.clearInterval(timer);
  }, [repairing, connected]);
  useEffect(() => {
    if (!connected) return;
    const { modelsState, setModelsState } = useStore.getState();
    if (modelsState?.models.some((model) => model.download)) modelsApi.list().then(setModelsState, () => {});
  }, [connected]);
}
