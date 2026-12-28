// Shared contract and tiny helpers for all 16 3D background effects.
// Camera sits at [0, 0, 30], fov 40°. At z = 0, visible height ≈ 21.84 world units
// (width ≈ 38.8 at 16:9, ≈ 10.7 at 420x860). Keep effects centered around stage or full-viewport.
import type { RefObject } from "react";
import * as THREE from "three";
import type { SceneStyle } from "../theme/themes";

export type StageRect = {
  /** Center of the stage area in world units at z = 0. */
  x: number;
  y: number;
  /** Size of the stage area in world units at z = 0. */
  width: number;
  height: number;
  /** Suggested unit scale matching the original glass mask sizing. */
  scale: number;
  /** True when the stage element exists and has non-zero bounds. */
  valid: boolean;
};

export type SceneEnv = {
  /** Accumulated effect time in seconds, scaled by prefs.effectSpeed. Frozen when calm is true. */
  time: number;
  /** Per-frame delta scaled by prefs.effectSpeed (clamped <= 0.05). 0 when calm is true. */
  step: number;
  /** Raw wall delta clamped <= 0.05. 0 when calm is true. */
  rawStep: number;
  /** Normalized pointer (-1..1, x right, y down). */
  pointer: { x: number; y: number };
  /** Damped pointer (-1..1, x right, y down). */
  smoothPointer: { x: number; y: number };
  /** Stage bounds in world units at z = 0, updated in place every frame. */
  stage: StageRect;
  /** Full canvas viewport in world units at z = 0, updated in place every frame. */
  viewport: { width: number; height: number };
  /** Effective strength: userStrength * (quiet ? 0.4 : 1). Range ~0.1 to 2. */
  strength: number;
  /** Raw prefs.effectStrength (0.25 to 2, 1 is normal). */
  userStrength: number;
  /** Raw prefs.effectSpeed (0.25 to 2, 1 is normal). */
  speed: number;
  /** True when media is on the stage and no job is running (effects stay ~40% quieter). */
  quiet: boolean;
  /** True when reduced motion / calm mode is enabled. Show a crisp still frame. */
  calm: boolean;
  /** True while a face-swap job is running. Every effect must visibly respond to job progress. */
  running: boolean;
  /** Current job progress 0..1 (0 when idle). */
  progress: number;
  /** True while waiting on preview, face detection, or upload. */
  waiting: boolean;
  /** Current theme's scene config (accent, hot, additive, scatter, pointSize). */
  look: SceneStyle;
  /** Pre-parsed linear THREE.Color for look.accent (mutated in place, never reallocated). */
  accent: THREE.Color;
  /** Pre-parsed linear THREE.Color for look.hot (mutated in place, never reallocated). */
  hot: THREE.Color;
  /** AdditiveBlending for dark themes, NormalBlending for light themes. */
  blending: THREE.Blending;
  /** Current pixel ratio used by the renderer. */
  dpr: number;
  /** Viewport aspect ratio (width / height). */
  aspect: number;
};

export type EffectProps = {
  env: RefObject<SceneEnv>;
  /** Cross-fade envelope 0..1 managed by Scene.tsx. Multiply all material opacity by this. */
  fade: RefObject<number>;
  /** Increments on theme/strength/calm/size/job changes so effects can sync blending & redraw. */
  version: number;
};

/** Fast deterministic PRNG (Mulberry32) so calm frames and layouts are reproducible. */
export function mulberry32(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/** Smoothly move `node` toward the stage center (or immediately when calm). */
export function followStage(node: THREE.Object3D, env: SceneEnv, lerpRate = 3, mixToCenter = 0.7) {
  const tx = env.stage.valid ? env.stage.x * mixToCenter : 0;
  const ty = env.stage.valid ? env.stage.y * mixToCenter : 0;
  if (env.calm) {
    node.position.x = tx;
    node.position.y = ty;
    return;
  }
  const ease = 1 - Math.exp(-env.rawStep * lerpRate);
  node.position.x += (tx - node.position.x) * ease;
  node.position.y += (ty - node.position.y) * ease;
}

/** Update theme colors and blending mode on a ShaderMaterial without reallocating uniforms. */
export function applyThemeUniforms(material: THREE.ShaderMaterial, env: SceneEnv) {
  if (material.uniforms.uAccent) material.uniforms.uAccent.value.copy(env.accent);
  if (material.uniforms.uHot) material.uniforms.uHot.value.copy(env.hot);
  if (material.uniforms.uAdditive) material.uniforms.uAdditive.value = env.look.additive ? 1 : 0;
  if (material.uniforms.uPointSize) material.uniforms.uPointSize.value = env.look.pointSize;
  if (material.blending !== env.blending) {
    material.blending = env.blending;
    material.needsUpdate = true;
  }
}

/** Soft opacity multiplier mapped from env.strength (0.1..2.0) so high strength looks rich, not blown out. */
export function strengthAlpha(strength: number, additive: boolean): number {
  const clamped = Math.max(0.05, Math.min(2.0, strength));
  if (clamped <= 1) return clamped;
  return 1 + (clamped - 1) * (additive ? 0.5 : 0.35);
}

/** Shared compact GLSL hash + simplex-ish noise helpers. */
export const GLSL_HASH = /* glsl */ `
  float hash11(float p) {
    p = fract(p * 0.1031);
    p *= p + 33.33;
    p *= p + p;
    return fract(p);
  }
  float hash21(vec2 p) {
    vec3 p3 = fract(vec3(p.xyx) * 0.1031);
    p3 += dot(p3, p3.yzx + 33.33);
    return fract((p3.x + p3.y) * p3.z);
  }
  float vnoise(vec2 p) {
    vec2 i = floor(p);
    vec2 f = fract(p);
    vec2 u = f * f * (3.0 - 2.0 * f);
    return mix(
      mix(hash21(i), hash21(i + vec2(1.0, 0.0)), u.x),
      mix(hash21(i + vec2(0.0, 1.0)), hash21(i + vec2(1.0, 1.0)), u.x),
      u.y
    );
  }
`;

/** Keep a particle's gl_PointSize crisp across DPR and viewport scale. */
export function pointScale(env: SceneEnv, base = 1): number {
  return Math.max(0.6, env.dpr) * env.look.pointSize * base * (0.75 + Math.min(env.strength, 1.8) * 0.25);
}
