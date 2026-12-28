import { useEffect, useRef } from "react";

type Entry = { id: number; onPop: () => void };

const stack: Entry[] = [];
let nextId = 1;
let installed = false;
let ignoring = 0;

function onPopState() {
  if (ignoring > 0) {
    ignoring--;
    return;
  }
  const top = stack.pop();
  if (top) top.onPop();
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
    ensureInstalled();
    const id = nextId++;
    const entry: Entry = { id, onPop: () => closeRef.current() };
    stack.push(entry);
    window.history.pushState({ ...(window.history.state ?? {}), recastBack: id }, "");

    return () => {
      const index = stack.findIndex((item) => item.id === id);
      if (index === -1) return; // already closed via popstate
      stack.splice(index, 1);
      if (window.history.state?.recastBack === id) {
        ignoring++;
        window.history.back();
        window.setTimeout(() => {
          if (ignoring > 0) ignoring = 0;
        }, 120);
      }
    };
  }, [active]);
}

/** Push a reversible step (like stepping into a shared folder) onto the shared back stack. */
export function pushBackStep(onPop: () => void): () => void {
  ensureInstalled();
  const id = nextId++;
  stack.push({ id, onPop });
  window.history.pushState({ ...(window.history.state ?? {}), recastBack: id }, "");

  return () => {
    const index = stack.findIndex((item) => item.id === id);
    if (index === -1) return;
    stack.splice(index, 1);
    if (window.history.state?.recastBack === id) {
      ignoring++;
      window.history.back();
      window.setTimeout(() => {
        if (ignoring > 0) ignoring = 0;
      }, 120);
    }
  };
}
