// Cube city: architectural isometric-feel plaza of breathing blocks with glowing edge trims.
import { useFrame } from "@react-three/fiber";
import { useEffect, useMemo, useRef } from "react";
import * as THREE from "three";
import {
  applyThemeUniforms,
  mulberry32,
  strengthAlpha,
  type EffectProps,
} from "../shared";

const GRID_X = 19;
const GRID_Z = 15;
const CUBE_COUNT = GRID_X * GRID_Z;
const SPACING = 1.62;

const cubeVertex = /* glsl */ `
  attribute vec4 aGrid; // x: gridX, y: gridZ, z: dist01, w: baseHeight
  attribute float aSeed;

  uniform float uTime;
  uniform float uRun;
  uniform float uProg;
  uniform vec2 uPointer;

  varying vec2 vUv;
  varying vec3 vNormalLocal;
  varying float vHeightNorm;
  varying float vWave;
  varying float vEdgeFade;
  varying float vJobGlow;
  varying float vSeed;

  void main() {
    vUv = uv;
    vNormalLocal = normal;
    vSeed = aSeed;

    vec2 xz = aGrid.xy;
    float dist = length(xz);

    // Pointer shifts a warm harmonic ripple center across the city plaza.
    vec2 focus = vec2(uPointer.x * 9.0, uPointer.y * 7.5);
    float dFocus = length(xz - focus);
    float pointerLift = exp(-dFocus * dFocus * 0.042) * 1.65;

    // Multi-layered radial harmonic breathing waves.
    float w1 = sin(dist * 0.42 - uTime * 1.35) * 0.5 + 0.5;
    float w2 = sin((xz.x * 0.25 + xz.y * 0.19) + uTime * 0.92 + aSeed * 6.2831) * 0.5 + 0.5;
    float breath = w1 * 0.65 + w2 * 0.35;

    // Job sweep: glowing wave marches from outer plaza edge inward to center matching progress.
    float maxDist = 14.5;
    float waveFront = mix(maxDist, 0.0, uProg);
    float jobBand = exp(-pow((dist - waveFront) * 0.48, 2.0)) * uRun;
    float built = smoothstep(waveFront - 1.0, waveFront + 3.0, dist) * uRun;
    vJobGlow = clamp(jobBand * 1.2 + built * 0.42, 0.0, 1.3);

    float targetH = aGrid.w + breath * (2.6 + aSeed * 1.45) + pointerLift + jobBand * 3.1 + built * 1.65;
    targetH = max(0.35, targetH);

    // Box geometry rests at y = 0..1 so scaling Y builds upward cleanly from the plaza floor.
    vec3 local = vec3(position.x * 1.18, position.y * targetH, position.z * 1.18);
    vec3 worldPos = vec3(xz.x + local.x, local.y - 3.6, xz.y + local.z);

    vHeightNorm = clamp(targetH / 8.5, 0.0, 1.0);
    vWave = clamp(breath * 0.8 + pointerLift * 0.35, 0.0, 1.0);
    vEdgeFade = 1.0 - smoothstep(0.66, 1.04, aGrid.z);

    gl_Position = projectionMatrix * modelViewMatrix * vec4(worldPos, 1.0);
  }
`;

const cubeFragment = /* glsl */ `
  uniform float uOpacity;
  uniform float uAdditive;
  uniform vec3 uAccent;
  uniform vec3 uHot;

  varying vec2 vUv;
  varying vec3 vNormalLocal;
  varying float vHeightNorm;
  varying float vWave;
  varying float vEdgeFade;
  varying float vJobGlow;
  varying float vSeed;

  void main() {
    float isTop = step(0.5, vNormalLocal.y);
    float isBottom = step(vNormalLocal.y, -0.5);
    if (isBottom > 0.5) discard;

    // Crisp procedural architectural edge-trim border from face UVs.
    vec2 edge = min(vUv, 1.0 - vUv);
    float edgeLine = smoothstep(0.085, 0.025, min(edge.x, edge.y));
    float topInset = isTop * smoothstep(0.03, 0.0, abs(max(abs(vUv.x - 0.5), abs(vUv.y - 0.5)) - 0.32));

    // Directional 3-point architectural face shading.
    float shade = isTop > 0.5 ? 1.0 : (vNormalLocal.z > 0.5 ? 0.68 : (vNormalLocal.x > 0.5 ? 0.54 : 0.42));

    // Delicate glowing horizontal window bands on taller tower walls.
    float winY = fract(vUv.y * 6.0);
    float winX = fract(vUv.x * 3.0);
    float windows = (1.0 - isTop)
      * smoothstep(0.28, 0.36, winY) * smoothstep(0.84, 0.76, winY)
      * smoothstep(0.18, 0.28, winX) * smoothstep(0.82, 0.72, winX)
      * smoothstep(0.22, 0.62, vHeightNorm);

    float hotMix = clamp(isTop * (0.28 + vWave * 0.45) + vJobGlow * 0.72 + edgeLine * 0.22 * vHeightNorm, 0.0, 1.0);

    vec3 col;
    float alpha;
    if (uAdditive > 0.5) {
      // Holographic glass-and-neon wireframe city: crisp edges, softly glowing faces, bright roofs without whiteout.
      vec3 body = mix(uAccent * 0.65, uHot * 0.98, hotMix) * shade;
      col = body + uHot * (edgeLine * 0.34 + topInset * 0.28 + windows * 0.16 * vWave) + uAccent * edgeLine * 0.25;
      float faceA = isTop > 0.5 ? 0.17 : 0.055;
      alpha = (faceA + edgeLine * 0.42 + topInset * 0.22 + windows * 0.14 + vJobGlow * 0.15) * vEdgeFade * uOpacity;
      alpha = clamp(alpha, 0.0, 0.72);
    } else {
      // Crisp sculptural architectural blocks on light themes.
      vec3 base = mix(uAccent * 0.52, uAccent * 0.92, shade);
      vec3 roof = mix(uAccent * 0.85, uHot * 0.98, clamp(vWave * 0.6 + vJobGlow * 0.65, 0.0, 1.0));
      col = isTop > 0.5 ? roof : base;
      col = mix(col, uHot * 0.95, clamp(vJobGlow * 0.45 + windows * 0.35, 0.0, 1.0));
      col = mix(col, uAccent * 0.34, clamp(edgeLine * 0.52 + topInset * 0.38, 0.0, 1.0));
      alpha = clamp((0.88 + edgeLine * 0.1) * vEdgeFade * uOpacity, 0.0, 0.98);
    }

    if (alpha < 0.01) discard;
    gl_FragColor = vec4(col, alpha);
    #include <colorspace_fragment>
  }
`;

export default function CubesEffect({ env, fade, version }: EffectProps) {
  const groupRef = useRef<THREE.Group>(null);

  const resources = useMemo(() => {
    const rand = mulberry32(3191);

    // Shift unit box so its base sits cleanly at y = 0.
    const geo = new THREE.BoxGeometry(1, 1, 1);
    geo.translate(0, 0.5, 0);

    const aGrid = new Float32Array(CUBE_COUNT * 4);
    const aSeed = new Float32Array(CUBE_COUNT);

    const halfX = (GRID_X - 1) * 0.5;
    const halfZ = (GRID_Z - 1) * 0.5;
    const maxR = Math.hypot(halfX * SPACING, halfZ * SPACING);

    let k = 0;
    for (let z = 0; z < GRID_Z; z++) {
      for (let x = 0; x < GRID_X; x++) {
        const gx = (x - halfX) * SPACING;
        const gz = (z - halfZ) * SPACING;
        const dist01 = Math.hypot(gx, gz) / maxR;
        // Taller skyline silhouette near the heart of the plaza.
        const coreBoost = (1 - dist01) * 2.4;
        const baseH = 0.65 + coreBoost * (0.45 + rand() * 0.75) + rand() * 0.85;

        aGrid[k * 4] = gx;
        aGrid[k * 4 + 1] = gz;
        aGrid[k * 4 + 2] = dist01;
        aGrid[k * 4 + 3] = baseH;
        aSeed[k] = rand();
        k++;
      }
    }

    geo.setAttribute("aGrid", new THREE.InstancedBufferAttribute(aGrid, 4));
    geo.setAttribute("aSeed", new THREE.InstancedBufferAttribute(aSeed, 1));

    const mat = new THREE.ShaderMaterial({
      vertexShader: cubeVertex,
      fragmentShader: cubeFragment,
      transparent: true,
      depthWrite: false,
      uniforms: {
        uTime: { value: 0 },
        uRun: { value: 0 },
        uProg: { value: 0 },
        uPointer: { value: new THREE.Vector2() },
        uOpacity: { value: 1 },
        uAdditive: { value: 1 },
        uAccent: { value: new THREE.Color() },
        uHot: { value: new THREE.Color() },
      },
    });

    return { geo, mat };
  }, []);

  useEffect(() => {
    return () => {
      resources.geo.dispose();
      resources.mat.dispose();
    };
  }, [resources]);

  useEffect(() => {
    const e = env.current;
    applyThemeUniforms(resources.mat, e);
    const wantDepthWrite = !e.look.additive;
    if (resources.mat.depthWrite !== wantDepthWrite) {
      resources.mat.depthWrite = wantDepthWrite;
    }
  }, [env, version, resources]);

  useFrame(() => {
    const e = env.current;
    const f = fade.current;
    const additive = e.look.additive;
    const strength = strengthAlpha(e.strength, additive);
    const run = e.running ? 1 : 0;
    const px = e.calm ? 0 : e.smoothPointer.x;
    const py = e.calm ? 0 : e.smoothPointer.y;

    applyThemeUniforms(resources.mat, e);
    const wantDepthWrite = !additive && f > 0.92;
    if (resources.mat.depthWrite !== wantDepthWrite) {
      resources.mat.depthWrite = wantDepthWrite;
    }

    const u = resources.mat.uniforms;
    u.uTime.value = e.time;
    u.uRun.value = run;
    u.uProg.value = e.progress;
    u.uPointer.value.set(px, py);
    u.uOpacity.value = f * strength * (additive ? 0.64 : 0.96);

    if (groupRef.current) {
      // Architectural isometric tilt with subtle pointer parallax.
      groupRef.current.rotation.x = 0.56 + py * 0.1;
      groupRef.current.rotation.y = -0.52 + px * 0.16;
    }
  });

  return (
    <group ref={groupRef} position={[0, -0.8, -5.5]} rotation={[0.56, -0.52, 0]}>
      <instancedMesh
        args={[resources.geo, resources.mat, CUBE_COUNT]}
        frustumCulled={false}
      />
    </group>
  );
}
