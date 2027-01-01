import { AnimatePresence, motion, MotionConfig, MotionGlobalConfig } from "motion/react";
import { Component, lazy, Suspense, useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { Batch } from "./batch/Batch";
import { AuditPage } from "./jobs/AuditPage";
import { Countdown } from "./batch/Countdown";
import { Compare } from "./compare/Compare";
import { Convert } from "./convert/Convert";
import { Editor } from "./editor/Editor";
import { Facesets } from "./facesets/Facesets";
import { Studio } from "./layout/Studio";
import { useWindowSize } from "./layout/useWindowSize";
import { Settings } from "./settings/Settings";
import { isStandaloneMode, runtimeCopy } from "./standalone-copy";
import { useStore } from "./store";
import { TerminalBar } from "./terminal/TerminalBar";
import { TerminalPage } from "./terminal/TerminalPage";
import { TopBar } from "./TopBar";
import { UpdateNotice } from "./UpdateNotice";

const Scene = lazy(() => import("./scene/Scene").then((module) => ({ default: module.Scene }))); // three.js is large

export function App() {
  const themeId = useStore((s) => s.themeId), calm = useStore((s) => s.calm), page = useStore((s) => s.page);
  const copy = runtimeCopy(useStore((s) => isStandaloneMode(s.engine)));
  const [connectionRejected, setConnectionRejected] = useState(false);
  const rendering = useStore((s) => s.jobs.some((job) => job.state === "running"));
  const labels = useStore((s) => s.prefs.labels), textSize = useStore((s) => s.prefs.textSize);
  const room = useWindowSize().width / textSize;
  const stage = useRef<HTMLElement>(null);
  useEffect(() => {
    const rejected = () => setConnectionRejected(true);
    window.addEventListener("recast-unauthorized", rejected);
    return () => window.removeEventListener("recast-unauthorized", rejected);
  }, []);
  useEffect(() => useStore.getState().init(), []);
  useEffect(() => {
    const save = (event: KeyboardEvent) => {
      if (!(event.ctrlKey || event.metaKey) || event.key.toLowerCase() !== "s") return;
      event.preventDefault();
      void useStore.getState().saveProject();
    };
    window.addEventListener("keydown", save);
    return () => window.removeEventListener("keydown", save);
  }, []);
  useLayoutEffect(() => {
    const root = document.documentElement;
    root.dataset.theme = themeId;
    root.toggleAttribute("data-calm", calm);
    root.toggleAttribute("data-labels", labels);
    MotionGlobalConfig.skipAnimations = calm;
  }, [themeId, calm, labels]);
  useLayoutEffect(() => {
    const root = document.documentElement;
    root.toggleAttribute("data-rendering", rendering);
    return () => root.removeAttribute("data-rendering");
  }, [rendering]);
  return (
    <MotionConfig reducedMotion={calm ? "always" : "never"} skipAnimations={calm}>
      {!calm && <Backdrop><Suspense><Scene stage={stage} /></Suspense></Backdrop>}
      <div className="shell" data-room={[2120, 1900, 1800, 1600, 1500, 1400, 1280, 1180, 980, 760].filter((width) => room > width).join(" ")} style={{ "--text": textSize } as CSSProperties}>
        <TopBar />
        {connectionRejected && <p className="connection-rejected" role="alert">{copy.unauthorized}</p>}
        <UpdateNotice />
        {page === "studio" ? <Studio stage={stage} /> : (
          <motion.main key={page} className="page" ref={stage} initial={{ opacity: 0, y: 26, rotateX: -5 }} animate={{ opacity: 1, y: 0, rotateX: 0 }}
            transition={{ duration: 0.4, ease: [0.2, 0.9, 0.25, 1] }}>
            {page === "editor" ? <Editor /> : page === "batch" ? <Batch /> : page === "convert" ? <Convert /> : page === "facesets" ? <Facesets /> : page === "terminal" ? <TerminalPage /> : page === "audit" ? <AuditPage /> : <Settings />}
          </motion.main>
        )}
        <TerminalBar />
      </div>
      <Compare />
      <Countdown />
      <Toasts />
    </MotionConfig>
  );
}

/** Without WebGL, or when an animation breaks, the app goes on without it. */
class Backdrop extends Component<{ children: ReactNode }, { broken: boolean }> {
  state = { broken: false };
  static getDerivedStateFromError() { return { broken: true }; }
  render() { return this.state.broken ? null : this.props.children; }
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
