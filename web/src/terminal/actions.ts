import type { Launcher } from "../api/types";

/** One entry of the launcher menu, as Pinokio had it. */
export type MenuAction = { id: string; emoji: string; label: string; hint: string; enabled: boolean; confirm: Confirm | null };
export type Confirm = { title: string; body: string; yes: string };

type Known = Omit<MenuAction, "enabled" | "confirm"> & { confirm?: Confirm };
const MENU: Known[] = [
  { id: "open_browser", emoji: "🌐", label: "Open in browser", hint: "Recast in the browser of this computer" },
  {
    id: "repair", emoji: "🔌", label: "Install again", hint: "Check everything and download what is missing or broken",
    confirm: { title: "Install again?", body: "Recast checks its models and packages and downloads what is missing or broken. That can take a while. Your results, face sets and settings stay.", yes: "Install again" },
  },
  {
    id: "reset", emoji: "🧹", label: "Reset", hint: "Clear the caches and start again",
    confirm: { title: "Reset Recast?", body: "This clears the caches that Recast can build again, and restarts it. The first swap afterwards starts slower. Your results, face sets, settings, projects and models stay.", yes: "Reset" },
  },
  {
    id: "restart", emoji: "🔁", label: "Restart", hint: "Stop Recast and start it again",
    confirm: { title: "Restart Recast?", body: "Recast stops and starts again. This page reconnects by itself.", yes: "Restart" },
  },
  { id: "open_results", emoji: "🎬", label: "Open results folder", hint: "Where finished swaps are kept" },
  { id: "open_data", emoji: "🗂️", label: "Open data folder", hint: "Settings, face sets, projects and logs" },
];
const STOPS = new Set(["restart", "reset"]);
const ALONE = new Set(["restart", "reset", "repair"]); // the server refuses these while it works

/**
 * The menu with what the server allows right now. Without an answer everything is off.
 * `busy`: something runs or waits in the queue.
 */
export function launcherMenu(launcher: Launcher | null, local: boolean, busy: boolean): MenuAction[] {
  return MENU.map(({ confirm, ...item }) => {
    const found = launcher?.actions.find((action) => action.id === item.id);
    const ask = confirm ?? (found?.confirm ? { title: `${item.label}?`, body: found.confirm, yes: item.label } : null);
    return {
      ...item,
      // Without the desktop app nobody would start the server again.
      enabled: local && !!found?.enabled && !(STOPS.has(item.id) && !launcher?.standalone) && !(busy && ALONE.has(item.id)),
      confirm: ask,
    };
  });
}
