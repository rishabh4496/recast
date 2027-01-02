// The living 3D scene behind the whole app. One Canvas hosts all 16 lazy-loaded effects,
// cross-fading smoothly without blank frames or context leaks.
import { Canvas, useFrame, useThree } from "@react-three/fiber";
import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ComponentType, type RefObject } from "react";
import * as THREE from "three";
import type { EffectId } from "../effects/effects";
import { useStore } from "../store";
import { themes } from "../theme/themes";
import type { EffectProps, SceneEnv } from "./shared";

const EFFECTS: Record<EffectId, React.LazyExoticComponent<ComponentType<EffectProps>>> = {
  mask: lazy(() => import("./effects/mask")),
  galaxy: lazy(() => import("./effects/galaxy")),
  helix: lazy(() => import("./effects/helix")),
  rain: lazy(() => import("./effects/rain")),
  warp: lazy(() => import("./effects/warp")),
  waves: lazy(() => import("./effects/waves")),
  fireflies: lazy(() => import("./effects/fireflies")),
  tunnel: lazy(() => import("./effects/tunnel")),
  ribbons: lazy(() => import("./effects/ribbons")),
  crystals: lazy(() => import("./effects/crystals")),
  blob: lazy(() => import("./effects/blob")),
  blackhole: lazy(() => import("./effects/blackhole")),
  lanterns: lazy(() => import("./effects/lanterns")),
  swarm: lazy(() => import("./effects/swarm")),
  cubes: lazy(() => import("./effects/cubes")),
  fireworks: lazy(() => import("./effects/fireworks")),
};

const FADE_SECONDS = 0.55;
const pointer = { x: 0, y: 0 };

type Slot = { key: number; id: EffectId; role: "in" | "out" | "loading"; ready: boolean; fade: RefObject<number> };

function makeEnv(look = themes[0].scene): SceneEnv {
  return {
    time: 0, step: 0, rawStep: 0,
    pointer: { x: 0, y: 0 }, smoothPointer: { x: 0, y: 0 },
    stage: { x: 0, y: 0, width: 20, height: 15, scale: 1, valid: false },
    viewport: { width: 38.8, height: 21.84 },
    strength: 1, userStrength: 1, speed: 1, quiet: false, calm: false,
    running: false, progress: 0, waiting: false,
    look,
    accent: new THREE.Color(look.accent),
    hot: new THREE.Color(look.hot),
    blending: look.additive ? THREE.AdditiveBlending : THREE.NormalBlending,
    dpr: 1, aspect: 16 / 9,
  };
}

function ReadySignal({ slotKey, onReady }: { slotKey: number; onReady: (key: number) => void }) {
  useLayoutEffect(() => { onReady(slotKey); }, [slotKey, onReady]);
  return null;
}

function SceneHost({ stage, hidden }: { stage: RefObject<HTMLElement | null>; hidden: boolean }) {
  const themeId = useStore((s) => s.themeId);
  const calm = useStore((s) => s.calm);
  const effectId = useStore((s) => s.prefs.effect);
  const effectSpeed = useStore((s) => s.prefs.effectSpeed);
  const effectStrength = useStore((s) => s.prefs.effectStrength);
  const hasMedia = useStore((s) => s.targetId !== null || s.viewing !== null);
  const waiting = useStore((s) => s.preview.loading || s.scrubbing || s.findingFaces || s.uploading !== null);
  const busy = useStore((s) => s.jobs.some((job) => job.state === "running"));
  const { size, viewport, gl, invalidate, advance } = useThree();
  const busyFramePainted = useRef(false);

  const look = useMemo(() => themes.find((theme) => theme.id === themeId)!.scene, [themeId]);
  const envRef = useRef<SceneEnv>(makeEnv(look));
  const nextKey = useRef(1);
  const [slots, setSlots] = useState<Slot[]>(() => [
    { key: nextKey.current++, id: effectId, role: "in", ready: false, fade: { current: calm || busy ? 1 : 0 } },
  ]);
  const slotsRef = useRef(slots);
  slotsRef.current = slots;
  const [version, setVersion] = useState(0);

  // Asking for the stage's place makes the browser lay the page out, so ask now and then, not in every picture.
  const measured = useRef<{ at: number; box?: DOMRect }>({ at: 0 });

  // Sync discrete state into env synchronously so calm frames render accurately on demand.
  const syncEnv = useCallback(() => {
    const env = envRef.current;
    const running = busy ? useStore.getState().jobs.find((job) => job.state === "running") : null;
    const quiet = hasMedia && !busy;
    env.look = look;
    env.accent.set(look.accent);
    env.hot.set(look.hot);
    env.blending = look.additive ? THREE.AdditiveBlending : THREE.NormalBlending;
    env.calm = calm;
    env.running = busy;
    env.progress = running?.progress ?? 0;
    env.waiting = waiting;
    env.quiet = quiet;
    env.speed = effectSpeed;
    env.userStrength = effectStrength;
    env.strength = effectStrength * (quiet ? 0.4 : 1);
    env.viewport.width = viewport.width;
    env.viewport.height = viewport.height;
    env.aspect = size.width / Math.max(1, size.height);
    env.dpr = gl.getPixelRatio();

    const now = performance.now();
    if (!measured.current.box || now - measured.current.at > 250) measured.current = { at: now, box: stage.current?.getBoundingClientRect() };
    const box = measured.current.box;
    if (box && box.width > 0 && box.height > 0 && size.width > 0 && size.height > 0) {
      const unit = viewport.width / size.width;
      env.stage.x = (box.left + box.width / 2 - size.width / 2) * unit;
      env.stage.y = -(box.top + box.height / 2 - size.height / 2) * unit;
      env.stage.width = box.width * unit;
      env.stage.height = box.height * unit;
      env.stage.scale = (Math.min(box.height, box.width * 1.15) * unit) / (quiet ? 17 : 23);
      env.stage.valid = true;
    } else {
      env.stage.valid = false;
      env.stage.x = 0; env.stage.y = 0;
      env.stage.width = viewport.width * 0.6;
      env.stage.height = viewport.height * 0.7;
      env.stage.scale = Math.min(viewport.height, viewport.width * 1.15) / 23;
    }
  }, [look, calm, hasMedia, waiting, busy, effectSpeed, effectStrength, viewport, size, gl, stage]);

  // A running render gets one manually advanced frame to paint its initial state. Later invalidations
  // are ignored until the job ends, leaving the engine alone with the graphics card.
  const paint = useCallback(() => {
    if (busy) {
      if (typeof document !== "undefined" && document.hidden) return;
      if (!busyFramePainted.current) advance(0, false);
      return;
    }
    busyFramePainted.current = false;
    invalidate();
  }, [busy, advance, invalidate]);

  // Switch active effect without dropping the previous one until the new lazy chunk mounts.
  useEffect(() => {
    busyFramePainted.current = false;
    setSlots((prev) => {
      const current = prev.find((slot) => slot.role === "in" || slot.role === "loading");
      if (current && current.id === effectId) return prev;
      const keep = prev.filter((slot) => slot.ready && slot.role !== "out");
      const fresh: Slot = {
        key: nextKey.current++, id: effectId, role: "loading", ready: false,
        fade: { current: calm || busy ? 1 : 0 },
      };
      if (keep.length === 0) return [fresh];
      // Keep the most recent ready slot visible while the new chunk loads.
      const latest = keep[keep.length - 1];
      return [...prev.filter((slot) => slot.key === latest.key), fresh];
    });
  }, [effectId, calm, busy]);

  const handleReady = useCallback((key: number) => {
    setSlots((prev) => {
      const target = prev.find((slot) => slot.key === key);
      if (!target || target.ready) return prev;
      if (calm || busy) {
        target.fade.current = 1;
        return [{ ...target, role: "in", ready: true }];
      }
      return prev
        .filter((slot) => slot.key === key || slot.ready)
        .map((slot) => slot.key === key ? { ...slot, role: "in", ready: true } : { ...slot, role: "out" });
    });
    setVersion((v) => v + 1);
    paint();
  }, [calm, busy, paint]);

  // Re-sync and force a redraw whenever visual inputs change (vital for calm / demand mode).
  useEffect(() => {
    if (hidden) return;
    syncEnv();
    setVersion((v) => v + 1);
    paint();
    if (busy) return;
    const raf = requestAnimationFrame(paint);
    return () => cancelAnimationFrame(raf);
  }, [syncEnv, paint, busy, hidden, effectId]);

  useFrame((_, delta) => {
    syncEnv();
    if (busy) {
      if (slotsRef.current.some((slot) => slot.ready)) {
        busyFramePainted.current = true;
      }
      return;
    }
    const env = envRef.current;
    const rawStep = calm ? 0 : Math.min(delta, 0.05);
    env.rawStep = rawStep;
    env.step = rawStep * env.speed;
    if (!calm) env.time += env.step;
    env.pointer.x = pointer.x;
    env.pointer.y = pointer.y;
    if (calm) {
      env.smoothPointer.x = 0;
      env.smoothPointer.y = 0;
    } else {
      const ease = 1 - Math.exp(-rawStep * 4.5);
      env.smoothPointer.x += (pointer.x - env.smoothPointer.x) * ease;
      env.smoothPointer.y += (pointer.y - env.smoothPointer.y) * ease;
    }

    const active = slotsRef.current;
    let shouldPrune = false;
    for (const slot of active) {
      if (calm) {
        if (slot.role === "in") slot.fade.current = 1;
        else if (slot.role === "out") { slot.fade.current = 0; shouldPrune = true; }
        continue;
      }
      if (slot.role === "in") {
        slot.fade.current = Math.min(1, slot.fade.current + rawStep / FADE_SECONDS);
      } else if (slot.role === "out") {
        slot.fade.current = Math.max(0, slot.fade.current - rawStep / FADE_SECONDS);
        if (slot.fade.current <= 0.001) shouldPrune = true;
      }
    }
    if (shouldPrune) {
      setSlots((prev) => prev.filter((slot) => slot.role !== "out" || slot.fade.current > 0.001));
    }
  });

  return (
    <>
      {slots.map((slot) => {
        const Component = EFFECTS[slot.id];
        return (
          <Suspense key={slot.key} fallback={null}>
            <Component env={envRef} fade={slot.fade} version={version} />
            <ReadySignal slotKey={slot.key} onReady={handleReady} />
          </Suspense>
        );
      })}
    </>
  );
}

/** Move the background at a capped frame rate (30 fps idle, 20 fps while media is open or a job runs). At the screen's
    full rate every blurred panel over it is made again each time, which wastes GPU power and slows the timeline. */
function SlowFrames({ rate }: { rate: number }) {
  const invalidate = useThree((s) => s.invalidate);
  useEffect(() => {
    const timer = setInterval(() => invalidate(), 1000 / rate);
    return () => clearInterval(timer);
  }, [rate, invalidate]);
  return null;
}

export function Scene({ stage }: { stage: RefObject<HTMLElement | null> }) {
  const calm = useStore((s) => s.calm);
  const previewBusy = useStore((s) => s.preview.loading || s.scrubbing);
  const busy = useStore((s) => s.jobs.some((job) => job.state === "running")); // leave the graphics card to the engine
  const working = useStore((s) => s.targetId !== null || s.viewing !== null) || busy;
  const [hidden, setHidden] = useState(document.hidden);
  useEffect(() => {
    const move = (event: PointerEvent) => {
      pointer.x = (event.clientX / innerWidth) * 2 - 1;
      pointer.y = (event.clientY / innerHeight) * 2 - 1;
    };
    const visibility = () => setHidden(document.hidden);
    addEventListener("pointermove", move, { passive: true });
    document.addEventListener("visibilitychange", visibility);
    return () => {
      removeEventListener("pointermove", move);
      document.removeEventListener("visibilitychange", visibility);
    };
  }, []);
  return (
    <div className="scene" aria-hidden>
      <Canvas
        dpr={busy ? 1 : [1, 1.5]}
        frameloop={hidden || busy ? "never" : "demand"}
        camera={{ position: [0, 0, 30], fov: 40 }}
        gl={{ antialias: false, powerPreference: "low-power" }}
      >
        <SceneHost stage={stage} hidden={hidden} />
        {!calm && !hidden && !previewBusy && !busy && <SlowFrames rate={working ? 20 : 30} />}
      </Canvas>
    </div>
  );
}
