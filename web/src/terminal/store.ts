import { create } from "zustand";
import { api, ApiError, terminalStreamUrl } from "../api/client";
import type { Launcher, TerminalFrame, TerminalKey, TerminalLine } from "../api/types";
import { useStore } from "../store";
import { followOutage, type Outage } from "./status";
import { TerminalStream, type StreamStatus } from "./stream";
import { cleanLine } from "./text";

export type LogLine = { id: number; t: number; text: string };
export type TerminalTab = "live" | "logs";
export const DRAWER = { min: 180, normal: 320 } as const;
const KEEP_LINES = 2000;
const ARMED = 4000;     // the server takes a second S within 4 seconds as a yes
const STOP_DOUBLE_CLICK_MS = 600; // two presses this close are one double click, not a confirmation

const KEY = "recast.terminal";
const remembered = (): { open: boolean; height: number } => {
  const normal = { open: false, height: DRAWER.normal };
  try {
    const found = JSON.parse(localStorage.getItem(KEY) ?? "null");
    return { open: found?.open === true, height: Number.isFinite(found?.height) ? found.height : normal.height };
  } catch { return normal; }
};

type State = {
  status: StreamStatus; tries: number;
  frame: TerminalFrame | null; lines: LogLine[];
  launcher: Launcher | null; launcherError: string | null;
  local: boolean;               // false on a phone or another computer: looking only
  working: string | null;       // id of the launcher action that was just asked for
  repairing: boolean;           // "Install again" works on the server; it goes on without this page
  outage: Outage | null;
  stopArmed: boolean;           // S was pressed once
  note: string | null;          // the answer to the last key
  open: boolean; height: number; // of the drawer
  tab: TerminalTab;             // of the page
};
type Actions = {
  setOpen(open: boolean): void;
  setHeight(height: number): void;
  setTab(tab: TerminalTab): void;
  /** Somebody looks at the live terminal until the returned function is called. */
  watch(): () => void;
  resize(cols: number, rows: number): void;
  retry(): void;
  press(key: TerminalKey): Promise<void>;
  loadLauncher(): Promise<void>;
  launch(id: string): Promise<void>;
  tickOutage(): void;
};

export const useTerminal = create<State & Actions>()((set, get) => {
  let watchers = 0, lineId = 0, noteTimer = 0, armTimer = 0, lastStopPress = 0, stopSending = false, launcherSeq = 0;
  const say = (note: string | null) => {
    clearTimeout(noteTimer);
    set({ note });
    if (note) noteTimer = window.setTimeout(() => set({ note: null }), 4000);
  };
  const arm = (stopArmed: boolean) => {
    clearTimeout(armTimer);
    set({ stopArmed });
    if (stopArmed) armTimer = window.setTimeout(() => set({ stopArmed: false }), ARMED);
  };
  const keep = () => {
    const { open, height } = get();
    try { localStorage.setItem(KEY, JSON.stringify({ open, height })); } catch { /* private window */ }
  };
  const fail = (error: unknown) => useStore.getState().toast(error instanceof Error ? error.message : String(error), "error");
  const toLine = (line: TerminalLine): LogLine => ({ id: ++lineId, t: line.t, text: cleanLine(line.text) });

  const stream = new TerminalStream({
    status: (status, tries) => set({ status, tries }),
    frame: (frame) => set({ frame }),
    lines: (added, fresh) => {
      if (!fresh && !added.length) return;
      set({ lines: [...(fresh ? [] : get().lines), ...added.map(toLine)].slice(-KEEP_LINES) });
    },
  }, {
    open: (cols, rows) => new EventSource(terminalStreamUrl(cols, rows)),
    probe: () => fetch("/api/launcher").then((response) => response.status, () => 0),
    later: (run, ms) => window.setTimeout(run, ms),
    cancel: (timer) => window.clearTimeout(timer),
  });

  return {
    status: "idle", tries: 0, frame: null, lines: [], launcher: null, launcherError: null, local: true,
    working: null, repairing: false, outage: null, stopArmed: false, note: null, tab: "live", ...remembered(),

    setOpen(open) { set({ open }); keep(); },
    setHeight(height) { set({ height: Math.round(height) }); keep(); },
    setTab: (tab) => set({ tab }),
    watch() {
      const visibility = () => stream.pause(document.hidden);
      if (++watchers === 1) { visibility(); stream.start(); }
      document.addEventListener("visibilitychange", visibility);
      return () => {
        document.removeEventListener("visibilitychange", visibility);
        if (--watchers === 0) stream.stop();
      };
    },
    resize: (cols, rows) => stream.resize(cols, rows),
    retry: () => stream.retry(),
    async press(key) {
      if (!get().local) return;
      // The server takes a second S within 4 seconds as "yes". A double click is one press, so a second S that
      // follows this one within the double-click time is dropped here instead of confirming the stop.
      if (key === "s") {
        const now = Date.now();
        if (stopSending || now - lastStopPress < STOP_DOUBLE_CLICK_MS) return;
        lastStopPress = now;
        stopSending = true;     // a slow server has not yet asked for the second S
      }
      try {
        const answer = await api.terminalKey(key);
        say(answer.message);
        if (key === "s") arm(typeof answer.message === "string" && /press s once more/i.test(answer.message));
      } catch (error) { fail(error); }
      finally { if (key === "s") stopSending = false; }
    },
    async loadLauncher() {
      const seq = ++launcherSeq;
      try {
        const [launcher, me] = await Promise.all([api.launcher(), api.me().catch(() => null)]);
        if (seq !== launcherSeq) return;
        // The server takes this action off the menu only while it is at it.
        const before = get().repairing, repairing = launcher.actions.some((action) => action.id === "repair" && !action.enabled);
        set({ launcher, launcherError: null, local: me?.local ?? get().local, repairing });
        if (before && !repairing) {
          const last = get().lines.findLast((line) => line.text.startsWith("[repair]"))?.text ?? "";
          if (/failed/i.test(last)) useStore.getState().toast(last.replace("[repair] ", ""), "error");
          else useStore.getState().toast("The check of the installation has ended. The terminal shows what it found.", "info");
        }
      } catch (error) {
        if (seq !== launcherSeq) return;
        const status = error instanceof ApiError ? error.status : 0;
        set({
          launcher: null, ...(status === 403 || status === 401 ? { local: false } : {}),
          launcherError: status === 404 ? "This version of Recast has no launcher menu yet. Update Recast to get it."
            : status === 401 || status === 403 ? "The launcher menu only works on the computer that runs Recast."
            : error instanceof Error ? error.message : String(error),
        });
      }
    },
    async launch(id) {
      if (get().working || get().outage) return;
      const stops = id === "restart" || id === "reset";
      set({ working: id });
      const begin = () => {
        launcherSeq += 1;
        set({ outage: { kind: id as Outage["kind"], since: Date.now(), down: !useStore.getState().connected, late: false } });
      };
      try {
        const answer = await api.launch(id);
        if (!answer.ok) useStore.getState().toast(answer.message ?? "That did not work", "error");
        else if (stops) begin();
        else {
          if (id === "repair") {
            launcherSeq += 1;
            set({ repairing: true });
          }
          if (answer.message) useStore.getState().toast(answer.message, "success");
        }
      } catch (error) {
        // The server may be gone before its answer is here: then the restart is on its way.
        if (stops && error instanceof ApiError && error.status === 0) begin();
        else fail(error);
      } finally { set({ working: null }); }
    },
    tickOutage() {
      const { outage } = get();
      if (!outage) return;
      const next = followOutage(outage, useStore.getState().connected, Date.now());
      if (next.outage !== outage) set({ outage: next.outage });
      if (next.done === "back") useStore.getState().toast("Recast is back", "success");
      else if (next.done === "ignored") useStore.getState().toast("Recast did not restart. Look at the logs for the reason.", "error");
    },
  };
});
