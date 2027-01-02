import { useEffect, useRef } from "react";

type Entry = { id: number; onPop: () => void };

// Overlays and steps that are open, bottom to top.
const stack: Entry[] = [];
// History entries this module pushed that the browser still holds, bottom to top.
// An entry whose overlay has closed stays here until it can be taken off the history.
const pushed: number[] = [];
// New entries opened while an async history.back() is still in flight; flushed once ignoring returns to 0.
const pendingPushes: number[] = [];
let nextId = 1;
let installed = false;
let ignoring = 0;
let ignoreTimer: number | null = null;

function clearIgnoreTimer() {
  if (ignoreTimer !== null) {
    window.clearTimeout(ignoreTimer);
    ignoreTimer = null;
  }
}

function flushPendingPushes() {
  while (pendingPushes.length) {
    const id = pendingPushes.shift()!;
    if (!stack.some((item) => item.id === id)) continue;
    pushed.push(id);
    window.history.pushState({ ...(window.history.state ?? {}), recastBack: id }, "");
  }
}

function scheduleIgnoreFallback() {
  clearIgnoreTimer();
  // Mobile WebViews can deliver popstate well after 120ms; keep a generous fallback so a dropped event cannot wedge state.
  ignoreTimer = window.setTimeout(() => {
    ignoreTimer = null;
    if (ignoring > 0) ignoring = 0;
    flushPendingPushes();
  }, 1000);
}

function onPopState() {
  if (ignoring > 0) {
    ignoring--;
    if (ignoring === 0) {
      clearIgnoreTimer();
      flushPendingPushes();
    }
    return;
  }
  pushed.pop();
  const top = stack.pop();
  if (top) top.onPop();
  takeOffClosed();
}

/** Take off the history the entries of overlays that have closed, from the top down. Each back() is matched by one ignored popstate. */
function takeOffClosed() {
  while (pushed.length && !stack.some((item) => item.id === pushed[pushed.length - 1])) {
    pushed.pop();
    ignoring++;
    window.history.back();
  }
  if (ignoring > 0) scheduleIgnoreFallback();
}

function enter(id: number, onPop: () => void) {
  ensureInstalled();
  stack.push({ id, onPop });
  if (ignoring > 0) {
    pendingPushes.push(id);
    return;
  }
  pushed.push(id);
  window.history.pushState({ ...(window.history.state ?? {}), recastBack: id }, "");
}

function leave(id: number) {
  const pendingIndex = pendingPushes.indexOf(id);
  if (pendingIndex !== -1) pendingPushes.splice(pendingIndex, 1);
  const index = stack.findIndex((item) => item.id === id);
  if (index === -1) return; // already closed via popstate
  stack.splice(index, 1);
  takeOffClosed();
}

function ensureInstalled() {
  if (installed || typeof window === "undefined") return;
  installed = true;
  window.addEventListener("popstate", onPopState);
}

/** Register an overlay (sheet, viewer) so the system back button closes it first. */
export function useBackClose(active: boolean, onClose: () => void) {
  const closeRef = useRef(onClose);
  closeRef.current = onClose;

  useEffect(() => {
    if (!active) return;
    const id = nextId++;
    enter(id, () => closeRef.current());

    return () => leave(id);
  }, [active]);
}

/** Push a reversible step (like stepping into a shared folder) onto the shared back stack. */
export function pushBackStep(onPop: () => void): () => void {
  const id = nextId++;
  enter(id, onPop);

  return () => leave(id);
}
