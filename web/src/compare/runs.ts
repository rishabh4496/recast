import { api, ApiError } from "../api/client";
import type { Paint, Selection, SwapOptions } from "../api/types";

/** A face swapper with an enhancer: one picture of the comparison. */
export type Pair = { swapper: SwapOptions["swapper"]; enhancer: SwapOptions["enhancer"] };
export type Run = Pair & { state: "waiting" | "working" | "done" | "error"; url?: string; seconds?: number; error?: string };
/** `fatal` is set when the engine cannot answer now: nothing else is asked until the window is opened again. */
export type RunsState = { runs: Map<string, Run>; fatal: string | null };

export const keyOf = (pair: Pair) => `${pair.swapper}|${pair.enhancer}`;

/**
 * Asks for one picture after another, because the engine has one graphics card.
 * Finished pictures are kept, so a pair is never asked twice. Object URLs go on `dispose`.
 */
export class Runner {
  state: RunsState = { runs: new Map(), fatal: null };
  private order: string[] = []; // the wanted pairs, first one first
  private busy = false;
  private controller = new AbortController();
  private listeners = new Set<() => void>();
  private targetId: string;
  private frame: number;
  private base: Selection;
  private paint: Paint[];
  private onSettled: (run: Run) => void;

  constructor(base: Selection, targetId: string, frame: number, paint: Paint[], onSettled: (run: Run) => void) {
    this.base = base;
    this.targetId = targetId;
    this.frame = frame;
    this.paint = paint;
    this.onSettled = onSettled;
  }

  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => { this.listeners.delete(listener); };
  };

  /** The pairs to ask for, in order. Waiting ones that are no longer wanted are dropped; finished ones stay. */
  want(pairs: Pair[]) {
    this.order = [...new Set(pairs.map(keyOf))];
    const runs = new Map(this.state.runs);
    for (const [key, run] of runs) if (run.state === "waiting" && !this.order.includes(key)) runs.delete(key);
    for (const pair of pairs) if (!runs.has(keyOf(pair))) runs.set(keyOf(pair), { ...pair, state: "waiting" });
    if (runs.size === this.state.runs.size && [...runs.keys()].every((key) => this.state.runs.has(key))) return;
    this.set({ runs });
    void this.next();
  }

  /** Ask for a pair that failed once more. */
  retry(key: string) {
    if (this.state.runs.get(key)?.state !== "error") return;
    this.patch(key, { state: "waiting", error: undefined });
    void this.next();
  }

  dispose() {
    this.controller.abort();
    for (const run of this.state.runs.values()) if (run.url) URL.revokeObjectURL(run.url);
    this.listeners.clear();
  }

  private async next() {
    const key = this.order.find((item) => this.state.runs.get(item)?.state === "waiting");
    if (this.busy || this.state.fatal || !key) return;
    const run = this.state.runs.get(key)!, signal = this.controller.signal;
    this.busy = true;
    this.patch(key, { state: "working" });
    let change: Partial<Run>;
    try {
      const options = { ...this.base.options, swapper: run.swapper, enhancer: run.enhancer };
      const { blob, seconds } = await api.preview({ ...this.base, options }, this.targetId, this.frame, signal, this.paint, true);
      if (signal.aborted) return;
      change = { state: "done", url: URL.createObjectURL(blob), seconds };
    } catch (error) {
      if (signal.aborted) return;
      const message = error instanceof Error ? error.message : String(error);
      change = { state: "error", error: message };
      if (error instanceof ApiError && [0, 409, 503].includes(error.status)) this.set({ fatal: message });
    }
    this.busy = false;
    this.onSettled(this.patch(key, change));
    void this.next();
  }

  private patch(key: string, change: Partial<Run>) {
    const run = { ...this.state.runs.get(key)!, ...change };
    this.set({ runs: new Map(this.state.runs).set(key, run) });
    return run;
  }

  private set(change: Partial<RunsState>) {
    this.state = { ...this.state, ...change };
    for (const listener of this.listeners) listener();
  }
}
