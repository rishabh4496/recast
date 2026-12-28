import { create } from "zustand";

export type HdrEvent = {
  type: "converting";
  id: string;
  name: string;
  progress: number;
  status?: "running" | "done" | "unavailable";
  message?: string;
};

export type HdrConversion = HdrEvent;

type HdrState = { conversions: Record<string, HdrConversion> };
const timers = new Map<string, number>();

export const useHdrStore = create<HdrState>(() => ({ conversions: {} }));

export function acceptHdrEvent(event: HdrEvent) {
  const previous = timers.get(event.id);
  if (previous !== undefined) window.clearTimeout(previous);
  useHdrStore.setState((state) => ({ conversions: { ...state.conversions, [event.id]: event } }));
  if (event.status === "done" || event.status === "unavailable") {
    timers.set(event.id, window.setTimeout(() => {
      useHdrStore.setState((state) => {
        const conversions = { ...state.conversions };
        delete conversions[event.id];
        return { conversions };
      });
      timers.delete(event.id);
    }, event.status === "done" ? 1800 : 10000));
  }
}
