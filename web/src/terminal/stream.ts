import type { TerminalFrame, TerminalLine } from "../api/types";

/**
 * idle: nobody is looking · connecting: the first try · live: pictures arrive · reconnecting: the server is away and is
 * asked again and again · missing: this server has no terminal · refused: this device may not see it.
 */
export type StreamStatus = "idle" | "connecting" | "live" | "reconnecting" | "missing" | "refused";

/** The part of EventSource that is used, so a test can stand in for it. */
export type Source = {
  addEventListener(type: string, listener: (event: { data?: unknown }) => void): void;
  close(): void;
};
export type StreamDeps = {
  open(cols: number, rows: number): Source;
  /** HTTP status of a plain request to the same server, 0 when nobody answers. EventSource does not tell why it failed. */
  probe(): Promise<number>;
  later(run: () => void, ms: number): number;
  cancel(timer: number): void;
};
export type StreamEvents = {
  status(status: StreamStatus, tries: number): void;
  frame(frame: TerminalFrame): void;
  /** `fresh`: the first lines of a connection, which repeat what was already there. */
  lines(lines: TerminalLine[], fresh: boolean): void;
};

const SETTLE = 200;   // the size changes many times while a bar is dragged
const MEASURE = 1000; // the terminal has to load before it knows its size; a first guess is used after this
export const retryDelay = (tries: number) => Math.min(8000, Math.round(700 * 1.6 ** Math.max(0, tries - 1)));

const isLine = (line: unknown): line is TerminalLine =>
  typeof line === "object" && line !== null && typeof (line as TerminalLine).text === "string";

/** Keeps one connection to the live terminal for as long as somebody looks at it. */
export class TerminalStream {
  private source: Source | null = null;
  private timer = 0;
  private round = 0;        // counts connections; answers of an older one are ignored
  private tries = 0;        // failed in a row
  private wanted = false;
  private paused = false;   // the browser tab is hidden
  private size: [cols: number, rows: number] = [100, 30];
  private measured = false;
  private status: StreamStatus = "idle";

  constructor(private readonly events: StreamEvents, private readonly deps: StreamDeps) {}

  start() {
    if (this.wanted) return;
    this.wanted = true;
    this.tries = 0;
    if (!this.paused) this.plan(this.measured ? SETTLE : MEASURE);
  }

  stop() {
    this.wanted = false;
    this.drop();
    this.say("idle");
  }

  resize(cols: number, rows: number) {
    if (this.measured && cols === this.size[0] && rows === this.size[1]) return;
    this.measured = true;
    this.size = [cols, rows];
    // While the server is away, the next try takes the new size along.
    if (this.active() && (this.source || this.status === "connecting" || this.status === "idle")) this.plan(SETTLE);
  }

  /** A hidden page needs no pictures; the lines it missed come with the next connection. */
  pause(paused: boolean) {
    if (paused === this.paused) return;
    this.paused = paused;
    if (paused) this.drop();
    else if (this.wanted) this.connect();
  }

  /** Try now instead of after the wait: the server is known to be back, or somebody asked for it. */
  retry() {
    if (!this.active() || this.source || this.status === "idle" || this.status === "connecting") return;
    this.tries = 0;
    this.connect();
  }

  private active() { return this.wanted && !this.paused; }

  private say(status: StreamStatus) {
    this.status = status;
    this.events.status(status, this.tries);
  }

  private plan(ms: number) {
    this.deps.cancel(this.timer);
    this.timer = this.deps.later(() => this.connect(), ms);
  }

  private drop() {
    this.deps.cancel(this.timer);
    this.round++;
    this.source?.close();
    this.source = null;
  }

  private connect() {
    this.drop();
    if (!this.active()) return;
    const round = this.round;
    // A new size on a working connection is not worth a word.
    if (this.status !== "live" && this.status !== "reconnecting") this.say("connecting");
    const source = this.deps.open(...this.size);
    this.source = source;
    let fresh = true;
    const on = (type: string, take: (data: Record<string, unknown>) => void) => source.addEventListener(type, (event) => {
      if (round !== this.round) return;
      let data: unknown;
      try { data = JSON.parse(String(event.data)); } catch { return; }
      if (typeof data !== "object" || data === null) return;
      this.tries = 0;
      if (this.status !== "live") this.say("live");
      take(data as Record<string, unknown>);
    });
    on("frame", (data) => { if (typeof data.frame === "string") this.events.frame(data as TerminalFrame); });
    on("log", (data) => {
      if (!Array.isArray(data.lines)) return;
      this.events.lines(data.lines.filter(isLine), fresh);
      fresh = false;
    });
    source.addEventListener("error", () => { if (round === this.round) void this.failed(); });
  }

  private async failed() {
    this.drop();
    const round = this.round;
    this.tries++;
    this.say("reconnecting");
    const answer = await this.deps.probe();
    if (round !== this.round || !this.active()) return;
    if (answer === 401 || answer === 403) this.say("refused");
    else if (answer === 404) this.say("missing");
    else this.plan(retryDelay(this.tries));
  }
}
