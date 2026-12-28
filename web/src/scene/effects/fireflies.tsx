// Fireflies: enchanted 3D dusk meadow with Lissajous drift, DOF bokeh, and rising pollen dust.
import { useFrame } from "@react-three/fiber";
import { useEffect, useMemo } from "react";
import * as THREE from "three";
import {
  applyThemeUniforms,
  mulberry32,
  pointScale,
  strengthAlpha,
  type EffectProps,
} from "../shared";

const FIREFLY_COUNT = 164;
const POLLEN_COUNT = 260;

const fireflyVertex = /* glsl */ `
  attribute vec4 aOrbit; // x: freqX, y: freqY, z: amp, w: phase
  attribute vec3 aStyle; // x: size, y: pulseRate, z: heatSeed

  uniform float uTime;
  uniform float uPixels;
  uniform float uRun;
  uniform float uProg;
  uniform vec2 uPointer;

  varying float vPulse;
  varying float vBlur;
  varying float vHeat;

  void main() {
    float t = uTime * (1.0 + uRun * (0.55 + uProg * 0.95));
    float ph = aOrbit.w * 6.28318;

    // Gentle wandering 3D Lissajous loops.
    vec3 p = position;
    p.x += sin(t * aOrbit.x + ph) * aOrbit.z * 1.45 + cos(t * 0.31 + ph * 1.7) * 0.9;
    p.y += cos(t * aOrbit.y + ph * 1.3) * aOrbit.z * 0.92 + sin(t * 0.42 + ph * 0.7) * 0.65;
    p.z += sin(t * (aOrbit.x * 0.7 + 0.14) + ph * 2.1) * aOrbit.z * 1.15;

    // While a job runs, fireflies spiral gracefully inward toward center stage.
    if (uRun > 0.01) {
      float pull = uRun * (0.28 + uProg * 0.48);
      float angle = t * (0.45 + uProg * 0.95) + ph;
      float r = max(1.1, length(p.xy) * (1.0 - pull));
      vec2 spiral = vec2(cos(angle), sin(angle)) * r * vec2(1.15, 0.78);
      p.xy = mix(p.xy, spiral, pull);
      p.z = mix(p.z, sin(angle * 0.7) * 4.5, pull * 0.6);
    }

    // Parallax drift with pointer scaled by depth.
    float depthFactor = clamp((p.z + 18.0) / 30.0, 0.0, 1.0);
    p.x += uPointer.x * (0.6 + depthFactor * 2.8);
    p.y -= uPointer.y * (0.4 + depthFactor * 1.8);

    // Organic bioluminescent pulse: slow warm glow with soft breath linger.
    float pFreq = aStyle.y * (1.0 + uRun * (0.6 + uProg * 1.2));
    float wave = sin(uTime * pFreq + ph * 2.4) * 0.5 + 0.5;
    vPulse = 0.28 + 0.72 * pow(wave, 1.75) + uRun * uProg * 0.28;
    vHeat = aStyle.z;

    vec4 mvPos = modelViewMatrix * vec4(p, 1.0);
    gl_Position = projectionMatrix * mvPos;

    // True depth-of-field bokeh: sharp at z ≈ 0 (-mvPos.z ≈ 30), dreamy discs near/far.
    float distFromFocus = abs(-mvPos.z - 30.0) / 14.0;
    vBlur = clamp(distFromFocus, 0.0, 1.0);

    float bokehScale = mix(1.25, 2.75, vBlur);
    float baseSize = aStyle.x * bokehScale * (0.95 + vPulse * 0.48);
    gl_PointSize = clamp(baseSize * uPixels * (46.0 / max(10.0, -mvPos.z)), 3.2, 68.0);
  }
`;

const fireflyFragment = /* glsl */ `
  uniform float uOpacity;
  uniform float uAdditive;
  uniform vec3 uAccent;
  uniform vec3 uHot;

  varying float vPulse;
  varying float vBlur;
  varying float vHeat;

  void main() {
    float d = length(gl_PointCoord - 0.5) * 2.0; // 0 center .. 1 edge
    if (d > 1.0) discard;

    // Sharp glowing heart when in focus, soft diffused lens bokeh disc when out of focus.
    float sharpCore = exp(-d * d * 18.0);
    float midGlow = exp(-d * d * 4.5);
    float bokehDisc = smoothstep(1.0, 0.66, d) * (0.58 + 0.36 * smoothstep(0.45, 0.82, d) * (1.0 - smoothstep(0.82, 1.0, d)));

    float shape = mix(sharpCore * 0.9 + midGlow * 0.52, bokehDisc * 0.56 + midGlow * 0.25, vBlur);
    float coreMix = clamp(mix(sharpCore * 0.95, 0.45, vBlur) + vHeat * 0.35, 0.0, 1.0);

    vec3 col;
    float alpha;
    if (uAdditive > 0.5) {
      col = mix(uAccent, uHot * 1.25, coreMix);
      alpha = shape * vPulse * mix(0.95, 0.5, vBlur) * uOpacity;
    } else {
      // Jewel-like glowing orbs with rich accent rim on light backgrounds.
      col = mix(uAccent * 0.78, uHot * 1.02, coreMix * 0.9);
      float rim = smoothstep(0.98, 0.58, d);
      alpha = mix(rim * 0.72 + sharpCore * 0.35, bokehDisc * 0.45, vBlur) * vPulse * uOpacity;
    }

    if (alpha < 0.008) discard;
    gl_FragColor = vec4(col, alpha);
    #include <colorspace_fragment>
  }
`;

const pollenVertex = /* glsl */ `
  attribute vec3 aSeed; // x: speed, y: phase, z: size
  uniform float uTime;
  uniform float uPixels;
  uniform vec2 uPointer;

  varying float vFade;

  void main() {
    vec3 p = position;
    float ph = aSeed.y * 6.28318;
    p.y = mod(p.y + uTime * aSeed.x + 15.0, 30.0) - 15.0;
    p.x += sin(uTime * 0.32 + ph) * 1.1 + uPointer.x * 0.75;
    p.z += cos(uTime * 0.26 + ph * 1.4) * 0.9;
    p.y -= uPointer.y * 0.5;

    vFade = 0.35 + 0.65 * (0.5 + 0.5 * sin(uTime * 1.1 + ph * 4.0));
    vec4 mvPos = modelViewMatrix * vec4(p, 1.0);
    gl_Position = projectionMatrix * mvPos;
    gl_PointSize = clamp(aSeed.z * uPixels * (32.0 / max(10.0, -mvPos.z)), 1.2, 10.0);
  }
`;

const pollenFragment = /* glsl */ `
  uniform float uOpacity;
  uniform float uAdditive;
  uniform vec3 uAccent;
  uniform vec3 uHot;

  varying float vFade;

  void main() {
    float d = length(gl_PointCoord - 0.5);
    float s = smoothstep(0.5, 0.05, d);
    s = s * s;
    vec3 col = mix(uAccent, uHot, 0.4);
    if (uAdditive < 0.5) col *= 0.7;
    float alpha = s * vFade * uOpacity * 0.38;
    if (alpha < 0.008) discard;
    gl_FragColor = vec4(col, alpha);
    #include <colorspace_fragment>
  }
`;

export default function FirefliesEffect({ env, fade, version }: EffectProps) {
  const resources = useMemo(() => {
    const rand = mulberry32(6151);

    const ffGeo = new THREE.BufferGeometry();
    const pos = new Float32Array(FIREFLY_COUNT * 3);
    const orbit = new Float32Array(FIREFLY_COUNT * 4);
    const style = new Float32Array(FIREFLY_COUNT * 3);

    for (let i = 0; i < FIREFLY_COUNT; i++) {
      // Spread softly across wide dusk meadow with rich depth strata.
      const x = (rand() * 2 - 1) * (rand() < 0.4 ? 11 : 22);
      const y = (rand() * 2 - 1) * (rand() < 0.4 ? 7 : 12);
      const z = -16 + rand() * 28;
      pos[i * 3] = x;
      pos[i * 3 + 1] = y;
      pos[i * 3 + 2] = z;

      orbit[i * 4] = 0.22 + rand() * 0.48;
      orbit[i * 4 + 1] = 0.18 + rand() * 0.44;
      orbit[i * 4 + 2] = 0.8 + rand() * 1.9;
      orbit[i * 4 + 3] = rand();

      style[i * 3] = 3.8 + rand() * 4.8;
      style[i * 3 + 1] = 0.75 + rand() * 1.65;
      style[i * 3 + 2] = rand();
    }

    ffGeo.setAttribute("position", new THREE.BufferAttribute(pos, 3));
    ffGeo.setAttribute("aOrbit", new THREE.BufferAttribute(orbit, 4));
    ffGeo.setAttribute("aStyle", new THREE.BufferAttribute(style, 3));

    const ffMat = new THREE.ShaderMaterial({
      vertexShader: fireflyVertex,
      fragmentShader: fireflyFragment,
      transparent: true,
      depthWrite: false,
      uniforms: {
        uTime: { value: 0 },
        uPixels: { value: 1 },
        uRun: { value: 0 },
        uProg: { value: 0 },
        uPointer: { value: new THREE.Vector2() },
        uOpacity: { value: 1 },
        uAdditive: { value: 1 },
        uAccent: { value: new THREE.Color() },
        uHot: { value: new THREE.Color() },
      },
    });

    const pGeo = new THREE.BufferGeometry();
    const pPos = new Float32Array(POLLEN_COUNT * 3);
    const pSeed = new Float32Array(POLLEN_COUNT * 3);
    for (let i = 0; i < POLLEN_COUNT; i++) {
      pPos[i * 3] = (rand() * 2 - 1) * 24;
      pPos[i * 3 + 1] = (rand() * 2 - 1) * 15;
      pPos[i * 3 + 2] = -15 + rand() * 25;

      pSeed[i * 3] = 0.25 + rand() * 0.75;
      pSeed[i * 3 + 1] = rand();
      pSeed[i * 3 + 2] = 0.9 + rand() * 1.8;
    }
    pGeo.setAttribute("position", new THREE.BufferAttribute(pPos, 3));
    pGeo.setAttribute("aSeed", new THREE.BufferAttribute(pSeed, 3));

    const pMat = new THREE.ShaderMaterial({
      vertexShader: pollenVertex,
      fragmentShader: pollenFragment,
      transparent: true,
      depthWrite: false,
      uniforms: {
        uTime: { value: 0 },
        uPixels: { value: 1 },
        uPointer: { value: new THREE.Vector2() },
        uOpacity: { value: 1 },
        uAdditive: { value: 1 },
        uAccent: { value: new THREE.Color() },
        uHot: { value: new THREE.Color() },
      },
    });

    return { ffGeo, ffMat, pGeo, pMat };
  }, []);

  useEffect(() => {
    return () => {
      resources.ffGeo.dispose();
      resources.ffMat.dispose();
      resources.pGeo.dispose();
      resources.pMat.dispose();
    };
  }, [resources]);

  useEffect(() => {
    const e = env.current;
    applyThemeUniforms(resources.ffMat, e);
    applyThemeUniforms(resources.pMat, e);
  }, [env, version, resources]);

  useFrame(() => {
    const e = env.current;
    const f = fade.current;
    const additive = e.look.additive;
    const strength = strengthAlpha(e.strength, additive);
    const run = e.running ? 1 : 0;
    const px = e.calm ? 0 : e.smoothPointer.x;
    const py = e.calm ? 0 : e.smoothPointer.y;

    applyThemeUniforms(resources.ffMat, e);
    applyThemeUniforms(resources.pMat, e);

    const ffU = resources.ffMat.uniforms;
    ffU.uTime.value = e.time;
    ffU.uRun.value = run;
    ffU.uProg.value = e.progress;
    ffU.uPointer.value.set(px, py);
    ffU.uPixels.value = pointScale(e, 3.15);
    ffU.uOpacity.value = f * strength * (additive ? 1.0 : 0.94);

    const pU = resources.pMat.uniforms;
    pU.uTime.value = e.time;
    pU.uPointer.value.set(px, py);
    pU.uPixels.value = pointScale(e, 1.35);
    pU.uOpacity.value = f * strength * (additive ? 0.72 : 0.54);
  });

  return (
    <group>
      <points
        geometry={resources.pGeo}
        material={resources.pMat}
        frustumCulled={false}
      />
      <points
        geometry={resources.ffGeo}
        material={resources.ffMat}
        frustumCulled={false}
      />
    </group>
  );
}
