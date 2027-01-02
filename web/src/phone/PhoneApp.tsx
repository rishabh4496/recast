import { useCallback, useEffect, useRef, useState, type CSSProperties } from "react";
import { api, ApiError } from "../api/client";
import type { Me } from "../api/types";
import { useStore } from "../store";
import { Icon, type IconName } from "../ui/Icons";
import { Button } from "../ui/ui";
import { Countdown } from "../batch/Countdown";
import { bridge, reportDisconnected, reportWorking } from "./bridge";
import { FilesTab } from "./FilesTab";
import { AuditTab } from "./AuditTab";
import { PairScreen, takePairHash, type PairSeed } from "./PairScreen";
import { PhoneLiteToggle } from "./PhoneLiteToggle";
import { UNAUTHORIZED_EVENT } from "./upload";
import "./phone.css";
import { QueueTab } from "./QueueTab";
import { ResultsTab } from "./ResultsTab";
import { SettingsTab } from "./SettingsTab";
import { cancelUpload, SwapTab } from "./SwapTab";

type TabId = "swap" | "files" | "queue" | "results" | "audit" | "settings";

const TABS: { id: TabId; icon: IconName; label: string }[] = [
  { id: "swap", icon: "swap", label: "Swap" },
  { id: "files", icon: "files", label: "Files" },
  { id: "queue", icon: "queue", label: "Queue" },
  { id: "results", icon: "results", label: "Results" },
  { id: "audit", icon: "audit", label: "Audit" },
  { id: "settings", icon: "settings", label: "Settings" },
];

type AuthState =
  | { kind: "checking" }
  | { kind: "offline"; computer?: string }
  | { kind: "pair"; computer?: string }
  | { kind: "ready"; me: Me };

export function PhoneApp() {
  const [seed, setSeed] = useState<PairSeed>(() => takePairHash());
  const [auth, setAuth] = useState<AuthState>({ kind: "checking" });
  const [tab, setTab] = useState<TabId>(location.hash === "#results" ? "results" : "swap");

  // The app's "swap is done" notification leads to #results, also while the page is open.
  useEffect(() => {
    const go = () => { if (location.hash === "#results") setTab("results"); };
    window.addEventListener("hashchange", go);
    return () => window.removeEventListener("hashchange", go);
  }, []);

  const themeId = useStore((s) => s.themeId);
  const calm = useStore((s) => s.calm);
  const setCalm = useStore((s) => s.setCalm);
  const labels = useStore((s) => s.prefs.labels);
  const textSize = useStore((s) => s.prefs.textSize);
  const connected = useStore((s) => s.connected);
  const workingCount = useStore((s) => s.jobs.filter((j) => j.state === "running" || j.state === "queued").length);
  const rendering = useStore((s) => s.jobs.some((job) => job.state === "running"));
  const resultsCount = useStore((s) => s.results.length);
  const toasts = useStore((s) => s.toasts);
  const dismissToast = useStore((s) => s.dismissToast);

  const everConnected = useRef(false);
  if (connected) everConnected.current = true;
  const scrollRef = useRef<HTMLDivElement>(null);

  const checkMe = useCallback(async () => {
    try {
      const me = await api.me();
      if (me.local || me.device) {
        setAuth({ kind: "ready", me });
      } else {
        setAuth({ kind: "pair", computer: me.computer });
      }
    } catch (error) {
      if (error instanceof ApiError && (error.status === 401 || error.status === 403)) {
        setAuth({ kind: "pair" });
      } else {
        setAuth({ kind: "offline" });
      }
    }
  }, []);

  // First check on mount.
  useEffect(() => {
    void checkMe();
  }, [checkMe]);

  // Auto-retry while completely offline on startup.
  useEffect(() => {
    if (auth.kind !== "offline") return;
    const timer = window.setInterval(() => {
      void checkMe();
    }, 3000);
    return () => window.clearInterval(timer);
  }, [auth.kind, checkMe]);

  // Keep store connected while authenticated.
  useEffect(() => {
    if (auth.kind !== "ready") return;
    return useStore.getState().init();
  }, [auth.kind]);

  // A lost connection may mean that this phone was removed on the computer: ask who it is.
  useEffect(() => {
    if (auth.kind !== "ready" || connected) return;
    let active = true;
    const ask = () => api.me().then((me) => {
      if (active && !me.local && !me.device) {
        cancelUpload();
        setAuth({ kind: "pair", computer: me.computer });
      }
    }, () => {});
    const timer = window.setInterval(ask, 3000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [auth.kind, connected]);

  // The Android app has its own screen for pairing, which also gives its background work the new key.
  useEffect(() => {
    if (auth.kind === "pair") reportDisconnected();
  }, [auth.kind]);

  // Any later 401 sends the phone back to the pairing screen without touching client.ts.
  // Uploads go through XMLHttpRequest, not fetch, so upload.ts tells the window about its own 401.
  useEffect(() => {
    if (auth.kind !== "ready") return;
    const unpaired = () => {
      cancelUpload();
      setSeed({ code: "", fp: "" });
      setAuth({ kind: "pair" });
    };
    window.addEventListener(UNAUTHORIZED_EVENT, unpaired);
    const originalFetch = window.fetch.bind(window);
    window.fetch = async (input, init) => {
      const response = await originalFetch(input, init);
      if (response.status === 401) {
        const url = typeof input === "string" ? input : input instanceof URL ? input.pathname : input.url;
        if (url.includes("/api/") && !url.includes("/api/phone/pair") && !url.includes("/api/phone/me")) {
          unpaired();
        }
      }
      return response;
    };
    return () => {
      window.removeEventListener(UNAUTHORIZED_EVENT, unpaired);
      window.fetch = originalFetch;
    };
  }, [auth.kind]);

  // The Android app has sent files that were shared with it. This page did not add them, so it asks for the list.
  useEffect(() => {
    if (auth.kind !== "ready") return;
    const show = async () => {
      try {
        const known = new Set(useStore.getState().targets.map((target) => target.id));
        const added = (await api.targets()).filter((target) => !known.has(target.id));
        if (!added.length) return;
        useStore.getState().acceptTargets(added);
        useStore.getState().selectTarget(added[0].id);
        setTab("swap");
      } catch { /* the list comes with the next connection */ }
    };
    window.addEventListener("recast-shared", show);
    // Opened by sharing: the file is the last one of the list, once that is here.
    const stop = location.hash !== "#shared" ? undefined : useStore.subscribe(({ targets, selectTarget }) => {
      if (!targets.length) return;
      stop?.();
      history.replaceState(null, "", location.pathname + location.search);
      selectTarget(targets[targets.length - 1].id);
    });
    return () => { stop?.(); window.removeEventListener("recast-shared", show); };
  }, [auth.kind]);

  // The Android app shows the progress while something runs. It asks for the count again when it comes back to the front.
  const busyCount = useStore((s) => s.jobs.filter((j) => j.state === "running" || (j.state === "queued" && !s.queue.paused)).length);
  useEffect(() => {
    if (auth.kind !== "ready") return;
    const report = () => { if (!document.hidden) reportWorking(busyCount); };
    reportWorking(busyCount);
    document.addEventListener("visibilitychange", report);
    return () => document.removeEventListener("visibilitychange", report);
  }, [auth.kind, busyCount]);

  // Apply theme, calm mode, labels, and browser theme-color.
  useEffect(() => {
    const root = document.documentElement;
    root.dataset.theme = themeId;
    root.toggleAttribute("data-calm", calm);
    root.toggleAttribute("data-labels", labels);
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) {
      const bg = getComputedStyle(root).getPropertyValue("--bg");
      const match = bg.match(/#[0-9a-fA-F]{6}/g);
      if (match?.length) meta.setAttribute("content", match[match.length - 1]);
    }
    bridge()?.theme?.(getComputedStyle(root).colorScheme.includes("dark"));
  }, [themeId, calm, labels]);

  useEffect(() => {
    const root = document.documentElement;
    root.toggleAttribute("data-rendering", rendering);
    return () => root.removeAttribute("data-rendering");
  }, [rendering]);

  // Scroll back to top smoothly when switching tabs.
  const goTab = (next: TabId) => {
    setTab(next);
    scrollRef.current?.scrollTo({ top: 0, behavior: calm ? "auto" : "smooth" });
  };

  // If the user opened /pair#code=… while not paired, show PairScreen immediately once hash is parsed.
  const showPair = auth.kind === "pair" || (auth.kind === "checking" && Boolean(seed.code));

  return (
    <div className="ph-root" style={{ "--text": textSize } as CSSProperties}>
      {showPair ? (
        <PairScreen
          seed={seed}
          computer={auth.kind === "pair" ? auth.computer : undefined}
          onPaired={() => {
            setSeed({ code: "", fp: "" });
            void checkMe();
          }}
        />
      ) : auth.kind === "checking" ? (
        <main className="ph-splash" role="status" aria-live="polite">
          <span className="ph-pair-logo" aria-hidden>🎭</span>
          <h1>Recast</h1>
          <p>Connecting…</p>
        </main>
      ) : auth.kind === "offline" ? (
        <main className="ph-splash" role="status" aria-live="polite">
          <span className="ph-pair-logo" aria-hidden>📡</span>
          <h1>Looking for your computer…</h1>
          <p>Make sure Recast is running and your phone is on the same Wi-Fi.</p>
          <Button look="soft" emoji="🔄" onClick={() => void checkMe()}>Try again</Button>
        </main>
      ) : (
        <div className="ph-shell">
          <header className="ph-topbar">
            <div className="ph-brand">
              <span aria-hidden>🎭</span>
              <strong>Recast</strong>
            </div>
            <div className="ph-topbar-actions">
              <PhoneLiteToggle enabled={calm} onChange={setCalm} />
              <span className="ph-computer-label">{auth.me.computer}</span>
            </div>
          </header>

          {!connected && everConnected.current && (
            <div className="ph-conn-bar" role="status" aria-live="polite">
              <span className="ph-dot-pulse" aria-hidden />
              <span>Looking for your computer…</span>
            </div>
          )}

          <main ref={scrollRef} className="ph-scroll">
            <div className="ph-zoom" key={tab}>
              {tab === "swap" && (
                <SwapTab onOpenFiles={() => goTab("files")} onOpenQueue={() => goTab("queue")} />
              )}
              {tab === "files" && (
                <FilesTab onOpenSwap={() => goTab("swap")} onOpenResults={() => goTab("results")} />
              )}
              {tab === "queue" && (
                <QueueTab onOpenSwap={() => goTab("swap")} />
              )}
              {tab === "results" && (
                <ResultsTab onOpenSwap={() => goTab("swap")} onOpenQueue={() => goTab("queue")} />
              )}
              {tab === "audit" && <AuditTab />}
              {tab === "settings" && (
                <SettingsTab
                  me={auth.me}
                  onDisconnected={() => {
                    cancelUpload();
                    setSeed({ code: "", fp: "" });
                    setAuth({ kind: "pair" });
                  }}
                />
              )}
            </div>
          </main>

          <nav className="ph-tabbar" aria-label="Main navigation">
            {TABS.map((item) => {
              const active = item.id === tab;
              const badge = item.id === "queue" && workingCount > 0
                ? workingCount
                : item.id === "results" && resultsCount > 0
                  ? resultsCount
                  : 0;
              return (
                <button
                  key={item.id}
                  type="button"
                  className={`ph-tab${active ? " is-active" : ""}`}
                  aria-current={active ? "page" : undefined}
                  aria-label={badge > 0 ? `${item.label}, ${badge > 99 ? "99+" : badge}` : item.label}
                  onClick={() => goTab(item.id)}
                >
                  <span className="ph-tab-icon" aria-hidden>
                    <Icon name={item.icon} size={24} />
                    {badge > 0 && (
                      <b className={`ph-tab-badge${item.id === "queue" ? " is-hot" : ""}`}>
                        {badge > 99 ? "99+" : badge}
                      </b>
                    )}
                  </span>
                  <span className="ph-tab-label">{item.label}</span>
                </button>
              );
            })}
          </nav>
        </div>
      )}

      {/* Toasts */}
      <Countdown />
      <div className="ph-toasts" role="status" aria-live="polite">
        {toasts.map((toast) => (
          <button
            key={toast.id}
            type="button"
            className={`ph-toast ph-toast-${toast.kind}`}
            onClick={() => dismissToast(toast.id)}
          >
            <span aria-hidden>{{ info: "💡", success: "✨", error: "⚠️" }[toast.kind]}</span>
            <span>{toast.text}</span>
          </button>
        ))}
      </div>
    </div>
  );
}
