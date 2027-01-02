import { useCallback, useSyncExternalStore } from "react";

type View = { zoom: number; x: number; y: number }; // x, y: pixels from the stage's centre to the picture's centre
const MAX_ZOOM = 8;
const MARGIN = { x: 20, y: 66 }; // room for the bars above and below the picture; they can wrap to two rows
const clamp = (value: number, low: number, high: number) => Math.min(high, Math.max(low, value));

/**
 * Zoom and pan with some weight to it. Everything sets a goal and one animation loop glides there.
 * The result is written to the stage as CSS variables (--zoom, --x, --y), so React never renders for it.
 */
export class Viewport {
  view: View = { zoom: 1, x: 0, y: 0 };
  box = { width: 1, height: 1 };
  media = { width: 1, height: 1 };
  calm = false;
  onBrush: (step: 1 | -1) => void = () => {}; // Alt + scroll over the paint
  private room = 0; // height kept free under the picture
  private side = 0; // and to the right of it
  private rest = { x: 0, y: 0 }; // where the picture is when it fits; not 0 if the tools need more room on one side
  private goal: View = this.view;
  private fitZoom = 1;
  private fitted = true;
  private glide = 90; // milliseconds; larger is slower
  private frame = 0;
  private root: HTMLElement | null = null;
  private watchers = new Set<() => void>();

  subscribe = (watcher: () => void) => { this.watchers.add(watcher); return () => { this.watchers.delete(watcher); }; };
  get atFit() { return this.fitted; }
  get minZoom() { return Math.min(1, this.fitZoom); }
  /** Zoom as 0 to 1 on a scale where every step feels equally large. */
  get level() { return Math.log(this.view.zoom / this.minZoom) / Math.log(MAX_ZOOM / this.minZoom); }
  setLevel(level: number) { this.zoomTo(this.minZoom * (MAX_ZOOM / this.minZoom) ** level); }

  setMedia(width: number, height: number) {
    if (width === this.media.width && height === this.media.height) return;
    this.media = { width, height };
    this.fit(true);
  }
  fit(instant = false) {
    const bars = (place: string) => Math.max(0, ...[...(this.root?.querySelectorAll<HTMLElement>(`${place} .stage-bar`) ?? [])].map((bar) => bar.offsetHeight + 16));
    let above = bars(".stage-top"), below = bars(".stage-bottom");
    if (this.room) below += this.room; else above = below = Math.max(MARGIN.y, above, below);
    this.rest = { x: -this.side / 2, y: (above - below) / 2 };
    const height = Math.max(60, this.box.height - above - below);
    this.fitZoom = clamp(Math.min(Math.max(60, this.box.width - this.side - 2 * MARGIN.x) / this.media.width, height / this.media.height), 0.02, 2);
    this.go({ zoom: this.fitZoom, ...this.rest }, instant);
  }
  /** Keep a strip under the picture, or to the right of it, free for tools. */
  setRoom(height: number, side = 0) {
    if (height === this.room && side === this.side) return;
    this.room = height;
    this.side = side;
    if (this.fitted) this.fit(); // a zoomed picture stays where the user has put it
    else {
      const bars = (place: string) => Math.max(0, ...[...(this.root?.querySelectorAll<HTMLElement>(`${place} .stage-bar`) ?? [])].map((bar) => bar.offsetHeight + 16));
      let above = bars(".stage-top"), below = bars(".stage-bottom");
      if (this.room) below += this.room; else above = below = Math.max(MARGIN.y, above, below);
      this.rest = { x: this.side ? -this.side / 2 : 0, y: (above - below) / 2 };
    }
  }
  /** Zoom so that the point under (x, y), measured from the stage's centre, stays where it is. */
  zoomTo(zoom: number, x = 0, y = 0) {
    const next = clamp(zoom, this.minZoom, MAX_ZOOM), ratio = next / this.goal.zoom;
    this.go({ zoom: next, x: x - (x - this.goal.x) * ratio, y: y - (y - this.goal.y) * ratio });
  }
  zoomBy = (factor: number, x = 0, y = 0) => this.zoomTo(this.goal.zoom * factor, x, y);
  panTo(x: number, y: number, instant = false) { this.go({ ...this.goal, x, y }, instant); }

  private go(goal: View, instant = false, glide = 90) {
    this.fitted = Math.abs(goal.zoom / this.fitZoom - 1) < 0.002;
    const limit = this.limit(goal.zoom);
    this.goal = { zoom: goal.zoom, x: clamp(goal.x, this.rest.x - limit.x, this.rest.x + limit.x), y: clamp(goal.y, this.rest.y - limit.y, this.rest.y + limit.y) };
    this.glide = glide;
    if (instant || this.calm) {
      cancelAnimationFrame(this.frame);
      this.frame = 0;
      this.view = this.goal;
      this.apply();
    } else if (!this.frame) {
      let last = performance.now();
      const step = (now: number) => {
        const k = 1 - Math.exp(-Math.min(now - last, 50) / this.glide), { view, goal } = this;
        last = now;
        const zoom = view.zoom * (goal.zoom / view.zoom) ** k;
        const part = Math.abs(goal.zoom - view.zoom) > 1e-6 ? (zoom - view.zoom) / (goal.zoom - view.zoom) : k; // keeps the zoom centre still
        this.view = { zoom, x: view.x + (goal.x - view.x) * part, y: view.y + (goal.y - view.y) * part };
        const done = Math.abs(goal.zoom / zoom - 1) < 0.0005 && Math.hypot(goal.x - this.view.x, goal.y - this.view.y) < 0.2;
        if (done) this.view = goal;
        this.frame = done ? 0 : requestAnimationFrame(step);
        this.apply();
      };
      this.frame = requestAnimationFrame(step);
    }
  }
  private limit(zoom: number) {
    if (zoom <= this.fitZoom * 1.002) return { x: 0, y: 0 };
    const { box, media } = this;
    return { x: Math.max(0, (media.width * zoom - box.width) / 2) + 90, y: Math.max(0, (media.height * zoom - box.height) / 2) + 90 };
  }
  private apply() {
    const style = this.root?.style;
    style?.setProperty("--zoom", String(this.view.zoom));
    style?.setProperty("--x", `${this.view.x}px`);
    style?.setProperty("--y", `${this.view.y}px`);
    for (const watcher of this.watchers) watcher();
  }

  /** Listen for wheel, drag, pinch and double click on the stage. Anything inside `.stage-ui` is left alone. */
  attach(root: HTMLElement) {
    this.root = root;
    const stop = new AbortController(), on = { signal: stop.signal };
    const pointers = new Map<number, { x: number; y: number }>();
    let speed = { x: 0, y: 0 }, moved = 0;
    const isUi = (event: Event) => event.target instanceof Element && event.target.closest(".stage-ui") !== null;
    const isPaint = (event: Event) => event.target instanceof Element && event.target.closest(".paint-surface") !== null;
    const at = (event: MouseEvent) => {
      const box = root.getBoundingClientRect();
      return { x: event.clientX - box.left - box.width / 2, y: event.clientY - box.top - box.height / 2 };
    };
    const tilt = (x: number, y: number) => {
      root.style.setProperty("--tilt-x", `${-y * 5}deg`);
      root.style.setProperty("--tilt-y", `${x * 5}deg`);
    };
    const middle = () => {
      const [a, b] = [...pointers.values()];
      return { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2, distance: Math.max(1, Math.hypot(a.x - b.x, a.y - b.y)) };
    };

    root.addEventListener("wheel", (event) => {
      if (isUi(event)) return;
      event.preventDefault();
      if (event.altKey && isPaint(event)) return this.onBrush(event.deltaY + event.deltaX < 0 ? 1 : -1);
      const point = at(event), amount = event.deltaY * (event.deltaMode === 1 ? 32 : 1) * (event.ctrlKey ? 5 : 1);
      this.zoomBy(Math.exp(-clamp(amount, -400, 400) * 0.0018), point.x, point.y);
      tilt(0, 0);
    }, { passive: false, ...on });
    root.addEventListener("dblclick", (event) => {
      if (isUi(event) || isPaint(event)) return; // two quick dabs of the brush
      const point = at(event);
      if (this.fitted) this.zoomTo(Math.max(1, this.fitZoom * 2), point.x, point.y); else this.fit();
    }, on);
    root.addEventListener("pointerdown", (event) => {
      if (isUi(event) || event.button > 1 || (event.button === 0 && isPaint(event) && !event.shiftKey)) return;
      if (event.button === 1) event.preventDefault(); // no automatic scrolling
      root.setPointerCapture(event.pointerId);
      root.focus({ preventScroll: true });
      pointers.set(event.pointerId, at(event));
      this.go(this.view, true); // catch the picture while it glides
      speed = { x: 0, y: 0 };
      root.dataset.dragging = "";
      tilt(0, 0);
    }, on);
    root.addEventListener("pointermove", (event) => {
      const point = at(event), before = pointers.get(event.pointerId);
      if (!before) {
        const flat = this.calm || !this.fitted || root.querySelector(".paint-surface") !== null || event.pointerType === "touch" || isUi(event);
        return flat ? tilt(0, 0) : tilt(point.x / this.box.width, point.y / this.box.height);
      }
      const old = pointers.size > 1 ? middle() : null;
      pointers.set(event.pointerId, point);
      if (old) {
        const now = middle(), zoom = clamp((this.view.zoom * now.distance) / old.distance, this.minZoom, MAX_ZOOM), ratio = zoom / this.view.zoom;
        return this.go({ zoom, x: now.x - (old.x - this.view.x) * ratio, y: now.y - (old.y - this.view.y) * ratio }, true);
      }
      const elapsed = Math.max(1, event.timeStamp - moved), limit = this.limit(this.view.zoom);
      moved = event.timeStamp;
      const drag = { x: point.x - before.x, y: point.y - before.y };
      speed = { x: speed.x * 0.6 + (drag.x / elapsed) * 0.4, y: speed.y * 0.6 + (drag.y / elapsed) * 0.4 };
      // past the edge the picture resists, and springs back on release
      const x = this.view.x + drag.x * (Math.abs(this.view.x - this.rest.x) > limit.x ? 0.35 : 1), y = this.view.y + drag.y * (Math.abs(this.view.y - this.rest.y) > limit.y ? 0.35 : 1);
      this.view = this.goal = { ...this.view, x, y };
      this.apply();
    }, on);
    const release = (event: PointerEvent) => {
      if (!pointers.delete(event.pointerId) || pointers.size) return;
      delete root.dataset.dragging;
      const glide = event.timeStamp - moved < 60 ? 240 : 0;
      this.go({ ...this.view, x: this.view.x + speed.x * glide, y: this.view.y + speed.y * glide }, false, glide || 90);
    };
    root.addEventListener("pointerup", release, on);
    root.addEventListener("pointercancel", release, on);
    root.addEventListener("pointerleave", () => tilt(0, 0), on);

    const observer = new ResizeObserver(([entry]) => {
      this.box = { width: entry.contentRect.width, height: entry.contentRect.height };
      if (this.fitted) this.fit(true);
      else this.go(this.goal, true);
    });
    observer.observe(root);
    return () => { stop.abort(); observer.disconnect(); cancelAnimationFrame(this.frame); this.frame = 0; this.root = null; };
  }
}

/** A value derived from the viewport; renders only when that value changes. */
export function useView<T extends string | number | boolean>(viewport: Viewport, read: (viewport: Viewport) => T) {
  return useSyncExternalStore(viewport.subscribe, useCallback(() => read(viewport), [viewport, read]));
}
