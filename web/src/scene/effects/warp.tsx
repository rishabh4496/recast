// Warp speed: hyperspace star streaks rushing past the camera in true 3D radial perspective.
import { useFrame } from "@react-three/fiber";
import { useEffect, useMemo, useRef } from "react";
import * as THREE from "three";
import {
  applyThemeUniforms,
  mulberry32,
  pointScale,
  strengthAlpha,
  type EffectProps,
} from "../shared";

const STREAK_COUNT = 520;
const STAR_COUNT = 420;
const TUNNEL_DEPTH = 108;
const Z_FAR = -82;

const streakVertex = /* glsl */ `
  attribute vec4 aStar; // x: angle, y: radius, z: zOffset, w: speed
  attribute vec2 aMisc; // x: width, y: heatSeed

  uniform float uTime;
  uniform float uRun;
  uniform float uProg;
  uniform vec2 uVanish;

  varying vec2 vUv;
  varying float vFade;
  varying float vHeat;
  varying float vDepth01;

  void main() {
    vUv = uv;
    vHeat = aMisc.y;

    float boost = 1.0 + uRun * (1.45 + uProg * 3.6);
    float travel = uTime * aStar.w * 20.0 * boost;
    float zHead = mod(aStar.z + travel, ${TUNNEL_DEPTH.toFixed(1)}) + ${Z_FAR.toFixed(1)};
    float z01 = clamp((zHead - ${Z_FAR.toFixed(1)}) / ${TUNNEL_DEPTH.toFixed(1)}, 0.0, 1.0);
    vDepth01 = z01;

    // Slight gentle roll over time so the starfield feels alive.
    float angle = aStar.x + uTime * 0.035 + uVanish.x * 0.04;
    // Slight inward pull on job boost adds exhilarating tunnel tension.
    float radial = aStar.y * (1.0 - uRun * 0.08 * uProg);
    vec2 dir = vec2(cos(angle), sin(angle));

    // Vanishing point tracks smoothPointer so you steer through hyperspace.
    vec2 xy = dir * radial + uVanish * (1.0 - z01 * 0.85);
    float baseLen = 4.2 + aStar.w * 6.4;
    float streakLen = baseLen * (1.0 + uRun * (1.8 + uProg * 4.4)) * (0.55 + z01 * 1.15);
    float zTail = zHead - streakLen;

    // Build a screen-aligned ribbon perpendicular to the radial streak direction.
    vec2 perp = vec2(-dir.y, dir.x);
    float along = position.y + 0.5; // 0 = tail, 1 = head
    float z = mix(zTail, zHead, along);
    float thick = aMisc.x * (0.72 + along * 0.55) * (1.0 + uRun * 0.35 * uProg);

    vec3 worldPos = vec3(xy + perp * position.x * thick, z);

    // Smooth entry from deep distance and exit near the lens.
    float fadeIn = smoothstep(0.0, 0.14, z01);
    float fadeOut = 1.0 - smoothstep(0.88, 1.0, z01);
    vFade = fadeIn * fadeOut;

    gl_Position = projectionMatrix * modelViewMatrix * vec4(worldPos, 1.0);
  }
`;

const streakFragment = /* glsl */ `
  uniform float uOpacity;
  uniform float uAdditive;
  uniform float uRun;
  uniform float uProg;
  uniform vec3 uAccent;
  uniform vec3 uHot;

  varying vec2 vUv;
  varying float vFade;
  varying float vHeat;
  varying float vDepth01;

  void main() {
    // Taper sharply across width with bright inner filament spine.
    float wx = abs(vUv.x - 0.5) * 2.0;
    float core = exp(-wx * wx * 10.0);
    float halo = exp(-wx * wx * 2.6);

    // Along streak: 0 = fading tail, 1 = blazing leading tip.
    float along = vUv.y;
    float tailRamp = pow(smoothstep(0.0, 0.96, along), 1.65);
    float tipCap = smoothstep(1.0, 0.9, along);
    float tipFlash = exp(-pow((along - 0.9) * 14.0, 2.0));

    float shape = (core * 0.95 + halo * 0.34) * tailRamp * tipCap + core * tipFlash * 0.55;
    float heatMix = clamp(vHeat * 0.35 + tipFlash * 0.65 + along * 0.35 + uRun * uProg * 0.3, 0.0, 1.0);

    vec3 col;
    float alpha;
    if (uAdditive > 0.5) {
      col = mix(uAccent, uHot * 1.2, heatMix);
      col *= mix(0.68, 1.12, vDepth01);
      alpha = shape * vFade * uOpacity * 0.78;
    } else {
      // Crisp ink-trail rockets on light backgrounds.
      col = mix(uAccent * 0.72, uHot * 0.95, heatMix * 0.8);
      alpha = shape * vFade * uOpacity * 0.92;
    }

    if (alpha < 0.008) discard;
    gl_FragColor = vec4(col, alpha);
    #include <colorspace_fragment>
  }
`;

const starVertex = /* glsl */ `
  attribute vec3 aMeta; // x: size, y: phase, z: heat
  uniform float uTime;
  uniform float uPixels;
  uniform float uRun;
  uniform float uProg;
  uniform vec2 uVanish;

  varying float vTwinkle;
  varying float vHeat;

  void main() {
    vHeat = aMeta.z;
    float angle = uTime * 0.025;
    float cs = cos(angle), sn = sin(angle);
    vec2 rot = vec2(position.x * cs - position.y * sn, position.x * sn + position.y * cs);
    vec3 p = vec3(rot + uVanish * 1.4, position.z);
    vTwinkle = 0.45 + 0.55 * sin(uTime * (1.8 + aMeta.y * 3.0) + aMeta.y * 62.0);
    float boost = 1.0 + uRun * 0.45 * uProg;

    vec4 mvPos = modelViewMatrix * vec4(p, 1.0);
    gl_Position = projectionMatrix * mvPos;
    gl_PointSize = clamp(aMeta.x * uPixels * boost * (72.0 / max(15.0, -mvPos.z)), 1.2, 11.0);
  }
`;

const starFragment = /* glsl */ `
  uniform float uOpacity;
  uniform float uAdditive;
  uniform vec3 uAccent;
  uniform vec3 uHot;

  varying float vTwinkle;
  varying float vHeat;

  void main() {
    float d = length(gl_PointCoord - 0.5);
    float core = smoothstep(0.45, 0.0, d);
    core = core * core;
    vec3 col = mix(uAccent, uHot, vHeat * 0.75);
    if (uAdditive < 0.5) col *= 0.72;
    float alpha = core * vTwinkle * uOpacity;
    if (alpha < 0.008) discard;
    gl_FragColor = vec4(col, alpha);
    #include <colorspace_fragment>
  }
`;

export default function WarpEffect({ env, fade, version }: EffectProps) {
  const vanishRef = useRef({ x: 0, y: 0 });

  const resources = useMemo(() => {
    const rand = mulberry32(9077);

    const streakGeo = new THREE.PlaneGeometry(1, 1, 1, 1);
    const aStar = new Float32Array(STREAK_COUNT * 4);
    const aMisc = new Float32Array(STREAK_COUNT * 2);

    for (let i = 0; i < STREAK_COUNT; i++) {
      const angle = rand() * Math.PI * 2;
      // Leave a clean subtle hollow eye at the vanishing point so focal content breathes.
      const radius = 1.55 + Math.pow(rand(), 0.72) * 24.0;
      const zOffset = rand() * TUNNEL_DEPTH;
      const speed = 0.6 + rand() * 1.15;

      aStar[i * 4] = angle;
      aStar[i * 4 + 1] = radius;
      aStar[i * 4 + 2] = zOffset;
      aStar[i * 4 + 3] = speed;

      aMisc[i * 2] = 0.095 + rand() * 0.2;
      aMisc[i * 2 + 1] = rand();
    }
    streakGeo.setAttribute("aStar", new THREE.InstancedBufferAttribute(aStar, 4));
    streakGeo.setAttribute("aMisc", new THREE.InstancedBufferAttribute(aMisc, 2));

    const streakMat = new THREE.ShaderMaterial({
      vertexShader: streakVertex,
      fragmentShader: streakFragment,
      transparent: true,
      depthWrite: false,
      side: THREE.DoubleSide,
      uniforms: {
        uTime: { value: 0 },
        uRun: { value: 0 },
        uProg: { value: 0 },
        uVanish: { value: new THREE.Vector2() },
        uOpacity: { value: 1 },
        uAdditive: { value: 1 },
        uAccent: { value: new THREE.Color() },
        uHot: { value: new THREE.Color() },
      },
    });

    const starGeo = new THREE.BufferGeometry();
    const starPos = new Float32Array(STAR_COUNT * 3);
    const starMeta = new Float32Array(STAR_COUNT * 3);
    for (let i = 0; i < STAR_COUNT; i++) {
      const a = rand() * Math.PI * 2;
      const r = 1.2 + Math.sqrt(rand()) * 42;
      starPos[i * 3] = Math.cos(a) * r;
      starPos[i * 3 + 1] = Math.sin(a) * r;
      starPos[i * 3 + 2] = -78 - rand() * 24;

      starMeta[i * 3] = 0.8 + rand() * 1.9;
      starMeta[i * 3 + 1] = rand();
      starMeta[i * 3 + 2] = rand() > 0.65 ? 0.8 : 0.2;
    }
    starGeo.setAttribute("position", new THREE.BufferAttribute(starPos, 3));
    starGeo.setAttribute("aMeta", new THREE.BufferAttribute(starMeta, 3));

    const starMat = new THREE.ShaderMaterial({
      vertexShader: starVertex,
      fragmentShader: starFragment,
      transparent: true,
      depthWrite: false,
      uniforms: {
        uTime: { value: 0 },
        uPixels: { value: 1 },
        uRun: { value: 0 },
        uProg: { value: 0 },
        uVanish: { value: new THREE.Vector2() },
        uOpacity: { value: 1 },
        uAdditive: { value: 1 },
        uAccent: { value: new THREE.Color() },
        uHot: { value: new THREE.Color() },
      },
    });

    return { streakGeo, streakMat, starGeo, starMat };
  }, []);

  useEffect(() => {
    return () => {
      resources.streakGeo.dispose();
      resources.streakMat.dispose();
      resources.starGeo.dispose();
      resources.starMat.dispose();
    };
  }, [resources]);

  useEffect(() => {
    const e = env.current;
    applyThemeUniforms(resources.streakMat, e);
    applyThemeUniforms(resources.starMat, e);
  }, [env, version, resources]);

  useFrame(() => {
    const e = env.current;
    const f = fade.current;
    const additive = e.look.additive;
    const strength = strengthAlpha(e.strength, additive);
    const run = e.running ? 1 : 0;

    applyThemeUniforms(resources.streakMat, e);
    applyThemeUniforms(resources.starMat, e);

    // Vanishing point tracks smoothPointer cleanly in world units.
    vanishRef.current.x = e.calm ? 0 : e.smoothPointer.x * 7.2;
    vanishRef.current.y = e.calm ? 0 : -e.smoothPointer.y * 4.5;

    const sU = resources.streakMat.uniforms;
    sU.uTime.value = e.time;
    sU.uRun.value = run;
    sU.uProg.value = e.progress;
    sU.uVanish.value.set(vanishRef.current.x, vanishRef.current.y);
    sU.uOpacity.value = f * strength * (additive ? 1.0 : 0.92);

    const bU = resources.starMat.uniforms;
    bU.uTime.value = e.time;
    bU.uRun.value = run;
    bU.uProg.value = e.progress;
    bU.uVanish.value.set(vanishRef.current.x, vanishRef.current.y);
    bU.uPixels.value = pointScale(e, 1.35);
    bU.uOpacity.value = f * strength * (additive ? 0.72 : 0.56);
  });

  return (
    <group>
      <points
        geometry={resources.starGeo}
        material={resources.starMat}
        frustumCulled={false}
      />
      <instancedMesh
        args={[resources.streakGeo, resources.streakMat, STREAK_COUNT]}
        frustumCulled={false}
      />
    </group>
  );
}
