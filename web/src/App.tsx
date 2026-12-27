import { AnimatePresence, motion, MotionConfig } from "motion/react";
import { lazy, Suspense, useEffect, useRef } from "react";
import { Controls } from "./controls/Controls";
import { Jobs } from "./jobs/Jobs";
import { Library } from "./library/Library";
import { Stage } from "./stage/Stage";
import { useStore } from "./store";
import { Timeline } from "./timeline/Timeline";
import { TopBar } from "./TopBar";

const Scene = lazy(() => import("./scene/Scene").then((module) => ({ default: module.Scene }))); // three.js is large

export function App() {
  const themeId = useStore((s) => s.themeId), calm = useStore((s) => s.calm);
  const stage = useRef<HTMLElement>(null);
  useEffect(() => useStore.getState().init(), []);
  useEffect(() => {
    document.documentElement.dataset.theme = themeId;
    document.documentElement.toggleAttribute("data-calm", calm);
  }, [themeId, calm]);
  return (
    <MotionConfig reducedMotion={calm ? "always" : "never"}>
      <Suspense><Scene stage={stage} /></Suspense>
      <div className="shell">
        <TopBar />
        <aside className="zone-left" aria-label="Faces and media"><Library /></aside>
        <main className="zone-stage" ref={stage}><Stage /></main>
        <aside className="zone-right" aria-label="Models and settings"><Controls /><Jobs /></aside>
        <footer className="zone-timeline"><Timeline /></footer>
      </div>
      <Toasts />
    </MotionConfig>
  );
}

function Toasts() {
  const toasts = useStore((s) => s.toasts), dismiss = useStore((s) => s.dismissToast);
  return (
    <div className="toasts" role="status" aria-live="polite">
      <AnimatePresence>
        {toasts.map((toast) => (
          <motion.button key={toast.id} type="button" layout className={`toast toast-${toast.kind}`} title="Dismiss"
            initial={{ opacity: 0, y: 30, rotateX: -50 }} animate={{ opacity: 1, y: 0, rotateX: 0 }} exit={{ opacity: 0, scale: 0.9 }}
            onClick={() => dismiss(toast.id)}>
            <span aria-hidden>{{ info: "💡", success: "✨", error: "⚠️" }[toast.kind]}</span> {toast.text}
          </motion.button>
        ))}
      </AnimatePresence>
    </div>
  );
}
